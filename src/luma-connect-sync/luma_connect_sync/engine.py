# SPDX-License-Identifier: Apache-2.0
"""The sync engine: zones, change tokens, records and blobs (ADR-054 §2).

A zone is named locally by a label ("apps", "appdata:<app id>", "keychain")
and on the Hub by an opaque id derived from the account's naming key. Every
record is ``{"n": name, "v": value}`` sealed under the zone key of its
generation, with the version it will have bound into the associated data.
The local mirror keeps the last version seen of each record, which is the
base of the next write; a stale write comes back as a conflict and the
caller merges.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from . import crypto
from .crypto import CryptoError, b64, unb64
from .device_data import Held
from .hub import Hub, HubError, whole_writes
from .room import NoRoom, Room, is_full

log = logging.getLogger("luma-connect-sync")

MAX_BLOB = 4 * 1024 * 1024          # the Hub's limit for one stored piece (review M5)
MAX_REQUEST = 1536 * 1024           # of records in one request; the Hub takes 2 MiB (serve.mjs, routes.mjs)
MAX_RECORD_PLAIN = 4 * 1024 * 1024  # a record's inflated size; more is refused (review L2)
BLOB_ID = re.compile(r"[0-9a-f]{64}")


def state_directory(device: str) -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "luma" / "connect-sync" / device


MAX_MISSING_KEYS = 1000     # of one zone; more is nobody's real count

MAX_FORWARD = 200           # versions to write over at once when the Hub went back; the rest at the next write

LONG_ZONE = 150         # fewer records than a page of changes has: LocalState.read_whole


class KeyComes(CryptoError):
    """A zone key is sealed with an account key this device hasn't taken yet. What it seals is read later."""


class OlderState(HubError):
    """The Hub answered with an older version of a record than this device knows: a mistake, a restored copy, or a lie."""

    def __init__(self) -> None:
        super().__init__(409, "The server answered with an older state. It isn't used.", "older_state")


class LocalState:
    """Small values the device keeps for itself: change tokens, the record mirror, app states."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        os.chmod(path, 0o600)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tokens(zone TEXT PRIMARY KEY, seq INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS mirror(zone TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
                deleted INTEGER NOT NULL, value TEXT, writer TEXT, updated_at INTEGER, PRIMARY KEY(zone, name));
            CREATE TABLE IF NOT EXISTS versions(zone TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
                PRIMARY KEY(zone, name)) WITHOUT ROWID;
        """)

    def get(self, key: str, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value) -> None:
        with self.lock:
            self.db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    def delete(self, key: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM kv WHERE key=?", (key,))

    def token(self, zone: str) -> int:
        with self.lock:
            row = self.db.execute("SELECT seq FROM tokens WHERE zone=?", (zone,)).fetchone()
        return row[0] if row else 0

    def set_token(self, zone: str, seq: int) -> None:
        with self.lock:
            if self.get(f"read_whole:{zone}") == self.token(zone) != seq:
                self.put(f"read_whole:{zone}", seq)
            self.db.execute("INSERT INTO tokens VALUES(?,?) ON CONFLICT(zone) DO UPDATE SET seq=excluded.seq", (zone, seq))

    def mirror(self, zone: str, name: str) -> tuple[int, object | None]:
        with self.lock:
            row = self.db.execute("SELECT version,deleted,value FROM mirror WHERE zone=? AND name=?", (zone, name)).fetchone()
        if not row:
            return 0, None
        return row[0], (None if row[1] else json.loads(row[2]))

    def mirror_all(self, zone: str) -> dict[str, tuple[int, object, str]]:
        with self.lock:
            rows = self.db.execute("SELECT name,version,value,writer FROM mirror WHERE zone=? AND deleted=0", (zone,)).fetchall()
        return {name: (version, json.loads(value), writer) for name, version, value, writer in rows}

    MIRROR = ("INSERT INTO mirror VALUES(?,?,?,?,?,?,?) ON CONFLICT(zone,name) DO UPDATE SET version=excluded.version,"
              "deleted=excluded.deleted,value=excluded.value,writer=excluded.writer,updated_at=excluded.updated_at")

    @staticmethod
    def _row(zone: str, name: str, version: int, value, writer: str = "", updated: int = 0) -> tuple:
        return zone, name, version, 1 if value is None else 0, None if value is None else json.dumps(value), writer, updated

    def set_mirror(self, zone: str, name: str, version: int, value, writer: str = "", updated: int = 0) -> None:
        with self.lock:
            self.db.execute(self.MIRROR, self._row(zone, name, version, value, writer, updated))

    def updated(self, zone: str, start: str) -> list[tuple[str, int]]:
        """(name, the Hub's time of its last change in ms) of the zone's records whose name begins with ``start``."""
        with self.lock:
            return self.db.execute("SELECT name,updated_at FROM mirror WHERE zone=? AND deleted=0 AND substr(name,1,?)=?",
                                   (zone, len(start), start)).fetchall()

    def read_whole(self, zone: str) -> bool:
        """Whether nothing of the zone was missed: earlier versions lost records of a write that a page of 200 changes cut.
        Noted with the read position it is true for: an earlier version, run since, only moves the position. A zone with
        few records here never had such a page."""
        with self.lock:
            return self.get(f"read_whole:{zone}") == self.token(zone) or \
                self.db.execute("SELECT COUNT(*) FROM mirror WHERE zone=?", (zone,)).fetchone()[0] < LONG_ZONE

    # The newest version of each record this device ever opened or wrote, for every zone, also those whose callers keep
    # their own copy. It outlives forget_zone; only a zone made again under other keys starts anew (Engine._made).
    def newest(self, zone: str, name: str) -> int:
        with self.lock:
            row = self.db.execute("SELECT version FROM versions WHERE zone=? AND name=?", (zone, name)).fetchone()
        return row[0] if row else 0

    def saw(self, zone: str, versions: dict[str, int], records: list[tuple] = ()) -> None:
        """``records``: of the same page, for the mirror. One write to the disk: each by itself was minutes for a library."""
        if not versions:
            return
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self.db.executemany(self.MIRROR, [self._row(zone, *record) for record in records])
                self.db.executemany("INSERT INTO versions VALUES(?,?,?) ON CONFLICT(zone,name) DO UPDATE SET version=excluded.version "
                                    "WHERE excluded.version>versions.version", [(zone, name, version) for name, version in versions.items()])
            finally:
                self.db.execute("COMMIT")

    def forget_versions(self, zone: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM versions WHERE zone=?", (zone,))

    def forget_zone(self, zone: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM mirror WHERE zone=?", (zone,))
            self.db.execute("DELETE FROM tokens WHERE zone=?", (zone,))


class Engine:
    def __init__(self, hub: Hub, account, local: LocalState) -> None:
        self.hub = hub
        self.account = account
        self.local = local
        self.room = Room(local, account)
        self._zones: dict[str, dict] = {}
        self._keys: dict[tuple[str, int, int], tuple[str, bytes]] = {}      # with the envelope each was opened from
        self.listing_fresh = False          # set by a cycle that listed the zones at its start, for its length
        # The service's long-poll keeps the listing current between cycles: hub_seq is the newest account sequence
        # it heard of, listed_for the sequence the zones were last listed for (Sync.list_zones, Sync.cycle).
        self.hub_seq: int | None = None
        self.listed_for: int | None = None
        self._seq_lock = threading.Lock()
        self._told_older: set[tuple[str, str]] = set()
        # Whose the data of a zone is on this device (device_data.py): why it doesn't sync for this account, or "".
        self.refuses = lambda label, name="": ""
        # An item of this device's that stays on it (device_data.kept_apart), asked with the value before every write.
        self.kept_apart = lambda label, name, value: ""

    # ------------------------------------------------------------ zones
    def bundle(self):
        bundle = self.account.bundle()
        if bundle is None:
            raise HubError(403, "This device has not joined Sync.", "not_member")
        return bundle

    def _allow(self, label: str, name: str = "", value=None) -> None:
        reason = self.refuses(label, name) or self.kept_apart(label, name, value)
        if reason:
            raise Held(reason)

    def zone_id(self, label: str) -> str:
        return self.bundle().zone_id(label)

    def refresh_zones(self) -> dict[str, dict]:
        zones = self._zones = {zone["zone"]: zone for zone in self.hub.get("zones")["zones"]}
        # A zone deleted and made again has other keys under the same generations. An envelope of another account key
        # says nothing about it: every one is sealed again at an account key change, with the same key inside.
        listed = {(zone, entry.get("generation")): (entry.get("epoch"), entry.get("envelope")) for zone, info in zones.items()
                  for entry in info.get("keys") or [] if isinstance(entry, dict) and isinstance(entry.get("generation"), int)}
        for known, (envelope, _key) in list(self._keys.items()):
            epoch, now = listed.get(known[:2], (known[2], None))
            if epoch == known[2] and now != envelope:
                self._keys.pop(known, None)
        # Every zone's generation is remembered, not only those this device wrote, so the floor set at the next
        # account key change covers them all (review S3).
        seen = self.local.get("zone_generations", {})
        # Only generations whose key this device's account key opens: a listing read before a new account key is taken
        # already has the new generations, and the floor (Account._keep) adds one for each change to what was seen here.
        grown = {}
        for zone, info in zones.items():
            if isinstance(info.get("generation"), int) and info["generation"] > seen.get(zone, 0):
                opened = self._newest_opened(zone, info, seen.get(zone, 0))
                if opened:
                    grown[zone] = opened
        if grown:
            self.local.put("zone_generations", {**seen, **grown})
        return zones

    def _newest_opened(self, zone: str, info: dict, above: int) -> int:
        bundle = self.account.bundle()
        keys = [entry for entry in info.get("keys") or [] if isinstance(entry, dict) and isinstance(entry.get("generation"), int)] if bundle else []
        for entry in sorted(keys, key=lambda entry: -entry["generation"]):
            if entry["generation"] <= above:
                break
            try:
                self._open_key(bundle, zone, entry)
            except (CryptoError, KeyError, TypeError, ValueError, OverflowError):      # not for this key, or malformed
                continue
            return entry["generation"]
        return 0

    def listing_current(self) -> bool:
        """The zones were listed for the newest sequence the long-poll heard of: a zone whose listed sequence this
        device has read has nothing newer on the Hub (another device's change wakes the poll and a new listing first)."""
        return self.hub_seq is not None and self.listed_for == self.hub_seq

    def heard(self, seq: int) -> bool:
        """The long-poll answered ``seq``. True when the listing already covers it (every change up to it is this
        device's own, written on top of a current listing: nothing to look at); otherwise it is the newest heard of."""
        with self._seq_lock:
            if self.listing_current() and seq <= self.hub_seq:
                return True
            if self.hub_seq is None or seq > self.hub_seq:
                self.hub_seq = seq
            return False

    def _wrote(self, zone: str, seqs: list, mirrored: bool) -> None:
        """This device's write was saved at ``seqs``. When they follow the current listing directly (the Hub numbers
        every change of the account in turn), nothing else happened in between: the listing, the zone's read position
        and the sequence move on with it, so the long-poll's answer for it wakes nothing and costs no listing. The read
        position moves only for a write the caller keeps in the mirror (``mirrored``: save, the batch write)."""
        seqs = sorted({seq for seq in seqs if isinstance(seq, int)})
        with self._seq_lock:
            if not seqs or not self.listing_current() or seqs != list(range(self.hub_seq + 1, self.hub_seq + 1 + len(seqs))):
                return
            info = self._zones.get(zone)
            if info is None or not isinstance(info.get("seq"), int):
                return
            if mirrored and self.local.token(zone) >= info["seq"]:
                self.local.set_token(zone, seqs[-1])
            info["seq"] = seqs[-1]
            self.hub_seq = self.listed_for = seqs[-1]

    def known(self, label: str) -> dict | None:
        """The zone as last listed, without asking the Hub."""
        return self._zones.get(self.zone_id(label))

    def zone(self, label: str, create: bool = True, owner: str | None = None, bulk: bool = False) -> dict | None:
        if create:
            self._allow(label)
        elif self.refuses(label):
            return None         # another account's data is on this device: as if the zone weren't there
        zone = self.zone_id(label)
        if zone not in self._zones and not create and self.listing_current():
            return None         # not in a current listing: there is no such zone yet (no request to find that out again)
        if zone not in self._zones:
            self.refresh_zones()
        if zone not in self._zones and create:
            bundle = self.bundle()
            key = secrets.token_bytes(32)
            try:
                self.hub.put(f"zones/{zone}", {"generation": 1, "epoch": bundle.epoch, "envelope": b64(bundle.wrap_zone_key(zone, 1, key)),
                                               **({"owner": owner} if owner else {}), **({"bulk": True} if bulk else {})})
            except HubError as error:
                if error.code != "zone_exists":
                    raise
            # Another thread's listing, asked for before this zone was made, may arrive last and lack it.
            return self.refresh_zones().get(zone)
        return self._zones.get(zone)

    def key(self, zone: str, generation: int) -> bytes:
        bundle = self.bundle()
        cached = self._keys.get((zone, generation, bundle.epoch))
        if cached:
            return cached[1]
        info = self._zones.get(zone) or self.refresh_zones().get(zone)
        entry = next((k for k in (info or {}).get("keys", []) if k["generation"] == generation), None)
        if entry is None or entry["epoch"] < bundle.epoch:
            info = self.refresh_zones().get(zone)
            entry = next((k for k in (info or {}).get("keys", []) if k["generation"] == generation), None)
        if entry is None:
            raise CryptoError("a zone key is missing")
        if entry["epoch"] > bundle.epoch:
            raise KeyComes("a zone key comes with the next account key")
        return self._open_key(bundle, zone, entry)

    def _open_key(self, bundle, zone: str, entry: dict) -> bytes:
        key = bundle.unwrap_zone_key(zone, entry["generation"], unb64(entry["envelope"]))
        self._keys[(zone, entry["generation"], bundle.epoch)] = (entry["envelope"], key)
        return key

    def _sealed_later(self, zone: str, generation: int, epoch: int) -> bool:
        """Whether the generation is listed with its key sealed for an account key newer than ``epoch``."""
        return any(entry["generation"] == generation and entry["epoch"] > epoch for entry in (self._zones.get(zone) or {}).get("keys", []))

    def _make_generations(self, zone: str, needed: int) -> int:
        """The zone's newest key is older than this device accepts: the zone was deleted and made again, or the Hub holds
        a newer one back. This device makes the missing keys itself. Only the account's members can open those, so it
        never waits for good and never writes with a key a removed device may hold."""
        generation = (self._zones.get(zone) or {}).get("generation", 0)
        if needed - generation > MAX_MISSING_KEYS:
            raise HubError(409, "This zone's key hasn't been replaced yet; writing waits.", "stale_generation")
        while 0 < generation < needed:
            bundle = self.bundle()
            try:
                self.hub.put(f"zones/{zone}", {"generation": generation + 1, "epoch": bundle.epoch,
                                               "envelope": b64(bundle.wrap_zone_key(zone, generation + 1, secrets.token_bytes(32)))})
                generation += 1
            except HubError as error:
                if error.code not in ("zone_exists", "epoch_conflict", "rekey_pending"):
                    raise
                listed = (self.refresh_zones().get(zone) or {}).get("generation", 0) if error.code == "zone_exists" else 0
                if listed <= generation:
                    raise HubError(409, "This zone's key hasn't been replaced yet; writing waits.", "stale_generation") from error
                generation = listed             # another device was faster
        listed = (self.refresh_zones().get(zone) or {}).get("generation", 0)
        if listed < needed:
            raise HubError(409, "This zone's key hasn't been replaced yet; writing waits.", "stale_generation")
        return listed

    def current(self, zone: str) -> tuple[int, bytes]:
        """The generation new writes use. Never one older than this device has seen or than the floor set at the last
        account key change: the Hub reports generations, devices decide which they accept (review H2.4)."""
        generation = (self._zones.get(zone) or self.refresh_zones()[zone])["generation"]
        seen = self.local.get("zone_generations", {})
        floor = self.account.zone_floor().get(zone, 0)
        if generation < max(seen.get(zone, 0), floor):
            generation = (self.refresh_zones().get(zone) or {}).get("generation", 0)
            if generation < max(seen.get(zone, 0), floor):
                generation = self._make_generations(zone, max(seen.get(zone, 0), floor))
        if self._sealed_later(zone, generation, self.bundle().epoch):
            raise KeyComes("a zone key comes with the next account key")        # even with one remembered: the zone may be another
        key = self.key(zone, generation)        # opened first: a generation of an account key not taken yet wasn't seen
        if generation > seen.get(zone, 0):
            self.local.put("zone_generations", {**self.local.get("zone_generations", {}), zone: generation})
        return generation, key

    def delete_zone(self, label: str) -> None:
        self._allow(label)
        zone = self.zone_id(label)
        try:
            self.hub.delete(f"zones/{zone}")
        except HubError as error:
            if error.status != 404:
                raise
        self.local.forget_zone(zone)
        self._zones.pop(zone, None)

    # ------------------------------------------------------------ older states
    # A record's version is sealed with it, so the Hub can't make one up, but it can answer with an earlier one. What
    # is older than this device opened or wrote before is refused. Versions start again only in a zone deleted and made
    # again, which has other keys: which zone it is, is told by the key of generation 1, that no key change replaces.
    def _made(self, zone: str) -> None:
        """Notes which zone this id is now. Raises for one that was replaced already."""
        try:
            mark = crypto.mac(crypto.hkdf(self.key(zone, 1), "luma-sync-zone-made-v1"), zone)[:16].hex()
        except CryptoError:
            return              # not told (yet): the versions known stay what they are
        note = self.local.get(f"zone_made:{zone}", {})
        if note.get("now") == mark:
            return
        past = note.get("past", [])
        if mark in past:
            raise CryptoError("this zone was deleted and made again")
        if note.get("now"):
            self.local.forget_versions(zone)
            for name in ("old_keys", "read_from_the_start"):
                self.local.delete(f"{name}:{zone}")
            past = [*past, note["now"]][-100:]
        self.local.put(f"zone_made:{zone}", {"now": mark, "past": past})

    def _older(self, zone: str, name: str, version: int) -> bool:
        return version < self.local.newest(zone, name)

    # A device that was removed keeps the keys of its time. Nobody writes under those once they are replaced (the Hub refuses
    # it), so what is new here under one after this device has read the whole zone under the next was put there by that
    # device and the Hub together: refused. A device that joined later can't tell.
    def _late(self, zone: str, name: str, row: dict) -> bool:
        if row["generation"] >= self.local.get(f"old_keys:{zone}", 0) or row["version"] <= self.local.newest(zone, name):
            return False
        log.warning("A record under a key replaced before it was written (zone %s): not used", zone[:8])
        return True

    def _read_on(self, zone: str, start: int, upto: int, to_the_end: bool, generation: int) -> None:
        """``generation``: the newest one known here before this read, from ``start`` to ``upto``, began."""
        note = f"read_from_the_start:{zone}"
        covered = self.local.get(note, -1)
        if start == 0 or start <= covered:
            if upto > covered:
                self.local.put(note, upto)
            if to_the_end and generation > self.local.get(f"old_keys:{zone}", 0):
                self.local.put(f"old_keys:{zone}", generation)

    def _refuse_older(self, zone: str, name: str) -> None:
        if (zone, name) not in self._told_older and len(self._told_older) < 1000:
            self._told_older.add((zone, name))
            log.warning("The Hub answered with an older version of a record (zone %s): not used", zone[:8])

    def _conflict_older(self, zone: str, name: str, version: int) -> bool:
        """Whether the Hub's current version is older than what is known here, in the same zone."""
        if not self._older(zone, name, version):
            return False
        self.refresh_zones()        # it may have been deleted and made again since the last listing
        if zone not in self._zones:
            return False
        self._made(zone)
        return self._older(zone, name, version)

    # ------------------------------------------------------------ records
    def _open(self, zone: str, row: dict) -> tuple[str, object | None, bool, str]:
        """(name, value, deleted, writer) from a row; a deletion is a sealed tombstone too (review M2)."""
        if not row.get("ciphertext"):
            raise CryptoError("a record has no sealed body")
        epoch = self.bundle().epoch
        key = self.key(zone, row["generation"])
        try:
            plain = crypto.open_sealed(key, unb64(row["ciphertext"]),
                                       crypto.record_ad(self.bundle().account, zone, row["name"], row["generation"], row["version"]))
        except CryptoError as error:
            if self._sealed_later(zone, row["generation"], epoch):      # the key remembered is the one of the zone before
                raise KeyComes("a zone key comes with the next account key") from error
            raise
        inflater = zlib.decompressobj()
        text = inflater.decompress(plain, MAX_RECORD_PLAIN)
        if inflater.unconsumed_tail:
            raise CryptoError("a record is larger than allowed")
        body = json.loads(text)
        if crypto.record_name(self.bundle().names, zone, body["n"]) != row["name"]:
            raise CryptoError("a record's name does not match its contents")
        deleted = body.get("d") is True
        if deleted != bool(row["deleted"]):
            raise CryptoError("a record's deletion flag does not match its contents")
        return body["n"], None if deleted else body["v"], deleted, str(body.get("w") or "")

    def fetch(self, label: str) -> list[tuple[str, object | None, str]]:
        """Records changed since this device last looked: (name, value or None when deleted, writer)."""
        info = self.zone(label, create=False)
        if info is None:
            return []
        zone = info["zone"]
        changed = []
        before = after = self.local.token(zone)
        self._made(zone)
        whole = not before or self.local.read_whole(zone)
        # Also once after an update to this version: the versions known then are only in the mirror.
        again = not whole or bool(before and not self.local.get(f"versions_read:{zone}"))
        if again:
            after = 0           # once: what is known here is passed over, so nothing but a missed change comes of it
        elif (self.listing_fresh or self.listing_current()) and isinstance(info.get("seq"), int) and after >= info["seq"]:
            return changed      # nothing newer in the zone as listed at the start of this cycle, or since the last wake
        read = None             # how far to remember, when a record's key comes with the next account key
        start, generation = after, self.local.get("zone_generations", {}).get(zone, 0)
        while True:
            page = self.hub.get(f"zones/{zone}/changes?after={after}&limit=200")
            rows, upto = whole_writes(page)
            seen: dict[str, int] = {}
            fresh: list[tuple] = []
            for row in rows:
                try:
                    name, value, _deleted, writer = self._open(zone, row)
                except KeyComes:
                    read = after if read is None else read      # this page is read again once the key is here
                    continue
                except (CryptoError, ValueError, KeyError):
                    continue        # unreadable or forged: ignored, never applied
                if self._older(zone, name, row["version"]):
                    self._refuse_older(zone, name)
                    continue
                if self._late(zone, name, row):
                    continue
                seen[name] = row["version"]
                if again and row["seq"] <= before and row["version"] <= self.local.mirror(zone, name)[0]:
                    continue
                fresh.append((name, row["version"], value, writer, row["updated_at"]))
                changed.append((name, value, writer))
            self.local.saw(zone, seen, fresh)
            after = upto
            if not page["more"]:
                break
        upto = max(before, after if read is None else read)
        self.local.set_token(zone, upto)
        self._read_on(zone, start, upto, read is None, generation)
        if read is None and not self.local.get(f"versions_read:{zone}"):
            self.local.put(f"versions_read:{zone}", True)
        if (whole or read is None) and self.local.get(f"read_whole:{zone}") != upto:
            self.local.put(f"read_whole:{zone}", upto)
        return changed

    def get(self, label: str, name: str) -> tuple[int, object | None]:
        if self.refuses(label, name):
            return 0, None
        return self.local.mirror(self.zone_id(label), name)

    def all(self, label: str) -> dict[str, tuple[int, object, str]]:
        if self.refuses(label):
            return {}
        return self.local.mirror_all(self.zone_id(label))

    def save(self, label: str, name: str, value, *, owner: str | None = None) -> tuple[bool, object | None]:
        """Write one record on top of the version this device last saw. (False, current) on a conflict."""
        self._allow(label, name, value)
        info = self.zone(label, owner=owner)
        zone = info["zone"]  # type: ignore[index]
        base, _ = self.local.mirror(zone, name)
        saved, version, now, writer, updated = self.write(zone, name, value, base, mirrored=True)
        if saved:
            self.local.set_mirror(zone, name, version, value, self.hub.device, int(time.time() * 1000))
            return True, value
        self.local.set_mirror(zone, name, version, now, writer, updated)
        return False, now

    def write(self, zone: str, name: str, value, base: int, *, pad: bool = False,
              mirrored: bool = False) -> tuple[bool, int, object | None, str, int]:
        """Write one record of a zone (by id) over version ``base``, without touching the mirror.

        (True, new version, value, this device, now) when saved; (False, current version, current value or None,
        its writer, its time) on a conflict. ``pad`` pads the compressed body with zeros to its Padmé length, at
        least 1 KiB, so sizes say little (ADR-057 §2.4); readers stop at the end of the zlib stream.
        """
        if zone not in self._zones:
            self.refresh_zones()
        self._made(zone)
        known = self.local.newest(zone, name)
        mine = base >= known            # the caller's value is what the newest version known here holds, or newer
        for _ in range(MAX_FORWARD):
            *answer, late = self._write(zone, name, value, base, pad=pad, mirrored=mirrored)
            answer = tuple(answer)
            if answer[0] or not (late or self._conflict_older(zone, name, answer[1])):
                if answer[1]:
                    self.local.saw(zone, {name: answer[1]})
                if not answer[0] or answer[1] > known:
                    return answer
            else:
                self._refuse_older(zone, name)
                if not mine:
                    raise OlderState()  # what the newest version held isn't known to this caller
                if value is None and not answer[1]:
                    return True, known, None, self.hub.device, int(time.time() * 1000)      # to be deleted, and gone there
            # The Hub went back (a restored copy, or worse): written again until it is newer than what anybody knew.
            base = answer[1]
        raise OlderState()

    def _write(self, zone: str, name: str, value, base: int, *, pad: bool,
               mirrored: bool) -> tuple[bool, int, object | None, str, int, bool]:
        """``write``'s answer, and whether what is in the way was put there under a replaced key (_late)."""
        hashed = crypto.record_name(self.bundle().names, zone, name)
        generation, key = self.current(zone)
        body = {"n": name, "w": self.hub.device, "t": int(time.time() * 1000)}
        body.update({"d": True} if value is None else {"v": value})
        plain = zlib.compress(crypto.canonical(body), 6)
        if pad:
            plain += bytes(max(1024, crypto.padme(len(plain))) - len(plain))
        entry: dict[str, object] = {"name": hashed, "base": base, "generation": generation,
                                    "ciphertext": b64(crypto.seal(key, plain, crypto.record_ad(self.bundle().account, zone, hashed, generation, base + 1)))}
        if value is None:
            entry["deleted"] = True
        answer = self.hub.post(f"zones/{zone}/records", {"records": [entry]})
        if answer["saved"]:
            self._wrote(zone, [answer["saved"][0].get("seq")], mirrored)
            return True, answer["saved"][0]["version"], value, self.hub.device, int(time.time() * 1000), False
        current = answer["conflicts"][0]
        now, writer = None, current.get("writer", "")
        if current.get("ciphertext"):
            try:
                _, now, _deleted, writer = self._open(zone, current)
            except KeyComes:
                raise           # there is a value, only not readable yet: never "deleted"
            except (CryptoError, ValueError, KeyError):
                now = None
        late = bool(current.get("ciphertext")) and self._late(zone, name, current)
        return False, current["version"], None if late else now, writer, current.get("updated_at", 0), late

    def changes(self, zone: str, after: int):
        """Records of a zone (by id) changed after a sequence number, without touching the mirror.

        Yields (name, value or None, version, writer, updated_at); unreadable or forged rows are skipped. The last
        item is ("", None, seq, "", 0): the sequence to ask from next time.
        """
        while True:
            rows, after, more = self.changes_page(zone, after)
            yield from rows
            if not more:
                break
        yield "", None, after, "", 0

    def changes_page(self, zone: str, after: int, limit: int = 200) -> tuple[list[tuple[str, object | None, int, str, int]], int, bool]:
        """One page of a zone's (by id) change feed after a sequence number, without touching the mirror:
        ([(name, value or None, version, writer, updated_at)], the sequence to ask from next, whether more follow).
        Unreadable or forged rows are skipped, never returned. A record whose key this device is still to get ends the
        page, to be asked for again."""
        generation = self.local.get("zone_generations", {}).get(zone, 0)
        page = self.hub.get(f"zones/{zone}/changes?after={int(after)}&limit={int(limit)}")
        rows = []
        self._made(zone)
        seen: dict[str, int] = {}
        records, upto = whole_writes(page)
        for row in records:
            try:
                name, value, _deleted, writer = self._open(zone, row)
            except KeyComes:
                self.local.saw(zone, seen)
                return rows, int(after), False
            except (CryptoError, ValueError, KeyError):
                continue
            if self._older(zone, name, row["version"]):
                self._refuse_older(zone, name)
                continue
            if self._late(zone, name, row):
                continue
            seen[name] = row["version"]
            rows.append((name, value, row["version"], writer, row.get("updated_at", 0)))
        self.local.saw(zone, seen)
        self._read_on(zone, int(after), upto, not page["more"], generation)
        return rows, upto, bool(page["more"])

    def save_many(self, label: str, values: dict[str, object]) -> dict[str, tuple[bool, object | None]]:
        """``save`` for many records of one zone, at most 200 to a request: name -> (saved, the value now)."""
        for name in values:
            self._allow(label, name, values[name])
        info = self.zone(label)
        zone = info["zone"]  # type: ignore[index]
        out: dict[str, tuple[bool, object | None]] = {}
        pending = list(values)
        for start in range(0, len(pending), 200):
            # Each request's answers are mirrored before the next one goes out: ``_wrote`` may move the read position past them.
            saved, conflicts = self.write_many(zone, [(name, values[name], self.local.mirror(zone, name)[0])
                                                      for name in pending[start:start + 200]], mirrored=True)
            now_ms = int(time.time() * 1000)
            for name, version in saved.items():
                self.local.set_mirror(zone, name, version, values[name], self.hub.device, now_ms)
                out[name] = (True, values[name])
            for name, (version, now, writer, updated) in conflicts.items():
                self.local.set_mirror(zone, name, version, now, writer, updated)
                out[name] = (False, now)
        return out

    def write_many(self, zone: str, items: list[tuple[str, object, int]], *, pad: bool = False,
                   mirrored: bool = False
                   ) -> tuple[dict[str, int], dict[str, tuple[int, object | None, str, int]]]:
        """Write records of a zone (by id), each (name, value or None to delete, base version), at most 200 to a request,
        without touching the mirror. Answers ({name: new version}, {name: (current version, current value or None,
        its writer, its time)}) for the conflicts. ``pad`` as for ``write``; ``mirrored`` as for ``_wrote``."""
        generation, key = self.current(zone)
        account, names = self.bundle().account, self.bundle().names
        saved: dict[str, int] = {}
        conflicts: dict[str, tuple[int, object | None, str, int]] = {}
        self._made(zone)
        bases = {name: (value, base) for name, value, base in items}
        older, late = False, set()
        start = 0
        while start < len(items):
            by_hash: dict[str, str] = {}
            entries = []
            size = 0
            for name, value, base in items[start:start + 200]:
                hashed = crypto.record_name(names, zone, name)
                body = {"n": name, "w": self.hub.device, "t": int(time.time() * 1000)}
                body.update({"d": True} if value is None else {"v": value})
                plain = zlib.compress(crypto.canonical(body), 6)
                if pad:
                    plain += bytes(max(1024, crypto.padme(len(plain))) - len(plain))
                entry: dict[str, object] = {"name": hashed, "base": base, "generation": generation,
                                            "ciphertext": b64(crypto.seal(key, plain, crypto.record_ad(account, zone, hashed, generation, base + 1)))}
                if value is None:
                    entry["deleted"] = True
                size += len(str(entry["ciphertext"])) + 256
                if entries and size > MAX_REQUEST:
                    break                           # the rest goes with the next one
                entries.append(entry)
                by_hash[hashed] = name
            start += len(entries)
            answer = self.hub.post(f"zones/{zone}/records", {"records": entries})
            for row in answer.get("saved", []):
                name = by_hash.get(row.get("name"))
                if name is not None:
                    saved[name] = row["version"]
            for current in answer.get("conflicts", []):
                name = by_hash.get(current.get("name"))
                if name is None:
                    continue
                now, writer = None, current.get("writer", "")
                if current.get("ciphertext"):
                    try:
                        _, now, _deleted, writer = self._open(zone, current)
                    except KeyComes:
                        raise
                    except (CryptoError, ValueError, KeyError):
                        now = None
                    if self._late(zone, name, current):
                        late.add(name)
                conflicts[name] = (current["version"], now, writer, current.get("updated_at", 0))
            self._wrote(zone, [row.get("seq") for row in answer.get("saved", [])], mirrored)
            # Where the Hub went back, one at a time as in ``write``.
            for name in by_hash.values():
                version = saved.get(name) or (conflicts[name][0] if name in conflicts else None)
                if version is None or (name in saved and version > self.local.newest(zone, name)) or \
                        (name in conflicts and name not in late and not self._conflict_older(zone, name, version)):
                    continue
                conflicts.pop(name, None)
                saved.pop(name, None)
                try:
                    answer_one = self.write(zone, name, *bases[name], pad=pad, mirrored=mirrored)
                except OlderState:
                    older = True
                    continue
                if answer_one[0]:
                    saved[name] = answer_one[1]
                else:
                    conflicts[name] = answer_one[1:]
            self.local.saw(zone, {name: saved.get(name) or conflicts[name][0] for name in by_hash.values()
                                  if name in saved or name in conflicts and conflicts[name][0]})
        if older:
            raise OlderState()
        return saved, conflicts

    # ------------------------------------------------------------ blobs (one ciphertext each, the same from any source)
    def blob_id(self, zone: str, data: bytes) -> str:
        _generation, key = self.current(zone)
        return crypto.blob_id(key, zone, data)

    def missing(self, zone: str, ids: list[str]) -> set[str]:
        out: set[str] = set()
        for start in range(0, len(ids), 1000):
            out.update(self.hub.post(f"zones/{zone}/blobs/check", {"ids": ids[start:start + 1000]})["missing"])
        return out

    def seal_blob(self, zone: str, data: bytes, pad_to: int | None = None) -> tuple[str, int, bytes]:
        """(id, generation, sealed bytes): generation (4) ‖ format ‖ nonce ‖ AEAD(length (4) ‖ data ‖ zero padding).

        No compression: sizes would then depend on content. ``pad_to`` is the plaintext length to pad to (Padmé, by the caller).
        """
        generation, key = self.current(zone)
        blob = crypto.blob_id(key, zone, data)
        target = max(len(data), pad_to or 0)
        body = len(data).to_bytes(4, "big") + data + bytes(target - len(data))
        sealed = generation.to_bytes(4, "big") + crypto.seal(key, body, crypto.blob_ad(self.bundle().account, zone, blob, generation))
        if len(sealed) > MAX_BLOB:
            raise ValueError("a piece would be larger than the Hub accepts")
        return blob, generation, sealed

    def upload(self, zone: str, blob: str, sealed: bytes) -> None:
        if code := self.room.closed():
            raise NoRoom(code, len(sealed))         # full a moment ago: not asked for each piece again
        try:
            self._retrying(lambda: self.hub.put_blob(zone, blob, sealed))
        except HubError as error:
            if is_full(error):
                self.room.refused(error)
            raise
        self.room.took(len(sealed))

    def put_blob(self, zone: str, data: bytes, pad_to: int | None = None) -> tuple[str, int]:
        blob, generation, sealed = self.seal_blob(zone, data, pad_to)
        if blob in self.missing(zone, [blob]):
            self.upload(zone, blob, sealed)
        return blob, generation

    def get_blob(self, zone: str, blob: str) -> bytes:
        if not BLOB_ID.fullmatch(blob):
            raise CryptoError("not a piece id")
        sealed = self._retrying(lambda: self.hub.get_blob(zone, blob))
        if len(sealed) > MAX_BLOB or len(sealed) < 5:
            raise CryptoError("a piece has the wrong size")
        generation = int.from_bytes(sealed[:4], "big")
        key = self.key(zone, generation)
        body = crypto.open_sealed(key, sealed[4:], crypto.blob_ad(self.bundle().account, zone, blob, generation))
        length = int.from_bytes(body[:4], "big")
        if length > len(body) - 4 or any(body[4 + length:]):
            raise CryptoError("a piece is malformed")
        data = body[4:4 + length]
        if crypto.blob_id(key, zone, data) != blob:
            raise CryptoError("a piece did not match its name")
        return data

    def list_blobs(self, zone: str) -> list[dict]:
        return self.hub.get(f"zones/{zone}/blobs")["blobs"]

    def delete_blobs(self, zone: str, ids: list[str]) -> None:
        for start in range(0, len(ids), 1000):
            self.hub.post(f"zones/{zone}/blobs/delete", {"ids": ids[start:start + 1000]})

    @staticmethod
    def _retrying(action, attempts: int = 4):
        for attempt in range(attempts):
            try:
                return action()
            except HubError as error:
                if error.status == 429 and error.retry_after and error.retry_after <= 120 and attempt + 1 < attempts:
                    time.sleep(error.retry_after)
                    continue
                raise
        return None
