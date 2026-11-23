# SPDX-License-Identifier: Apache-2.0
"""Continue (ADR-055 §5): this device's session for the account's other devices.

The shell keeps the session snapshot in $XDG_STATE_HOME/luma/session/current.json
(patches/gnome-shell 0392). Each device keeps one record, named by its device
ID, in the ``continue`` zone. Besides the zone key (which every member holds),
the snapshot is sealed again under a fresh content key that is HPKE-wrapped to
each eligible member's X25519 key from the signed member list: Computers and
Handhelds, never a TV or a removed device. A TV holding the account sync key
still can't read a session.

Record (JSON, in the zone):
    {"v": 1, "device": ID, "taken": unix, "expires": unix, "nonce": b64,
     "sealed": b64 | null, "blob": id | null, "size": n,
     "keys": {device: b64(HPKE(content key))}}

A snapshot under 128 KB sits in the record; a larger one is a zone blob.
"""

import json
import logging
import os
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from . import sodium
from .crypto import SUITE, CryptoError, b64, lp, unb64

log = logging.getLogger(__name__)

ZONE = "continue"
FORMAT = 1
TTL = 72 * 3600
INLINE_MAX = 128 * 1024
ELIGIBLE = {"computer", "handheld"}


def snapshot_path() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return state / "luma" / "session" / "current.json"


def _info(account: str, writer: str, reader: str, taken: int) -> bytes:
    return lp("luma-continue-key-v1", account, writer, reader, taken)


def _aad(account: str, writer: str, taken: int) -> bytes:
    return lp("luma-continue-v1", account, writer, taken)


def _setting(key: str, default: bool = True) -> bool:
    try:
        from gi.repository import Gio
        source = Gio.SettingsSchemaSource.get_default()
        if source is None or source.lookup("org.projectluma.session", True) is None:
            return default
        return Gio.Settings(schema_id="org.projectluma.session").get_boolean(key)
    except Exception:  # noqa: BLE001 - no GSettings: the default
        return default


def seal(snapshot: dict, account: str, writer: str, readers: dict[str, bytes]) -> tuple[dict, bytes]:
    """The record for ``snapshot`` and the sealed bytes; readers maps device -> X25519 public key."""
    taken = int(snapshot.get("taken") or time.time())
    payload = json.dumps(snapshot, separators=(",", ":")).encode()
    key = os.urandom(32)
    nonce = os.urandom(24)
    sealed = sodium.encrypt(key, nonce, payload, _aad(account, writer, taken))
    keys = {device: b64(SUITE.encrypt(key, X25519PublicKey.from_public_bytes(pub), _info(account, writer, device, taken)))
            for device, pub in sorted(readers.items())}
    record = {"v": FORMAT, "device": writer, "taken": taken,
              "expires": int(snapshot.get("expires") or taken + TTL),
              "nonce": b64(nonce), "sealed": None, "blob": None, "size": len(sealed), "keys": keys}
    return record, sealed


def unseal(record: dict, sealed: bytes, account: str, reader: str, private) -> dict:
    wrapped = record.get("keys", {}).get(reader)
    if not wrapped:
        raise CryptoError("this session was not shared with this device")
    taken = int(record["taken"])
    key = SUITE.decrypt(unb64(wrapped), private, _info(account, record["device"], reader, taken))
    payload = sodium.decrypt(key, unb64(record["nonce"]), sealed, _aad(account, record["device"], taken))
    snapshot = json.loads(payload)
    if snapshot.get("device") and snapshot.get("taken") != taken:
        raise CryptoError("this session does not match its record")
    return snapshot


class Sessions:
    def __init__(self, engine, account, local, device: str, devices) -> None:
        self.engine = engine
        self.account = account
        self.local = local
        self.device = device
        self.devices = devices          # callable: the Hub's device list (name, class, state)

    def _readers(self) -> dict[str, bytes]:
        classes = {d["device"]: d.get("class", "computer") for d in self.devices() if d.get("state") == "member"}
        members = self.account.members()
        return {device: unb64(keys["box"]) for device, keys in members.items()
                if device != self.device and classes.get(device) in ELIGIBLE}

    def publish(self, force: bool = False) -> str:
        """Write this device's session for the others. Returns what happened."""
        if not _setting("continue-share"):
            return self.withdraw()
        try:
            snapshot = json.loads(snapshot_path().read_text())
        except (OSError, ValueError):
            return "none"
        taken = int(snapshot.get("taken") or 0)
        if not force and taken <= int(self.local.get("continue_published", 0)):
            return "current"
        if not snapshot.get("windows"):
            return self.withdraw()
        readers = self._readers()
        if not readers:
            return "no_readers"
        record, sealed = seal(snapshot, self.account.account, self.device, readers)
        if len(sealed) <= INLINE_MAX:
            record["sealed"] = b64(sealed)
        else:
            record["blob"], _size = self.engine.put_blob(self.engine.zone(ZONE)["zone"], sealed)
        self.engine.fetch(ZONE)
        saved, _current = self.engine.save(ZONE, self.device, record)
        if not saved:
            # Our own record moved on another path; write over it with the newer session.
            self.engine.fetch(ZONE)
            self.engine.save(ZONE, self.device, record)
        self.local.put("continue_published", taken)
        log.info("continue: published %d windows for %d devices", len(snapshot.get("windows", [])), len(readers))
        return "published"

    def withdraw(self) -> str:
        self.engine.fetch(ZONE)
        version, value = self.engine.get(ZONE, self.device)
        if value:
            self.engine.save(ZONE, self.device, None)
            self.local.put("continue_published", 0)
            return "withdrawn"
        return "none"

    def _records(self) -> list[dict]:
        self.engine.fetch(ZONE)
        now = time.time()
        members = set(self.account.members())
        out = []
        for name, (_version, value, _writer) in self.engine.all(ZONE).items():
            if not isinstance(value, dict) or value.get("v") != FORMAT:
                continue
            writer = value.get("device")
            if writer == self.device or writer not in members or name != writer:
                continue
            if int(value.get("expires", 0)) < now or self.device not in value.get("keys", {}):
                continue
            out.append(value)
        return sorted(out, key=lambda r: -int(r["taken"]))

    def _open(self, record: dict) -> dict:
        sealed = unb64(record["sealed"]) if record.get("sealed") else self.engine.get_blob(self.engine.zone(ZONE)["zone"], record["blob"])
        return unseal(record, sealed, self.account.account, self.device, self.account.keys().box)

    def offer(self) -> dict | None:
        """The newest other device's session, as the offer shows it, or None."""
        names = {d["device"]: d["name"] for d in self.devices()}
        for record in self._records():
            if str(record["taken"]) in self.local.get("continue_declined", []):
                continue
            try:
                snapshot = self._open(record)
            except (CryptoError, ValueError, KeyError) as error:
                log.warning("continue: a session from %s could not be opened: %s", record.get("device"), error)
                continue
            apps = []
            for window in reversed(snapshot.get("windows", [])):
                if window.get("app") and window["app"] not in apps:
                    apps.append(window["app"])
            return {"id": f"{record['device']}:{record['taken']}", "device": record["device"],
                    "name": names.get(record["device"]) or snapshot.get("deviceName", ""),
                    "taken": record["taken"], "expires": record["expires"],
                    "windows": len(snapshot.get("windows", [])), "apps": apps,
                    "continuedFrom": snapshot.get("continuedFrom"),
                    # Each app's name and icon as the other device knew them.
                    "appInfo": {a["app"]: {"name": a.get("name"), "icon": a.get("icon")}
                                for a in snapshot.get("apps", []) if a.get("app")}}
        return None

    def take(self, offer_id: str) -> dict:
        """The full snapshot of an offer, named as this account knows the device."""
        device, _, taken = offer_id.partition(":")
        names = {d["device"]: d["name"] for d in self.devices()}
        for record in self._records():
            if record["device"] == device and str(record["taken"]) == taken:
                snapshot = self._open(record)
                snapshot["deviceName"] = names.get(device) or snapshot.get("deviceName", "")
                snapshot["device"] = device
                return snapshot
        raise KeyError(offer_id)

    def decline(self, offer_id: str) -> None:
        declined = self.local.get("continue_declined", [])
        declined = (declined + [offer_id.partition(":")[2]])[-20:]
        self.local.put("continue_declined", declined)

    def clear(self) -> None:
        """Settings › Saved windows › Clear: the local snapshot and this device's record."""
        for path in (snapshot_path(), snapshot_path().with_name("previous.json")):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        self.withdraw()
