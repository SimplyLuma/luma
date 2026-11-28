# SPDX-License-Identifier: Apache-2.0
"""Glide (ADR-063): which of the account's devices this device's keyboard and mouse may reach.

The ``glide`` zone holds one kind of record, sealed under a fresh content key HPKE-wrapped to every other
member's X25519 key from the signed member list (as camera.py's offers are) and signed with the writer's
identity key:

    offer.<device>    the device runs luma-glide: its UDP port, LAN addresses, its Glide public key (X25519,
                      made when luma-glide started) and its class. Readers: every other member, TVs included
                      (a TV is controlled; the clipboard still never reaches a TV, ADR-062). Lifetime ten
                      minutes; luma-glide renews it every five while it runs, and withdraws it when it stops.

luma-glide accepts a Noise IK handshake only from a static key that is in a verified, unexpired offer here, so
only the account's current devices can control one another. The Hub sees an opaque zone change every five
minutes: never who controls whom, an address or a key.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from . import camera, sodium
from .crypto import SUITE, CryptoError, b64, canonical, lp, unb64, verify

log = logging.getLogger("luma-connect-sync")

ZONE = "glide"
OFFER_TTL = 10 * 60
CLASSES = {"computer", "handheld", "tv"}


def offer_name(device: str) -> str:
    return f"offer.{device}"


FORMAT = 1


# Domain-separated from camera.py's records: the same record name in another zone never opens here.
def _info(account: str, name: str, reader: str, taken: int) -> bytes:
    return lp("luma-glide-key-v1", account, name, reader, taken)


def _aad(account: str, name: str, writer: str, taken: int) -> bytes:
    return lp("luma-glide-v1", account, name, writer, taken)


def _signed(account: str, name: str, record: dict) -> bytes:
    return lp("luma-glide-sig-v1", account, name, canonical({k: v for k, v in record.items() if k != "sig"}))


def seal(payload: dict, *, name: str, account: str, writer: str, readers: dict[str, bytes], sign, ttl: int = OFFER_TTL,
         now: int | None = None) -> dict:
    taken = int(now or time.time())
    payload = {**payload, "taken": taken}
    key = os.urandom(32)
    nonce = os.urandom(24)
    sealed = sodium.encrypt(key, nonce, json.dumps(payload, separators=(",", ":")).encode(), _aad(account, name, writer, taken))
    record = {"v": FORMAT, "kind": "offer", "device": writer, "taken": taken, "expires": taken + ttl,
              "nonce": b64(nonce), "sealed": b64(sealed),
              "keys": {device: b64(SUITE.encrypt(key, X25519PublicKey.from_public_bytes(pub), _info(account, name, device, taken)))
                       for device, pub in sorted(readers.items())}}
    record["sig"] = b64(sign.sign(_signed(account, name, record)))
    return record


def unseal(record, name: str, *, account: str, reader: str, private, members: dict, now: float | None = None) -> dict:
    """The payload of an offer this device may read, or CryptoError: shape, the writer's own name, membership,
    signature, lifetime, and that it was sealed to ``reader``."""
    if not isinstance(record, dict) or record.get("v") != FORMAT or record.get("kind") != "offer":
        raise CryptoError("not a Glide offer")
    writer = record.get("device")
    if name != offer_name(writer):
        raise CryptoError("a Glide offer under another device's name")
    if writer not in members:
        raise CryptoError("a Glide offer from a device that is not a member")
    if not verify(unb64(members[writer]["sign"]), unb64(record.get("sig", "")), _signed(account, name, record)):
        raise CryptoError("a Glide offer with a bad signature")
    if int(record.get("expires", 0)) < (time.time() if now is None else now):
        raise CryptoError("an expired Glide offer")
    wrapped = record.get("keys", {}).get(reader)
    if not wrapped:
        raise CryptoError("this Glide offer was not shared with this device")
    taken = int(record["taken"])
    key = SUITE.decrypt(unb64(wrapped), private, _info(account, name, reader, taken))
    payload = json.loads(sodium.decrypt(key, unb64(record["nonce"]), unb64(record["sealed"]), _aad(account, name, writer, taken)))
    if payload.get("taken") != taken:
        raise CryptoError("a Glide offer that does not match its payload")
    return payload


class Glide:
    def __init__(self, engine, account, device: str, devices, *, addresses=camera.local_addresses) -> None:
        self.engine = engine
        self.account = account
        self.device = device
        self.devices = devices              # callable: the Hub's device list (device, name, class, state)
        self.addresses = addresses
        self.lock = threading.RLock()

    def _listed(self) -> dict[str, dict]:
        return {d["device"]: d for d in self.devices() if d.get("state") == "member"}

    def _readers(self) -> dict[str, bytes]:
        listed = self._listed()
        return {device: unb64(keys["box"]) for device, keys in self.account.members().items()
                if device != self.device and device in listed}

    def publish(self, port: int, key: bytes) -> str:
        """luma-glide is listening on ``port`` with ``key``: offer it to the account's other devices."""
        if not 0 < port < 65536 or len(key) != 32:
            raise ValueError("a Glide offer needs a port and a 32-byte key")
        with self.lock:
            readers = self._readers()
            if not readers:
                return "no_readers"
            mine = self._listed().get(self.device, {})
            payload = {"device": self.device, "name": str(mine.get("name") or ""), "class": mine.get("class", "computer"),
                       "addresses": self.addresses(), "port": int(port), "key": b64(key)}
            record = seal(payload, name=offer_name(self.device), account=self.account.account, writer=self.device,
                          readers=readers, sign=self.account.keys().sign)
            saved, _now = self.engine.save(ZONE, offer_name(self.device), record)
            if not saved:
                self.engine.save(ZONE, offer_name(self.device), record)
            return "published"

    def withdraw(self) -> None:
        with self.lock:
            _version, current = self.engine.get(ZONE, offer_name(self.device))
            if current:
                self.engine.save(ZONE, offer_name(self.device), None)

    def peers(self, fetch: bool = True) -> list[dict]:
        """The other devices with a current offer: device, name, class, addresses, port, key (base64)."""
        with self.lock:
            if fetch:
                self.engine.fetch(ZONE)
            listed = self._listed()
            members = self.account.members()
            out = []
            for name, (_version, record, writer) in self.engine.all(ZONE).items():
                if not name.startswith("offer.") or not isinstance(record, dict):
                    continue
                device = record.get("device")
                if device == self.device or (writer and writer != device) or device not in listed:
                    continue
                try:
                    payload = unseal(record, name, account=self.account.account, reader=self.device,
                                     private=self.account.keys().box, members=members)
                except (CryptoError, ValueError, KeyError):
                    continue
                if payload.get("device") != device or len(unb64(payload.get("key", ""))) != 32:
                    continue
                cls = listed[device].get("class", payload.get("class", "computer"))
                out.append({"device": device, "name": listed[device].get("name") or payload.get("name") or device,
                            "class": cls if cls in CLASSES else "computer", "addresses": payload.get("addresses", [])[:6],
                            "port": int(payload.get("port", 0)), "key": payload["key"], "expires": int(record["expires"])})
            now = time.time()
            return sorted((p for p in out if p["expires"] > now), key=lambda p: p["name"].lower())
