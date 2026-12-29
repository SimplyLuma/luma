# SPDX-License-Identifier: Apache-2.0
"""Whole files in a zone: the photos of Luma's own Photos app, sealed on this device (org.projectluma.ConnectSync1.Files).

A file is a record ``f:<its SHA-256>`` and pieces: ``{v, n: name, m: type, t: taken, s: size, u: upload id, p: [[piece id,
first 32 hex digits of the sealed piece's SHA-256], ...], kept?}``. The file is padded with zeros to its Padmé length
and cut every PIECE bytes; piece i is ``u ‖ i ‖ bytes``, sealed by the engine like any other. ``u`` is new for every
upload: two uploads never share a piece, so nobody can see that they are the same file, and deleting one never takes a
piece from another. The record names the pieces in order and a piece's id is a MAC of what is in it: nothing can be
swapped, repeated or left out unnoticed. The record goes last, once the Hub has flushed every piece.

The move of photos that lie readable on the Hub: one is fetched (or read here), its SHA-256 checked, stored as above,
every piece fetched again, opened and compared, and only then the Hub is told to delete the readable one. Stopping
anywhere loses nothing: the readable one is there until that last step, which can be repeated.

The Hub's answers never make this device send a photo readable; that is the caller's rule too (``state``: "closed").

What the Hub shows may be old. Each member leaves a checkpoint: a record ``seen:<device>`` with a list of the newest
versions it knows in the photo zones, signed. The device that approves a new one signs such a list to the half of the
join code the new device made up for that join, so the Hub can't have it from before. Until the new device has read at
least what is on that list, it is not ``complete``, and nobody deletes anything on its word.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import struct
import threading
import time
from pathlib import Path

from . import crypto, device_data
from .account import SyncStateError
from .crypto import CryptoError, b64, unb64
from .hub import HubError, Offline
from .records import Records, declarations

log = logging.getLogger("luma-connect-sync")

PIECE = 4_190_208
SMALLEST = 16 * 1024
LARGEST = 4 * 1024 ** 3                  # its record names a thousand pieces then; the Hub takes three times as many
SHA = re.compile(r"[0-9a-f]{64}")
DAY = 86400
RESUME_DAYS, TIDY_DAYS = 14, 30         # an upload older than the first starts anew; unnamed pieces go after the second
CHECK_DAYS = 30                         # every piece is looked at once in so many days
LEASE = 600
OLD_WAY_DAYS = 14                       # this device's own clock: how long devices that can't do it yet are waited for
DELETED_AT_ONCE = 20
UNANSWERED_DAYS = 14
SEEN = "seen:"
ASKS = "asks:"                 # a record of each device: {fingerprint: upload} it couldn't fetch whole, for whoever has them
KEY_LATER = "key-later"        # a record while the account's recovery key hasn't been kept by anybody
FILE_ZONES = {"photos-files": ("photos-files", "photos-library")}       # the zone, and the zones its checkpoints speak of


class NotNow(SyncStateError):
    pass


def _sealed_mark(sealed: bytes) -> str:
    return hashlib.sha256(sealed).hexdigest()[:32]


class Files:
    """For one sign-in."""

    def __init__(self, sync, declared=declarations) -> None:
        self.sync, self.engine, self.account, self.local = sync, sync.engine, sync.account, sync.engine.local
        self.hub = self.engine.hub
        self.access = Records(sync, lambda: {zone: app for zone, app in _file_zones(declared).items()})
        device_data.RECORD_ZONES.update(FILE_ZONES, *FILE_ZONES.values())      # one is read for the other, before any app asked for it
        self.lock = threading.RLock()
        self.fetched: dict[str, float] = {}
        self.leased = -LEASE
        self.kept: set[str] = set()             # pieces the Hub has shown to be there since this process began
        self.reading: dict[str, tuple] = {}     # sha -> how far a file was read back: (upload, pieces, digest, bytes left)

    # ------------------------------------------------------------ small things
    def _zone(self, label: str) -> str:
        return self.engine.zone(label, bulk=True)["zone"]

    def _note(self, label: str, name: str, default=None):
        return self.local.get(f"files:{label}:{name}", default)

    def _keep(self, label: str, name: str, value) -> None:
        self.local.put(f"files:{label}:{name}", value)

    def _forget(self, label: str, name: str) -> None:
        self.local.delete(f"files:{label}:{name}")

    def _fresh(self, label: str) -> None:
        """The zone's newest changes, at most twice a minute: a write over something newer comes back as a conflict."""
        if time.monotonic() - self.fetched.get(label, -60) > 30:
            self.engine.fetch(label)
            self.fetched[label] = time.monotonic()

    def _entries(self, label: str) -> dict[str, dict]:
        return {name[2:]: value for name, (_version, value, _writer) in self.engine.all(label).items() if name.startswith("f:")}

    def entry(self, label: str, sha: str) -> dict | None:
        value = self.engine.get(label, f"f:{sha}")[1]
        return value if isinstance(value, dict) else None

    # ------------------------------------------------------------ one file up
    def _pieces(self, stream, size: int, upload: bytes):
        """(i, the piece before sealing) of the padded file."""
        length = max(SMALLEST, crypto.padme(size))
        for i in range((length + PIECE - 1) // PIECE):
            want = min(PIECE, length - i * PIECE)
            data = stream.read(want)
            yield i, upload + struct.pack(">I", i) + data + bytes(want - len(data))

    def _send(self, zone: str, blob: str, sealed: bytes) -> None:
        self.engine._retrying(lambda: self.hub.put_blob(zone, blob, sealed))

    def store(self, label: str, sha: str, path: Path, meta: dict, *, until: float | None = None, again: bool = False,
              kept: bool = False, verify: bool = True) -> dict:
        """{stored: True} once the record is there; {stored: False, sent, pieces} when the time was over."""
        if not SHA.fullmatch(sha):
            raise SyncStateError("invalid", "Not a fingerprint.")
        with self.lock:
            self._fresh(label)
            old = self.entry(label, sha)
            if old and not again:
                return {"stored": True, "sent": 0}
            zone = self._zone(label)
            size = path.stat().st_size
            if not 0 < size <= LARGEST:
                raise SyncStateError("invalid", "The file is empty or larger than 4 GB.")
            note = self._note(label, f"up:{sha}")
            cut = len(note["p"]) if note else -1        # the piece that may have been sent, but not noted
            if not note or time.time() - note["at"] > RESUME_DAYS * DAY or note["s"] != size or not 0 <= time.time() - note["at"]:
                if note:
                    self._drop_pieces(zone, [part[0] for part in note["p"]])
                cut = -1
                note = {"at": time.time(), "u": secrets.token_hex(16), "s": size, "p": []}
                self._keep(label, f"up:{sha}", note)
            here = {}
            if note["p"]:                       # after a cut: only what the Hub has, exactly as it was sealed, counts
                here = {part[0]: part[1] for part in note["p"] if part[0] in self.kept}
                here.update(self._verify(zone, [part[0] for part in note["p"] if part[0] not in here]))
                self.kept.update(blob for blob, mark in here.items() if mark)
            digest, sent, parts = hashlib.sha256(), 0, []
            with open(path, "rb") as stream:
                left = size
                for i, plain in self._pieces(stream, size, bytes.fromhex(note["u"])):
                    body = plain[20:]
                    digest.update(body[:min(left, len(body))])
                    left -= min(left, len(body))
                    known = note["p"][i] if i < len(note["p"]) else None
                    if known and here.get(known[0], "")[:32] == known[1]:
                        parts.append(known)
                        continue
                    if until is not None and sent and time.monotonic() > until:
                        return {"stored": False, "sent": sent, "pieces": len(parts)}
                    blob, _generation, sealed = self.engine.seal_blob(zone, plain)
                    if known:
                        self.engine.delete_blobs(zone, [known[0]])
                    if i != cut or blob in self.engine.missing(zone, [blob]):
                        self._send(zone, blob, sealed)
                        mark = _sealed_mark(sealed)
                    else:                       # sent, then cut before it was noted: opened, not taken on trust
                        self.engine.get_blob(zone, blob)
                        mark = self._verify(zone, [blob])[blob][:32]
                    sent += 1
                    self.kept.add(blob)
                    parts.append([blob, mark])
                    note["p"] = [*parts, *note["p"][len(parts):]]
                    self._keep(label, f"up:{sha}", note)
            if digest.hexdigest() != sha:       # changed while it was read
                self._drop_pieces(zone, [part[0] for part in parts])
                self._forget(label, f"up:{sha}")
                raise SyncStateError("changed", "The file changed while it was being sent. It goes next time.")
            marks = self._verify(zone, [part[0] for part in parts]) if verify else {part[0]: part[1] for part in parts}
            wrong = [part[0] for part in parts if (marks.get(part[0]) or "")[:32] != part[1]]
            if wrong:
                self.kept.difference_update(wrong)
                self._drop_pieces(zone, wrong)
                raise NotNow("not_kept", "The server didn't keep every part. They are sent again next time.")
            value = {"v": 1, "n": str(meta.get("n", ""))[:255], "m": str(meta.get("m", ""))[:60], "t": str(meta.get("t", ""))[:40],
                     "s": size, "u": note["u"], "p": parts, **({"kept": True} if kept or (old or {}).get("kept") else {})}
            saved, now = self._save(label, f"f:{sha}", value)
            if not saved and again and isinstance(now, dict) and now.get("u") == (old or {}).get("u"):
                saved, now = self._save(label, f"f:{sha}", value)
            self._forget(label, f"up:{sha}")
            self.kept.difference_update(part[0] for part in parts)
            if saved and old:
                self._drop_pieces(zone, [part[0] for part in old["p"]])
            elif not saved:
                self._drop_pieces(zone, [part[0] for part in parts])        # another device was first, or it was deleted just now
                if not isinstance(now, dict):
                    raise NotNow("changed", "This photo was changed on another device just now.")
            return {"stored": True, "sent": sent}

    def _save(self, label: str, name: str, value) -> tuple[bool, object]:
        self.engine._allow(label, name, value)
        zone = self._zone(label)
        base, _ = self.local.mirror(zone, name)
        saved, version, now, writer, updated = self.engine.write(zone, name, value, base, pad=True, mirrored=True)
        self.local.set_mirror(zone, name, version, now, writer, updated)
        return saved, now

    def _verify(self, zone: str, ids: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for start in range(0, len(ids), 32):
            chunk = ids[start:start + 32]
            answer = self.engine._retrying(lambda: self.hub.post(f"zones/{zone}/blobs/verify", {"ids": chunk}))["sha256"]
            out.update({blob: mark for blob, mark in answer.items() if isinstance(mark, str)})
        return out

    def _drop_pieces(self, zone: str, ids: list[str]) -> None:
        if ids:
            try:
                self.engine.delete_blobs(zone, ids)
            except HubError as error:
                log.info("Pieces nobody names stay for now: %s", error.code)

    # ------------------------------------------------------------ one file down
    def _shape(self, value: dict) -> tuple[int, bytes, list[str], int]:
        """(size, upload, the ids, padded length) of a record, or CryptoError."""
        try:
            size, upload, parts = int(value["s"]), bytes.fromhex(value["u"]), [str(part[0]) for part in value["p"]]
            length = max(SMALLEST, crypto.padme(size))
            if not 0 < size <= LARGEST or len(upload) != 16 or len(parts) != (length + PIECE - 1) // PIECE:
                raise ValueError("shape")
            return size, upload, parts, length
        except (KeyError, TypeError, ValueError, IndexError) as error:
            raise CryptoError("a file's record is malformed") from error

    def _opened(self, zone: str, shape: tuple, i: int) -> bytes:
        """What piece ``i`` holds of the file."""
        size, upload, parts, length = shape
        plain = self.engine.get_blob(zone, parts[i])
        if plain[:20] != upload + struct.pack(">I", i) or len(plain) - 20 != min(PIECE, length - i * PIECE):
            raise CryptoError("a piece is not the one the file names")
        return plain[20:20 + max(0, min(size - i * PIECE, PIECE))]

    def read(self, label: str, sha: str, value: dict | None = None, until: float | None = None) -> dict | None:
        """Every piece fetched, opened and checked. Raises unless it is the file. None: its time was over; the next call
        goes on (after a restart: from the start)."""
        value = value or self.entry(label, sha)
        if value is None:
            raise SyncStateError("unknown", "That file isn't in the account.")
        shape, zone = self._shape(value), self.engine.zone_id(label)
        upload, start, digest, left = self.reading.pop(sha, (b"", 0, None, 0))
        if upload != shape[1]:
            start, digest, left = 0, hashlib.sha256(), shape[0]
        for i in range(start, len(shape[2])):
            if until is not None and i > start and time.monotonic() > until:
                self.reading = {sha: (shape[1], i, digest, left)}       # one at a time
                return None
            data = self._opened(zone, shape, i)
            left -= len(data)
            digest.update(data)
        if left or digest.hexdigest() != sha:
            raise CryptoError("a file did not match its fingerprint")
        return value

    def check(self, label: str, tell=lambda done, of: None) -> tuple[int, list[str]]:
        """(how many are whole, the fingerprints that aren't): every file fetched, opened and compared, nothing kept."""
        self.engine.fetch(label)
        shas, whole, bad = sorted(self._entries(label)), 0, []
        for n, sha in enumerate(shas, 1):
            while True:
                try:
                    self.read(label, sha)
                    whole += 1
                except (CryptoError, HubError) as error:
                    if isinstance(error, HubError) and error.status == 429:
                        time.sleep(max(1, min(error.retry_after or 60, 900)))
                        continue
                    if isinstance(error, HubError) and error.status != 404:
                        raise
                    bad.append(sha)
                break
            if n % 500 == 0:
                tell(n, len(shas))
        return whole, bad

    def load(self, label: str, sha: str, target: Path, until: float | None = None) -> dict:
        """The file, whole and checked, at ``target`` (not there before). {loaded: False, done, pieces}: its time was over;
        a part is there, and the next call with the same target goes on. Otherwise nothing is there."""
        value, name = self.entry(label, sha), f"down:{sha}"
        if value is None:
            raise SyncStateError("unknown", "That file isn't in the account.")
        note, start, digest = self._note(label, name), 0, hashlib.sha256()
        try:
            fd = os.open(target, os.O_RDWR | os.O_NOFOLLOW) if note and note["path"] == str(target) else -1
        except OSError:
            fd = -1
        if fd >= 0:                             # the part this service left there, and nothing else
            about = os.fstat(fd)
            if [about.st_dev, about.st_ino] != note["file"] or note["u"] != value.get("u") or about.st_size < note["done"] * PIECE:
                os.close(fd)
                fd = -1
                if [about.st_dev, about.st_ino] == note["file"]:
                    target.unlink(missing_ok=True)
        if fd >= 0:
            start = note["done"]
        else:
            self._forget(label, name)
            fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "r+b") as out:
                shape, zone = self._shape(value), self.engine.zone_id(label)
                for _i in range(start):         # what is there is read again: the disk may have lost it
                    digest.update(out.read(PIECE))
                out.truncate(start * PIECE)
                out.seek(start * PIECE)
                for i in range(start, len(shape[2])):
                    if until is not None and i > start and time.monotonic() > until:
                        out.flush()
                        os.fsync(out.fileno())
                        about = os.fstat(out.fileno())
                        self._keep(label, name, {"path": str(target), "u": value["u"], "done": i, "file": [about.st_dev, about.st_ino]})
                        return {"loaded": False, "done": i, "pieces": len(shape[2])}
                    data = self._opened(zone, shape, i)
                    digest.update(data)
                    out.write(data)
                if out.tell() != shape[0] or digest.hexdigest() != sha:
                    if start:                   # the part here may be what is wrong: once more from the start
                        target.unlink(missing_ok=True)
                        self._forget(label, name)
                        return {"loaded": False, "done": 0, "pieces": len(shape[2])}
                    raise CryptoError("a file did not match its fingerprint")
                out.flush()
                os.fsync(out.fileno())
        except BaseException as error:
            if start and isinstance(error, HubError) and error.status != 404:
                raise                           # the line, not the file: what is there stays
            target.unlink(missing_ok=True)
            self._forget(label, name)
            if isinstance(error, CryptoError) or isinstance(error, HubError) and error.status == 404:
                self._keep(label, "broken", sorted({*self._note(label, "broken", []), sha})[:5000])
                self._ask(label, sha, str(value.get("u", "")))
                raise NotNow("broken", "The server's copy isn't whole. A device that has this photo sends it again.") from error
            raise
        self._forget(label, name)
        if sha in self._note(label, "broken", []):
            self.mended(label, sha)
        return {"loaded": True, "n": value["n"], "t": value["t"], "m": value["m"], "s": value["s"]}

    def _ask(self, label: str, sha: str, upload: str) -> None:
        name = ASKS + self.hub.device
        old = (self.engine.get(label, name)[1] or {}).get("f", {})
        asked = {**{other: u for other, u in old.items() if (self.entry(label, other) or {}).get("u") == u}, sha: upload}
        if asked != old and len(asked) <= 500:
            self._save(label, name, {"v": 1, "f": asked})

    def _asked(self, label: str) -> set[str]:
        """What another device couldn't fetch, until it was sent again (another upload)."""
        return {sha for name, (_version, value, _writer) in self.engine.all(label).items()
                if name.startswith(ASKS) and name != ASKS + self.hub.device and isinstance(value, dict)
                for sha, upload in dict(value.get("f") or {}).items() if (self.entry(label, sha) or {}).get("u") == upload}

    # ------------------------------------------------------------ what there is
    def listing(self, label: str, known: int) -> dict:
        self.engine.fetch(label) if self.engine.zone(label, create=False) else None
        token = self.local.token(self.engine.zone_id(label))
        out = {"token": token, "complete": self.complete(label), "broken": sorted({*self._note(label, "broken", []), *self._asked(label)}), "same": token == known}
        if token != known:
            out["items"] = [{"sha256": sha, "name": value.get("n", ""), "mime": value.get("m", ""), "taken_at": value.get("t", ""),
                             "size": value.get("s", 0), **({"kept": True} if value.get("kept") else {})}
                            for sha, value in sorted(self._entries(label).items())]
        return out

    # ------------------------------------------------------------ deleting
    def drop(self, label: str, shas: list[str], asked: bool = False) -> dict:
        """Deleted by the person, its time in Recently Deleted over. ``asked``: they said yes to so many at once."""
        self.engine.fetch(label)
        entries = self._entries(label)
        doomed = [sha for sha in shas if sha in entries]
        if not doomed:
            return {"deleted": 0}
        if self.sync.engine.room.clock(self.hub) is None:
            raise NotNow("clock", "This device's clock is wrong. Nothing is deleted until it is right.")
        if not self.complete(label)["ok"]:
            raise NotNow("incomplete", "This device hasn't seen everything yet. Nothing is deleted until it has.")
        now = time.time()
        lately = [row for row in self._note(label, "deleted", []) if 0 <= now - row[0] < 7 * DAY]
        gone = sum(row[1] for row in lately) + len(doomed)
        if not asked and gone >= DELETED_AT_ONCE and gone * 2 > len(entries) + sum(row[1] for row in lately):
            raise SyncStateError("many", f"{gone} of your photos would be deleted within a week. Nothing is deleted until you say so.")
        zone, count = self._zone(label), 0
        for sha in doomed:
            saved, _now = self._save(label, f"f:{sha}", None)
            if saved:
                self._drop_pieces(zone, [part[0] for part in entries[sha].get("p", [])])
                count += 1
        self._keep(label, "deleted", [*lately, [now, count]] if not asked else [])
        return {"deleted": count}

    # ------------------------------------------------------------ keeping it whole
    def look_after(self, label: str) -> dict:
        """Once a day: a part of the pieces is read on the Hub's disk, pieces nobody names go, a checkpoint is left."""
        now, out = time.time(), {"broken": 0, "loose": 0}
        if self.engine.zone(label, create=False) is None:
            return out
        self.engine.fetch(label)
        self._answer_joins(label)
        if 0 <= now - self._note(label, "looked", 0) < DAY or not self.complete(label)["ok"]:
            return out
        zone, entries = self._zone(label), self._entries(label)
        part = int(now // DAY) % CHECK_DAYS
        broken = set(self._note(label, "broken", [])) & set(entries)
        for sha, value in entries.items():
            if int(sha[:8], 16) % CHECK_DAYS == part:
                marks = self._verify(zone, [piece[0] for piece in value["p"]])
                if any((marks.get(piece[0]) or "")[:32] != piece[1] for piece in value["p"]):
                    broken.add(sha)
        clock = self.engine.room.clock(self.hub)
        if clock is not None:
            named = {piece[0] for value in entries.values() for piece in value["p"]}
            named |= {piece[0] for value in self.engine.all(label).values() if isinstance(value[1], dict) for piece in value[1].get("p") or []}
            loose = [row["id"] for row in self.engine.list_blobs(zone)
                     if row["id"] not in named and clock - row.get("created_at", clock * 1000) / 1000 > TIDY_DAYS * DAY]
            self._drop_pieces(zone, loose)
            out["loose"] = len(loose)
        self._keep(label, "broken", sorted(broken))
        out["broken"] = len(broken)
        self.checkpoint(label)
        self._keep(label, "looked", now)
        return out

    def mended(self, label: str, sha: str) -> None:
        self._keep(label, "broken", [other for other in self._note(label, "broken", []) if other != sha])

    # ------------------------------------------------------------ checkpoints
    def _known(self, label: str) -> bytes:
        """The newest versions known here of every record of the photo zones: 16 bytes of its name on the Hub, version."""
        out, names = bytearray(), self.engine.bundle().names
        for other in FILE_ZONES[label]:
            zone = self.engine.zone_id(other)
            with self.local.lock:
                rows = self.local.db.execute("SELECT name,version FROM versions WHERE zone=?", (zone,)).fetchall()
            for name, version in rows:
                if not name.startswith(SEEN):
                    out += bytes.fromhex(crypto.record_name(names, zone, name))[:16] + struct.pack(">I", version)
        return bytes(b"".join(sorted(out[i:i + 20] for i in range(0, len(out), 20))))

    def _message(self, label: str, body: dict) -> bytes:
        return b"luma-sync-seen-v1\0" + crypto.canonical({**body, "account": self.engine.bundle().account, "zone": self.engine.zone_id(label)})

    def checkpoint(self, label: str, joins: list[dict] | None = None) -> None:
        zone, known = self._zone(label), self._known(label)
        name = SEEN + self.hub.device
        old = self.engine.get(label, name)[1] or {}
        digest = hashlib.sha256(known).hexdigest()
        joins = joins if joins is not None else old.get("joins", [])
        if old.get("digest") == digest and old.get("joins") == joins:
            return
        upload, parts = secrets.token_bytes(16), []
        for i in range(max(1, (len(known) + PIECE - 1) // PIECE)):
            plain = upload + struct.pack(">I", i) + known[i * PIECE:(i + 1) * PIECE]
            blob, _generation, sealed = self.engine.seal_blob(zone, plain, max(SMALLEST, crypto.padme(len(plain))))
            self._send(zone, blob, sealed)
            parts.append([blob, _sealed_mark(sealed)])
        body = {"v": 1, "at": int(time.time() * 1000), "device": self.hub.device, "epoch": self.engine.bundle().epoch,
                "digest": digest, "p": parts, "joins": joins}
        body["sig"] = b64(self.account.keys().sign.sign(self._message(label, body)))
        saved, _now = self._save(label, name, body)
        self._drop_pieces(zone, [part[0] for part in (old.get("p", []) if saved else parts)])

    def answer_joins(self) -> None:
        """A device was approved here: tell it what this one knows, also when no app of this device asks for photos."""
        for label in FILE_ZONES if self.local.get("approved") else ():
            with self.lock:
                if self.engine.zone(label, create=False):
                    self.engine.fetch(label)
                    self._answer_joins(label)

    def _answer_joins(self, label: str) -> None:
        """What this device knows, signed to the new device's half of the join code."""
        waiting = self.local.get("approved", [])
        if waiting and self.complete(label)["ok"]:
            for other in FILE_ZONES[label]:
                if other != label and (info := self.engine.zone(other, create=False)):
                    for _row in self.engine.changes(info["zone"], 0):
                        pass
            self.checkpoint(label, joins=[{"join": row["join"], "nonce": row["nonce"]} for row in waiting][-20:])
            self.local.delete("approved")

    def _signed(self, label: str) -> list[dict]:
        """The checkpoints of the account's devices whose signature holds."""
        members, out = self.account.members(cached=True), []
        for name, (_version, body, _writer) in self.engine.all(label).items():
            if name.startswith(SEEN) and isinstance(body, dict) and body.get("device") == name[len(SEEN):] and body["device"] in members:
                rest = {key: value for key, value in body.items() if key != "sig"}
                if crypto.verify(unb64(members[body["device"]]["sign"]), unb64(str(body.get("sig") or "")), self._message(label, rest)):
                    out.append(body)
        return out

    def _behind(self, label: str, body: dict) -> int:
        """How many records the checkpoint knows newer than this device was shown."""
        zone = self.engine.zone_id(label)
        listed = b"".join(self.engine.get_blob(zone, part[0])[20:] for part in body["p"])
        if hashlib.sha256(listed).hexdigest() != body["digest"]:
            raise CryptoError("a checkpoint's list is another one")
        known = self._known(label)
        mine = {known[i:i + 16]: struct.unpack(">I", known[i + 16:i + 20])[0] for i in range(0, len(known), 20)}
        return sum(mine.get(listed[i:i + 16], 0) < struct.unpack(">I", listed[i + 16:i + 20])[0] for i in range(0, len(listed), 20))

    def complete(self, label: str) -> dict:
        """{ok, why?, at?, device?}: whether this device was shown everything the one that let it in knew."""
        joined, note = self.local.get("joined"), self._note(label, "complete")
        if note and joined and note.get("join") == joined["join"]:
            return note
        if joined is None:                      # it set Sync up, was here before this version, or used the recovery key
            newest = max(self._signed(label), key=lambda body: body["at"], default=None) if self.local.get("joined_recovery") else None
            return {"ok": True, **({"why": "recovery", "at": newest["at"], "device": newest["device"]} if newest else {})}
        body = next((body for body in self._signed(label) if body["device"] == joined["by"] and
                     any(row.get("join") == joined["join"] and row.get("nonce") == joined["nonce"] for row in body.get("joins", []))), None)
        if body is None:
            # Whoever let it in may be gone for good. Withholding that answer gains the Hub two weeks at most.
            since = self._note(label, "waiting")
            if since is None or since["join"] != joined["join"] or since["at"] > time.time():
                self._keep(label, "waiting", since := {"join": joined["join"], "at": time.time()})
            return {"ok": time.time() - since["at"] > UNANSWERED_DAYS * DAY, "why": "waiting"}
        for other in FILE_ZONES[label]:
            if other != label and (info := self.engine.zone(other, create=False)):
                for _row in self.engine.changes(info["zone"], 0):
                    pass
        try:
            behind = self._behind(label, body)
        except (CryptoError, HubError) as error:
            if isinstance(error, Offline):
                raise
            behind = -1
        if behind:
            log.warning("The Hub didn't show this device everything (%d records)", behind)
            return {"ok": False, "why": "older", "count": behind}
        self._keep(label, "complete", {"ok": True, "join": joined["join"], "at": body["at"], "device": body["device"]})
        return {"ok": True}

    # ------------------------------------------------------------ the move
    def move_state(self, label: str) -> dict:
        """``closed``: nothing may be sent readable from this device any more. Once true it stays true, whatever the
        Hub says later."""
        if self._note(label, "closed") and self._note(label, "sealed"):
            return {"closed": True, "offered": True, "state": "sealed", "left": 0, "moved": self._note(label, "moved", 0),
                    "brought": self._note(label, "brought", [])}
        try:
            view = self.hub.get("photos/state")
        except HubError as error:
            if error.status != 404:
                raise
            view = {"state": "open", "offered": False, "readable": {"count": -1}}       # a Hub from before this
        if not self._note(label, "closed") and view["state"] == "open" and self.engine.zone(label, create=False):
            self.engine.fetch(label)            # a device that is new or came back: its account's own photos say how far it is
            if self._entries(label):
                self._keep(label, "closed", True)
        if not view.get("offered", True) and not self._note(label, "closed"):
            # Not yet, for this account: everything is as before, and no time runs. Once begun, this no longer counts.
            return {"closed": False, "offered": False, "state": "open", "left": int(view["readable"]["count"]), "moved": 0, "waiting": []}
        left = int(view["readable"]["count"])
        if view["state"] == "open" and left and not self._note(label, "closed") and self._key_later(label):
            # Turned on with "Later" for the recovery key: what we can open now isn't locked before somebody has kept it.
            return {"closed": False, "offered": True, "state": "open", "left": left, "moved": 0, "waiting": [], "key": "later"}
        now, first = time.time(), self._note(label, "could_move")
        if first is None or first > now:
            self._keep(label, "could_move", first := now)
        closed = bool(self._note(label, "closed")) or view["state"] != "open" or left == 0 or now - first > OLD_WAY_DAYS * DAY
        if closed and not self._note(label, "closed"):
            self._keep(label, "closed", True)
        if view["state"] == "sealed":
            self._keep(label, "sealed", True)
        if view["state"] == "open":
            view = self.hub.put("photos/ready", {}) or view
        return {"closed": closed, "offered": True, "state": view["state"], "left": left, "moved": self._note(label, "moved", 0),
                "brought": self._note(label, "brought", []),
                "waiting": [row.get("name", "") for row in view.get("waiting", [])], "bytes": view.get("bytes", 0), "quota": view.get("quota", 0)}

    def _key_later(self, label: str) -> bool:
        """Whether nobody has kept the account's recovery key yet. The device that turned Sync on knows it
        (``recovery_later``); a record says it to the others and goes with the answer."""
        if self.engine.zone(label, create=False):
            self.engine.fetch(label)
        version, there = self.engine.get(label, KEY_LATER)
        mine, saved = self.local.get("recovery_later"), self.local.get("recovery_saved_at")
        if mine and not saved and not version:
            self._save(label, KEY_LATER, there := {"v": 1, "device": self.hub.device})
        elif there and saved:
            self._save(label, KEY_LATER, there := None)
        return bool(there)

    def move(self, label: str, paths: dict[str, str], deleted: set[str], seconds: float = 100, now: bool = False,
             trashed: set[str] = frozenset()) -> dict:
        """One round of the move. ``paths``: originals on this device; ``deleted``: what the person deleted, ``trashed``: what
        is in Recently Deleted. ``now``: they asked not to wait for the other devices."""
        until, state = time.monotonic() + seconds, self.move_state(label)
        if state["state"] == "sealed":
            return state
        if state["state"] == "open":
            if not state["offered"]:
                return state
            if state.get("key") or not (now or state["closed"] or not state["waiting"]):
                return state
            self._zone(label)
            self.hub.post("photos/start", {})
            self._keep(label, "closed", True)
        if not self._lease(label):
            return {**self.move_state(label), "elsewhere": True}
        after, done, begun = "", self._note(label, "moved", 0), False
        damaged = {sha: at for sha, at in self._note(label, "damaged", {}).items() if 0 <= time.time() - at < 7 * DAY}
        while not begun or time.monotonic() < until:
            page = self.hub.get(f"photos/readable?after={after}&limit=200")
            for row in page["items"]:
                sha, after = str(row["sha256"]), str(row["sha256"])
                if begun and time.monotonic() > until:
                    break
                begun = True                    # one at least, however short the time
                if sha in deleted:
                    self.hub.post("photos/drop", {"sha256": [sha]})
                    continue
                if sha in damaged and sha not in paths:
                    continue
                try:
                    if self._move_one(label, row, paths.get(sha), until, trashed):
                        done += 1
                        self._keep(label, "moved", done)
                except NotNow as error:
                    if error.code != "broken":
                        raise
                    damaged[sha] = time.time()  # no original here; the others don't wait for it
                    log.warning("The server's copy of a photo is damaged. It is left as it is.")
                self._lease(label)
            if not page["more"]:
                break
            begun = True
        state = self.move_state(label)
        if damaged or self._note(label, "damaged"):
            self._keep(label, "damaged", damaged)
        return {**state, "damaged": state["left"]} if 0 < state["left"] <= len(damaged) else state

    def in_album(self, label: str, shas: set[str]) -> dict:
        """Of ``brought`` (photos no device had, moved from here), those that are in their album now."""
        self._keep(label, "brought", sorted(set(self._note(label, "brought", [])) - shas))
        return self.move_state(label)

    def _move_one(self, label: str, row: dict, path: str | None, until: float, trashed: set[str] = frozenset()) -> bool:
        sha, folder = str(row["sha256"]), self.local.path.parent
        fetched = folder / f"moving-{sha[:16]}"
        try:
            source = Path(path) if path else fetched
            if not self.entry(label, sha):
                if not path or not source.is_file():
                    source = fetched
                    if not self._fetch_readable(sha, int(row["size"]), fetched, until):
                        return False
                meta = {"n": row.get("name", ""), "m": row.get("mime", ""), "t": row.get("taken_at", "")}
                try:
                    if not self.store(label, sha, source, meta, until=until,
                                      kept=bool(row.get("hidden")) and not path and sha not in trashed, verify=False)["stored"]:
                        return False
                except SyncStateError as error:
                    if error.code == "changed" and path:        # not the photo it was: the Hub's is
                        return self._move_one(label, row, None, until, trashed)
                    raise
            value = self.entry(label, sha)
            try:
                if self.read(label, sha, value, until) is None:         # back from the Hub, opened, compared
                    return False
            except (CryptoError, HubError) as error:
                if isinstance(error, HubError) and error.status != 404:
                    raise
                log.warning("A photo's encrypted copy isn't whole; it is sent again")
                self._save(label, f"f:{sha}", None)
                self._drop_pieces(self._zone(label), [part[0] for part in value["p"]])
                return False
            if value.get("kept") and sha not in (brought := self._note(label, "brought", [])):
                self._keep(label, "brought", [*brought, sha])       # first, so that a cut here forgets none
            answer = self.hub.post("photos/moved", {"zone": self._zone(label), "items": [{"sha256": sha, "pieces": [part[0] for part in value["p"]]}]})
            fetched.unlink(missing_ok=True)
            return sha in answer["moved"]
        except SyncStateError as error:
            if error.code == "invalid":
                log.warning("A photo on the Hub can't be moved: %s", error)
                return False
            raise

    def _fetch_readable(self, sha: str, size: int, target: Path, until: float) -> bool:
        """The Hub's readable one, in parts, going on where it stopped; kept only if it is what its name says."""
        fd = os.open(target, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as out:
            out.seek(0, os.SEEK_END)
            while out.tell() < size:
                if time.monotonic() > until:
                    return False
                part = self.engine._retrying(lambda: self.hub.get_readable(sha, out.tell()))
                if not part:
                    break
                out.write(part)
            out.seek(0)
            if hashlib.file_digest(out, "sha256").hexdigest() == sha:
                return True
        target.unlink(missing_ok=True)
        raise NotNow("broken", "The server's copy of a photo is damaged. It is left as it is.")

    def _lease(self, label: str) -> bool:
        """One device moves at a time. Two at once lose nothing, they only send twice."""
        name, now = "moving", int(time.time())
        if time.monotonic() - self.leased < LEASE / 4:
            return True
        self.engine.fetch(label)
        value = self.engine.get(label, name)[1] or {}
        if value and value.get("d") != self.hub.device and 0 <= now - value.get("t", 0) < LEASE:
            return False
        if not self._save(label, name, {"d": self.hub.device, "t": now})[0]:
            return False
        self.leased = time.monotonic()
        return True


def _file_zones(declared) -> dict[str, str]:
    """Only zones this version knows the shape of, and only when their app declared its records zone."""
    zones = declared()
    return {label: zones["photos-library"] for label in FILE_ZONES if "photos-library" in zones}
