# SPDX-License-Identifier: Apache-2.0
"""Glide (ADR-063): which of the account's devices this device's keyboard and mouse may reach.

The ``glide`` zone holds one kind of record, sealed under a fresh content key HPKE-wrapped to every other
member's X25519 key from the signed member list (as camera.py's offers are) and signed with the writer's
identity key:

    offer.<device>    the device runs luma-glide: its UDP port, LAN addresses, its Glide public key (X25519,
                      made when luma-glide started), its class and display name. Readers: every other member, TVs
                      included (a TV is controlled; the clipboard still never reaches a TV, ADR-062). Lifetime ten
                      minutes; luma-glide renews it every five while it runs, offers it again within seconds when
                      this device's addresses change, and withdraws it when it stops.

Renewals reach this device through the Hub. While the Hub doesn't answer there are none to see, so an offer is judged at
the Hub's last answer (Hub.current_to), for AWAY_HOLD at most: the person's devices still find each other in an outage.
A removal can't be heard of then either; AWAY_HOLD is how long a device removed meanwhile can still be taken for a member.
Once the Hub answers, the list of devices says it, whatever the offer's age.

luma-glide accepts a Noise IK handshake only from a static key that is in a verified, unexpired offer here, so
only the account's current devices can control one another. The Hub sees an opaque zone change every five
minutes (and when a device changes networks): never who controls whom, an address or a key.
"""
from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from . import camera, sodium
from .crypto import SUITE, CryptoError, b64, canonical, lp, unb64, verify

log = logging.getLogger("luma-connect-sync")

ZONE = "glide"
OFFER_TTL = 10 * 60
AWAY_HOLD = 4 * 3600
CLASSES = {"computer", "handheld", "tv"}
MAX_ADDRESSES = 6
# A name nobody chose: the image's or GNOME's default host name ("Luma's Computer" -> lumas-computer), the Hub's
# copy of it from sign-in, or none, or a firmware revision a sign-in once took for a name ("1.0"). Such a device is
# offered under its pretty host name or its model's name instead.
DEFAULT_NAMES = re.compile(r"^(|localhost|luma|fedora|.*s[- ]computer|(v|ver\.?|version|rev\.?)?\s*\d+(\.\d+)*[a-z]?)$",
                           re.IGNORECASE)
DEVICE_TREE_MODEL = Path("/sys/firmware/devicetree/base/model")
DMI = Path("/sys/class/dmi/id")
DMI_JUNK = re.compile(r"^(|default string|to be filled.*|system product name|system version|not applicable|none|"
                      r"o\.?e\.?m\.?.*|123456789|x\.x|type1\w*)$", re.IGNORECASE)


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace").replace("\x00", "").strip()
    except OSError:
        return ""


def model_name(tree: Path = DEVICE_TREE_MODEL, dmi: Path = DMI) -> str:
    """The device's model from its firmware: the device tree on phones, tablets and boards ("The Fairphone (Gen. 6)"
    -> "Fairphone (Gen. 6)", "Raspberry Pi 5 Model B Rev 1.0" -> "Raspberry Pi 5 Model B"), else DMI on PCs
    ("Dell Inc." "XPS 14 9440" -> "Dell XPS 14 9440"; Lenovo keeps the marketing name in product_version)."""
    model = _read(tree)
    if model:
        model = re.sub(r"\s+Rev\s+[\w.]+$", "", re.sub(r"^The\s+", "", model))
        return model
    vendor, product, version = (_read(dmi / f) for f in ("sys_vendor", "product_name", "product_version"))
    if vendor.lower().startswith("lenovo") and not DMI_JUNK.match(version):
        product = version
    if DMI_JUNK.match(product):
        return ""
    brand = re.sub(r"[,.]?\s+(inc|corporation|corp|co|ltd|limited|gmbh|computer|international)\b.*$", "", vendor, flags=re.IGNORECASE)
    if brand and not DMI_JUNK.match(brand) and brand.split()[0].lower() not in product.lower():
        product = f"{brand.split()[0].capitalize() if brand.isupper() else brand.split()[0]} {product}"
    return product


def pretty_hostname(path: Path = Path("/etc/machine-info")) -> str:
    for line in _read(path).splitlines():
        if line.startswith("PRETTY_HOSTNAME="):
            return line.partition("=")[2].strip().strip("\"'")
    return ""


def display_name(connect_name: str, *, hostname: str | None = None, model=model_name, pretty=pretty_hostname) -> str:
    """The name this device is offered under: its Luma Connect name, unless that is only a default host name; then
    the pretty host name if someone chose one, else the model, else the host name."""
    for name in (connect_name, pretty()):
        name = (name or "").strip()
        if name and not DEFAULT_NAMES.match(name):
            return name
    return model() or connect_name or hostname or socket.gethostname()


def offer_name(device: str) -> str:
    return f"offer.{device}"


FORMAT = 1


# Domain-separated from camera.py's records: the same record name in another zone never opens here.
# Another zone that reuses these offers (hop.py, nearby.py) passes its own domain, so one zone's record never opens in
# another. Every zone's domain is distinct and none ends in "-key" or "-sig", so no two zones share a label.
DOMAIN = "luma-glide"


def _info(account: str, name: str, reader: str, taken: int, domain: str = DOMAIN) -> bytes:
    return lp(f"{domain}-key-v1", account, name, reader, taken)


def _aad(account: str, name: str, writer: str, taken: int, domain: str = DOMAIN) -> bytes:
    return lp(f"{domain}-v1", account, name, writer, taken)


def _signed(account: str, name: str, record: dict, domain: str = DOMAIN) -> bytes:
    return lp(f"{domain}-sig-v1", account, name, canonical({k: v for k, v in record.items() if k != "sig"}))


def seal(payload: dict, *, name: str, account: str, writer: str, readers: dict[str, bytes], sign, ttl: int = OFFER_TTL,
         now: int | None = None, domain: str = DOMAIN) -> dict:
    taken = int(now or time.time())
    payload = {**payload, "taken": taken}
    key = os.urandom(32)
    nonce = os.urandom(24)
    sealed = sodium.encrypt(key, nonce, json.dumps(payload, separators=(",", ":")).encode(), _aad(account, name, writer, taken, domain))
    record = {"v": FORMAT, "kind": "offer", "device": writer, "taken": taken, "expires": taken + ttl,
              "nonce": b64(nonce), "sealed": b64(sealed),
              "keys": {device: b64(SUITE.encrypt(key, X25519PublicKey.from_public_bytes(pub), _info(account, name, device, taken, domain)))
                       for device, pub in sorted(readers.items())}}
    record["sig"] = b64(sign.sign(_signed(account, name, record, domain)))
    return record


def unseal(record, name: str, *, account: str, reader: str, private, members: dict, now: float | None = None,
           domain: str = DOMAIN) -> dict:
    """The payload of an offer this device may read, or CryptoError: shape, the writer's own name, membership,
    signature, lifetime, and that it was sealed to ``reader``."""
    if not isinstance(record, dict) or record.get("v") != FORMAT or record.get("kind") != "offer":
        raise CryptoError("not a Glide offer")
    writer = record.get("device")
    if name != offer_name(writer):
        raise CryptoError("a Glide offer under another device's name")
    if writer not in members:
        raise CryptoError("a Glide offer from a device that is not a member")
    if not verify(unb64(members[writer]["sign"]), unb64(record.get("sig", "")), _signed(account, name, record, domain)):
        raise CryptoError("a Glide offer with a bad signature")
    if int(record.get("expires", 0)) < (time.time() if now is None else now):
        raise CryptoError("an expired Glide offer")
    wrapped = record.get("keys", {}).get(reader)
    if not wrapped:
        raise CryptoError("this Glide offer was not shared with this device")
    taken = int(record["taken"])
    try:
        key = SUITE.decrypt(unb64(wrapped), private, _info(account, name, reader, taken, domain))
        payload = json.loads(sodium.decrypt(key, unb64(record["nonce"]), unb64(record["sealed"]), _aad(account, name, writer, taken, domain)))
    except Exception as error:  # noqa: BLE001 - any failure to open is the same answer (another zone's record, tampering)
        raise CryptoError("this Glide offer does not open here") from error
    if payload.get("taken") != taken:
        raise CryptoError("a Glide offer that does not match its payload")
    return payload


class Glide:
    ZONE = ZONE
    DOMAIN = DOMAIN
    EXTRA: dict = {}                       # more keys an offer carries: field -> its length in bytes

    def __init__(self, engine, account, device: str, devices, *, networks=camera.local_networks, name=display_name) -> None:
        self.engine = engine
        self.account = account
        self.device = device
        self.devices = devices              # callable: the Hub's device list (device, name, class, state)
        self.networks = networks            # callable: this device's LAN addresses with prefixes (camera.local_networks)
        self.name = name
        self.lock = threading.RLock()
        self._offered: tuple | None = None  # (what the last offer said, when it expires)
        self._asked: tuple | None = None    # (port, key, extra) the client last asked to offer, readers or not

    def _listed(self) -> dict[str, dict]:
        return {d["device"]: d for d in self.devices() if d.get("state") == "member"}

    def _readers(self) -> dict[str, bytes]:
        listed = self._listed()
        return {device: unb64(keys["box"]) for device, keys in self.account.members(cached=True).items()
                if device != self.device and device in listed}

    def publish(self, port: int, key: bytes, **extra: bytes) -> str:
        """luma-glide is listening on ``port`` with ``key``: offer it to the account's other devices."""
        if not 0 < port < 65536 or len(key) != 32:
            raise ValueError("a Glide offer needs a port and a 32-byte key")
        if set(extra) != set(self.EXTRA) or any(len(v) != self.EXTRA[k] for k, v in extra.items()):
            raise ValueError(f"this offer needs {sorted(self.EXTRA)}")
        with self.lock:
            self._asked = (int(port), bytes(key), dict(extra))
            readers = self._readers()
            if not readers:
                return "no_readers"
            mine = self._listed().get(self.device, {})
            connect_name = str(mine.get("name") or "")
            payload = {"device": self.device, "name": self.name(connect_name), "connect_name": connect_name,
                       "class": mine.get("class", "computer"),
                       "addresses": [str(n.ip) for n in self.networks()][:MAX_ADDRESSES], "port": int(port), "key": b64(key),
                       **{k: b64(v) for k, v in sorted(extra.items())}}
            # luma-glide asks again whenever this device's addresses change: the same offer with more than half its
            # lifetime left is not written again (no Hub write, no wake on every other device).
            what = (tuple(sorted(readers)), json.dumps(payload, sort_keys=True))
            if self._offered and self._offered[0] == what and self._offered[1] - time.time() > OFFER_TTL / 2 + 30:
                return "unchanged"
            record = seal(payload, name=offer_name(self.device), account=self.account.account, writer=self.device,
                          readers=readers, sign=self.account.keys().sign, domain=self.DOMAIN)
            saved, _now = self.engine.save(self.ZONE, offer_name(self.device), record)
            if not saved:
                self.engine.save(self.ZONE, offer_name(self.device), record)
            self._offered = (what, record["expires"])
            return "published"

    def reseal(self) -> str | None:
        """Seal the offer the client last asked for again when the members it is for changed (a device joined or left,
        or it had no reader then). Nothing when nothing was asked, or the readers are the same."""
        with self.lock:
            if self._asked is None:
                return None
            readers = tuple(sorted(self._readers()))
            if not readers or (self._offered is not None and self._offered[0][0] == readers):
                return None
            port, key, extra = self._asked
            return self.publish(port, key, **extra)

    def republish(self) -> str | None:
        """The network is back: offer again what the client last asked for (an offer that lapsed while this device
        slept, or one that didn't go out), without waiting for the client to notice. "unchanged" when the offer on the
        Hub is still current; nothing when nothing was asked."""
        with self.lock:
            if self._asked is None:
                return None
            port, key, extra = self._asked
            return self.publish(port, key, **extra)

    def withdraw(self) -> None:
        with self.lock:
            self._offered = None
            self._asked = None
            _version, current = self.engine.get(self.ZONE, offer_name(self.device))
            if current:
                self.engine.save(self.ZONE, offer_name(self.device), None)

    def _as_of(self) -> float:
        """When offers are judged: now, or the Hub's last answer while it doesn't answer (not longer than AWAY_HOLD)."""
        now, seen = time.time(), self.engine.hub.current_to()
        return seen if 0 <= now - seen <= AWAY_HOLD else now

    def peers(self, fetch: bool = True) -> list[dict]:
        """The other devices with a current offer: device, name, class, addresses, port, key (base64), expires, and
        same_network: one of its addresses is in one of this device's subnets (it is on this LAN, so reachable)."""
        with self.lock:
            networks = self.networks()
            if fetch:
                self.engine.fetch(self.ZONE)
            listed = self._listed()
            members = self.account.members(cached=True)
            as_of = self._as_of()           # after the reads above: they say whether the Hub answers
            out = []
            for name, (_version, record, writer) in self.engine.all(self.ZONE).items():
                if not name.startswith("offer.") or not isinstance(record, dict):
                    continue
                device = record.get("device")
                if device == self.device or (writer and writer != device) or device not in listed:
                    continue
                try:
                    payload = unseal(record, name, account=self.account.account, reader=self.device,
                                     private=self.account.keys().box, members=members, now=as_of, domain=self.DOMAIN)
                except (CryptoError, ValueError, KeyError):
                    continue
                try:
                    extra = {k: payload[k] for k in self.EXTRA if len(unb64(payload[k])) == self.EXTRA[k]}
                except (KeyError, ValueError, TypeError):
                    continue
                if payload.get("device") != device or len(unb64(payload.get("key", ""))) != 32 or len(extra) != len(self.EXTRA):
                    continue
                cls = listed[device].get("class", payload.get("class", "computer"))
                # The Hub's name is current (a rename shows at once), unless it is still the one the offer replaced
                # with a better name (a default host name: the offer says which).
                hub_name = listed[device].get("name") or ""
                offered = str(payload.get("name") or "")
                name = offered if offered and (not hub_name or hub_name == payload.get("connect_name")) else hub_name
                addresses = [str(a) for a in payload.get("addresses", [])][:MAX_ADDRESSES]
                out.append({"device": device, "name": name or device,
                            "class": cls if cls in CLASSES else "computer", "addresses": addresses,
                            "port": int(payload.get("port", 0)), "key": payload["key"], **extra, "expires": int(record["expires"]),
                            "same_network": camera.on_my_networks(addresses, networks)})
            return sorted((p for p in out if p["expires"] > as_of), key=lambda p: p["name"].lower())
