# SPDX-License-Identifier: Apache-2.0
"""Live co-editing between a person's own devices: rooms, keys and durable copies.

A document open on two devices of the same account (a Notes page) shares a
room on the Hub's live relay (``GET /api/sync/v1/live``, a WebSocket; website
repo ``deploy/hub/connect-sync/sync/live.mjs``). Everything in a room is
sealed here, on the device:

- The room id is an HMAC under the account's naming key over the app and the
  document id, so the Hub can't tell which document, or which app, it is.
- Each frame is XChaCha20-Poly1305 under a key derived from the account sync
  key of the current epoch (HKDF over the app and document), with the
  account, room, epoch, frame kind and sending device bound into the
  associated data. The Hub names the sender (``f``) as it authenticated it,
  so a device can't pass its frames off as another's.
- An app's documents never share keys or rooms with another app's.

Document updates (``u``) are what the app batches (Yjs updates, 100-250 ms
apart, one batch in flight); presence (``p``, a caret, a selection and the
device's name) is sent at most five times a second, the latest only, and is
never stored. A durable copy of each document is a record in the Sync zone
``coedit:<app id>``, written with the usual version check; a large one is a
blob the record names. This module has no GLib: ``coedit_service.py`` is the
D-Bus face and the socket.
"""
from __future__ import annotations

import base64
import json
import re
import struct
import time
from dataclasses import dataclass, field

from . import crypto
from .crypto import CryptoError

APPS = {"org.projectluma.Notes", "com.rhyme.viola", "org.projectluma.Hop", "org.projectluma.Borrow", "org.projectluma.Files"}   # who may open rooms (Viola: its open tabs)
# Hop (docs/hop/connectivity.md): luma-hop's connection offers, already sealed to the recipient device and signed
# (security.md N-1), in one room per account. Nothing is stored and nothing is fetched.
HOP_APP = "org.projectluma.Hop"
HOP_DOC = "signals"
HOP_MAX_SIGNAL = 8 * 1024
# luma-borrowd (docs/borrow): the same signals in a room of its own.
BORROW_APP = "org.projectluma.Borrow"
# luma-device-files (My devices in Filer): the same again.
FILES_APP = "org.projectluma.Files"
SIGNAL_APPS = {HOP_APP, BORROW_APP, FILES_APP}
# Programs on the host that get rooms under their own app id, by executable (a host program of this user can read
# the device keys anyway; this only names it).
HOST_APPS = {"/usr/libexec/luma-hop": HOP_APP}
DOC_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
KINDS = {"u": "update", "p": "presence"}
MAX_FRAME = 48 * 1024                     # sealed payload, base64url, under the relay's 64 KiB frame
PRESENCE_INTERVAL = 0.2                   # five a second at most
INLINE_STATE = 96 * 1024                  # a durable copy larger than this goes in a blob
ZONE_PREFIX = "coedit:"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text or ""):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def check_doc(app: str, doc: str) -> None:
    if app not in APPS:
        raise PermissionError(f"{app or 'This program'} can't open live documents.")
    if not DOC_ID.match(doc or ""):
        raise ValueError("That is not a document id.")
    if app in SIGNAL_APPS and doc != HOP_DOC:
        raise ValueError("Hop, Borrow and My devices have one room each, for their signals.")


def host_app(exe: str) -> str:
    """The app id of a host program by its executable ("" for any other)."""
    return HOST_APPS.get(exe.removesuffix(" (deleted)"), "")


def room_id(bundle, app: str, doc: str) -> str:
    """The relay's name for a document: the same on every device of the account, opaque to the Hub."""
    return crypto.mac(crypto.hkdf(bundle.names, "luma-coedit-room-v1"), bundle.account, app, doc)[:16].hex()


def room_key(bundle, app: str, doc: str) -> bytes:
    return crypto.hkdf(bundle.ask, f"luma-coedit-key-v1\0{bundle.account}\0{app}\0{doc}")


def frame_ad(account: str, room: str, epoch: int, kind: str, device: str) -> bytes:
    return crypto.lp("luma-coedit-frame-v1", account, room, epoch, kind, device)


def seal_frame(bundle, app: str, doc: str, kind: str, device: str, plaintext: bytes) -> str:
    """[epoch, 4 bytes][sealed], base64url."""
    room = room_id(bundle, app, doc)
    sealed = crypto.seal(room_key(bundle, app, doc), plaintext, frame_ad(bundle.account, room, bundle.epoch, kind, device))
    return b64u(struct.pack(">I", bundle.epoch) + sealed)


def frame_epoch(payload: str) -> int:
    raw = unb64u(payload)
    if len(raw) < 5:
        raise CryptoError("a frame is too short")
    return struct.unpack(">I", raw[:4])[0]


def open_frame(bundle, app: str, doc: str, kind: str, device: str, payload: str) -> bytes:
    raw = unb64u(payload)
    if len(raw) < 5 or struct.unpack(">I", raw[:4])[0] != bundle.epoch:
        raise CryptoError("a frame of another account key")
    room = room_id(bundle, app, doc)
    return crypto.open_sealed(room_key(bundle, app, doc), raw[4:], frame_ad(bundle.account, room, bundle.epoch, kind, device))


# ---------------------------------------------------------------- what the relay connection tracks

@dataclass
class Room:
    app: str
    doc: str
    room: str
    subscribers: set[str] = field(default_factory=set)       # D-Bus unique names of the apps that opened it
    peers: set[str] = field(default_factory=set)              # other devices in the room
    joined: bool = False
    presence: bytes | None = None                             # the latest presence waiting for its slot
    presence_at: float = 0.0
    last_update: list[str] = field(default_factory=list)      # sealed frames sent in the last second (resent on "slow")
    last_update_at: float = 0.0


class Rooms:
    """Rooms by relay id and by (app, document), with the frames each turn into. Pure bookkeeping."""

    def __init__(self) -> None:
        self.by_room: dict[str, Room] = {}
        self.by_doc: dict[tuple[str, str], Room] = {}

    def open(self, bundle, app: str, doc: str, subscriber: str) -> tuple[Room, bool]:
        """(room, whether the relay must be told to join)."""
        key = (app, doc)
        room = self.by_doc.get(key)
        if room is None:
            room = Room(app, doc, room_id(bundle, app, doc))
            self.by_doc[key] = room
            self.by_room[room.room] = room
        new = not room.subscribers
        room.subscribers.add(subscriber)
        return room, new

    def close(self, app: str, doc: str, subscriber: str) -> Room | None:
        """The room when its last subscriber left (the relay must be told), else None."""
        room = self.by_doc.get((app, doc))
        if room is None:
            return None
        room.subscribers.discard(subscriber)
        if room.subscribers:
            return None
        del self.by_doc[(app, doc)]
        self.by_room.pop(room.room, None)
        return room

    def gone(self, subscriber: str) -> list[Room]:
        """A subscriber left the bus: every room that has nobody now."""
        out = []
        for app, doc in list(self.by_doc):
            room = self.close(app, doc, subscriber)
            if room is not None:
                out.append(room)
        return out

    def all(self) -> list[Room]:
        return list(self.by_doc.values())


def presence_due(room: Room, now: float) -> float:
    """Seconds until this room's presence may go (0 = now)."""
    return max(0.0, room.presence_at + PRESENCE_INTERVAL - now)


def remember_sent(room: Room, frame: str, now: float) -> None:
    if now - room.last_update_at > 1.0:
        room.last_update = []
    room.last_update.append(frame)
    room.last_update = room.last_update[-60:]
    room.last_update_at = now


# ---------------------------------------------------------------- durable copies (Sync records)

class Durable:
    """A document's durable copy: one record of the zone ``coedit:<app>`` per document.

    The record is ``{"s": b64 state}`` or, when large, ``{"b": blob id, "n": bytes}``.
    ``commit`` writes over the version this device last saw; on a conflict it
    returns the stored state so the app merges it (a Yjs merge never loses an
    edit) and commits again.
    """

    def __init__(self, engine) -> None:
        self.engine = engine

    def label(self, app: str) -> str:
        return ZONE_PREFIX + app

    def _state(self, app: str, value) -> bytes | None:
        if not isinstance(value, dict):
            return None
        if isinstance(value.get("s"), str):
            return base64.b64decode(value["s"])
        if isinstance(value.get("b"), str):
            info = self.engine.zone(self.label(app), create=False)
            if info is None:
                return None
            return self.engine.get_blob(info["zone"], value["b"])
        return None

    def fetch(self, app: str, doc: str) -> tuple[int, bytes | None]:
        """(version, state) of the stored copy; (0, None) when there is none."""
        self.engine.fetch(self.label(app))
        version, value = self.engine.get(self.label(app), doc)
        return version, self._state(app, value)

    def commit(self, app: str, doc: str, state: bytes) -> tuple[bool, bytes | None]:
        """(True, None) when stored; (False, the stored state) when another device wrote first."""
        label = self.label(app)
        if len(state) > INLINE_STATE:
            info = self.engine.zone(label)
            blob, _size = self.engine.put_blob(info["zone"], state)
            value: dict = {"b": blob, "n": len(state)}
        else:
            value = {"s": base64.b64encode(state).decode()}
        saved, now = self.engine.save(label, doc, value)
        if saved:
            return True, None
        return False, self._state(app, now)


# ---------------------------------------------------------------- what an app is told

def peers_json(room: Room, names: dict[str, str]) -> str:
    return json.dumps([{"device": d, "name": names.get(d, "")} for d in sorted(room.peers)])


def status_json(state: str, reason: str = "", device: str = "", name: str = "", **extra) -> str:
    return json.dumps({"state": state, "reason": reason, "device": device, "name": name, "at": int(time.time()), **extra})
