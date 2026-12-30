# SPDX-License-Identifier: Apache-2.0

"""Photos library sync: deletions, albums, edits, favourites and captions.

connect_photos.py moves the files. This moves what the person did with them,
end-to-end encrypted, in the Luma Connect Sync zone ``photos-library``
(sealed by luma-connect-syncd under the zone key, written over a known version).

A photo is named by its SHA-256, the same on every device. Records:

- ``p:<first two hex digits>``: the state of every photo whose fingerprint
  starts with them, ``{sha: {...}}``; a photo with no state is left out.
  ``f`` favourite, ``c`` caption, ``pl`` place, ``e`` Photos' reversible
  adjustments (photos_adjustments.py; no file is rendered), ``t`` in
  Recently Deleted since (ms), ``x`` deleted for good (ms; kept, so a
  device that comes back later never brings the photo back), ``al``
  ``{album id: position}``.
- ``a:<album id>``: ``{"n": name, "c": created}``; a deleted album is the
  record's tombstone.

Each pass is a three-way merge per photo and field: what this device has now,
what it last agreed with the account (the base), and the account's record.
A side that did not move takes the other's value; when both moved, the
account's record wins.

Safety rules:
- A deletion is only ever read from the Trash: Photos' Recently Deleted, or
  a library file in the freedesktop Trash. A missing file, an empty or a new
  catalog is never a deletion. Emptying is read only from a photo that was in
  the Trash and is gone from it.
- A deleted photo goes to this device's Trash; one emptied elsewhere is
  removed only from this device's Trash, and only once its file is gone from
  the account too (``stored``: connect_photo_files.py deletes it there, under
  the guard for many at once). A photo still in this library when it was
  emptied elsewhere goes to the Trash, so it can still be restored.
- After DAYS in Recently Deleted a photo is deleted for good, by the device
  that notices first; never while this device's clock is wrong.
- Added or restored here after it was deleted for good: it is this person's
  photo again, on every device (``buried``: gone from here before).
- A new catalog (made again, another disk) agrees nothing: it takes the
  account's albums and states and sends nothing it lacks.
- More than half of the library going to the Trash at once (and at least 20)
  is held in either direction until the person has answered (``trash`` in the
  result; connect_photo_files.py asks). One answer is for every device: a
  "Delete" is in the record ``y:agreed`` as the times of those deletions,
  ``{"r": [[from, to, written], ...]}`` (ms), sent before the deletions. It
  is about Recently Deleted: whether they go for good is asked by itself.
- The copy of the zone, its change token, the merge base, what waits to go out
  and the tombstones are kept per Luma account, in a file of its own, under
  the account GetZone names. Another account starts with none of it; going
  back goes on where it stopped. The library itself belongs to one account
  (connect_library.py): for another this never runs. A library taken on or
  given up by an account agrees nothing with it (``tenure``).
- No key ever reaches this process: luma-connect-syncd seals and opens the
  records (its records interface, ADR-057 Amendment 1). Nothing syncs while
  Sync is off or this device has not joined.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.parse import quote, unquote, urlparse

from .connect_guard import file_identity, mass_drop, same_file

ZONE = "photos-library"
FIELDS = ("f", "c", "pl", "e")
# Writes are shared with luma-connect-syncd (600 an hour per device on the
# Hub); this pass keeps to half and a burst, the rest waits for the next pass.
WRITES_PER_HOUR = 300
WRITE_BURST = 300
CONFLICT_ROUNDS = 3
MOST_TO_A_CALL = 4 * 1024 * 1024
AGREED = "y:agreed"
AGREED_GAP_MS, AGREED_MOST, AGREED_DAYS = 60_000, 200, 90
ACCOUNT_ROUNDS = 3
DAYS = 30
DAY_MS = 86_400_000
_CHUNK = 1024 * 1024


class PhotoLibrarySyncError(RuntimeError):
    pass


class ZoneUnavailable(PhotoLibrarySyncError):
    """Sync can't carry the library on this device now (not set up, off, waiting for a key)."""


class AccountChanged(PhotoLibrarySyncError):
    """Another Luma account may be signed in now: nothing known goes on until GetZone says whose the zone is."""


# ── The zone ───────────────────────────────────────────────────────────────

def _data_home(environment: dict[str, str] | None) -> Path:
    env = os.environ if environment is None else environment
    return Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME", str(Path.home()))) / ".local" / "share")


BUS_NAME = "org.projectluma.ConnectSync1"
OBJECT_PATH = "/org/projectluma/ConnectSync1"
RECORDS = "org.projectluma.ConnectSync1.Records"
ERROR = "org.projectluma.ConnectSync1.Error."
# Why Sync can't carry the zone now (wait and try again later), as luma-connect-syncd names it.
UNAVAILABLE = {"Off": "Sync is turned off on this device", "NotMember": "this device has not joined Sync yet",
               "SignedOut": "this device is not signed in to Luma Connect",
               "UnknownZone": "this Luma Connect Sync has no photo library records yet",
               "Offline": "Luma Connect can't be reached"}
CALL_TIMEOUT_MS = 120_000


class RecordsClient:
    """luma-connect-syncd's records interface (org.projectluma.ConnectSync1.Records) on the session bus.

    Each client has a connection of its own. The service refuses a connection that hasn't asked GetZone since
    the sign-in changed; on the process's shared connection, a GetZone of one thread would let another thread
    go on writing the account before into the new one.
    """
    INTERFACE = RECORDS

    def __init__(self) -> None:
        self.connection = None
        self.context = None
        self._moved = False

    def _connect(self):
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        if self.connection is not None and not self.connection.is_closed():
            return self.connection
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        self.context = GLib.MainContext.new()
        self.context.push_thread_default()
        try:
            self.connection = Gio.DBusConnection.new_for_address_sync(
                Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None), flags, None, None)
            self.connection.signal_subscribe(BUS_NAME, BUS_NAME, "StateChanged", OBJECT_PATH, None,
                                             Gio.DBusSignalFlags.NONE, self._state_changed)
        finally:
            self.context.pop_thread_default()
        return self.connection

    def _state_changed(self, *_args) -> None:
        self._moved = True

    def changed(self) -> bool:
        """Whether Sync's state (the account, on or off) changed since the last call of this."""
        while self.context is not None and self.context.pending():
            self.context.iteration(False)
        moved, self._moved = self._moved, False
        return moved

    def close(self) -> None:
        connection, self.connection = self.connection, None
        if connection is not None and not connection.is_closed():
            connection.close_sync(None)

    def call(self, method: str, signature: str, *args):
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        try:
            reply = self._connect().call_sync(BUS_NAME, OBJECT_PATH, self.INTERFACE, method, GLib.Variant(signature, args),
                                              GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None)
        except GLib.Error as error:
            remote = Gio.DBusError.get_remote_error(error) or ""
            code = remote[len(ERROR):] if remote.startswith(ERROR) else ""
            if code == "AccountChanged":
                raise AccountChanged("another Luma account may be signed in now") from None
            if code in UNAVAILABLE:
                raise ZoneUnavailable(UNAVAILABLE[code]) from None
            if remote in ("org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.UnknownInterface",
                          "org.freedesktop.DBus.Error.UnknownMethod") or code == "UnknownMethod":
                raise ZoneUnavailable("this Luma Connect Sync has no records interface yet") from None
            Gio.DBusError.strip_remote_error(error)
            raise self.refused(code, error.message) from None
        return json.loads(reply.unpack()[0])

    @staticmethod
    def refused(_code: str, text: str) -> Exception:
        return PhotoLibrarySyncError(f"Luma Connect Sync: {text}")

    def status(self, zone: str) -> dict:
        return self.call("GetZone", "(s)", zone)

    def fetch_changes(self, zone: str, token: int) -> dict:
        return self.call("FetchChanges", "(st)", zone, int(token))

    def put(self, zone: str, records: list[dict]) -> dict:
        return self.call("Put", "(ss)", zone, json.dumps(records))


class Mirror:
    """This process's copy of one account's zone (the base of every write) and its own small values
    (the merge base, the write budget). One file for each account, so no query can mix two.
    Never a key: records are sealed and opened in luma-connect-syncd."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=20)
        os.chmod(path, 0o600)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tokens(zone TEXT PRIMARY KEY, seq INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS mirror(zone TEXT NOT NULL, name TEXT NOT NULL, version INTEGER NOT NULL,
                deleted INTEGER NOT NULL, value TEXT, writer TEXT, updated_at INTEGER, PRIMARY KEY(zone, name));
        """)

    def close(self) -> None:
        self.db.close()

    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value) -> None:
        self.db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    def token(self) -> int:
        row = self.db.execute("SELECT seq FROM tokens WHERE zone=?", (ZONE,)).fetchone()
        return row[0] if row else 0

    def set_token(self, seq: int) -> None:
        self.db.execute("INSERT INTO tokens VALUES(?,?) ON CONFLICT(zone) DO UPDATE SET seq=excluded.seq", (ZONE, int(seq)))

    def record(self, name: str) -> tuple[int, object | None]:
        row = self.db.execute("SELECT version,deleted,value FROM mirror WHERE zone=? AND name=?", (ZONE, name)).fetchone()
        if not row:
            return 0, None
        return row[0], (None if row[1] else json.loads(row[2]))

    def records(self) -> dict[str, object]:
        rows = self.db.execute("SELECT name,value FROM mirror WHERE zone=? AND deleted=0", (ZONE,)).fetchall()
        return {name: json.loads(value) for name, value in rows}

    def set_record(self, name: str, version: int, value, writer: str = "", updated: int = 0) -> None:
        self.db.execute("INSERT INTO mirror VALUES(?,?,?,?,?,?,?) ON CONFLICT(zone,name) DO UPDATE SET version=excluded.version,"
                        "deleted=excluded.deleted,value=excluded.value,writer=excluded.writer,updated_at=excluded.updated_at",
                        (ZONE, name, int(version), 1 if value is None else 0, None if value is None else json.dumps(value),
                         writer, int(updated or 0)))


def mirror_path(environment: dict[str, str] | None, account: str) -> Path:
    """Where this device keeps its copy of ``account``'s zone. The name is opaque: hashed, never a path."""
    name = hashlib.sha256(account.encode()).hexdigest()[:32]
    return _data_home(environment) / "luma" / "connect" / f"photos-library-{name}.sqlite"


class Zone:
    """The photos-library zone through luma-connect-syncd's records interface (ADR-057 Amendment 1).

    The service seals and opens every record with the zone key; this process never reads a key or Sync's
    state. It keeps its own copy of the zone, whose versions are the base of the next write, and its change
    token. A stale write comes back with the account's record, which the next round merges.

    ``open`` asks whose zone it is and takes up that account's copy. Once the account may have changed, every
    call raises AccountChanged until ``open`` is called again: a copy never meets another account's zone.
    """

    def __init__(self, environment: dict[str, str] | None = None, *, client=None) -> None:
        self.environment = environment
        self.client = client or RecordsClient()
        self.account = ""
        self.local: Mirror | None = None
        try:
            self.open()
        except BaseException:
            if client is None:
                self.client.close()
            raise

    def _whose(self) -> str:
        """The account GetZone names; raises ZoneUnavailable when there is none."""
        self.client.changed()               # what changed before the question is in the answer
        status = self.client.status(ZONE)
        state = status.get("state")
        if state != "available":
            raise ZoneUnavailable({"off": UNAVAILABLE["Off"], "not-member": UNAVAILABLE["NotMember"],
                                   "unknown-zone": UNAVAILABLE["UnknownZone"]}.get(state, f"Sync says {state}"))
        account = status.get("account")
        if not isinstance(account, str) or not account:
            raise ZoneUnavailable("this Luma Connect Sync doesn't say which Luma account it is; it needs an update")
        return account

    def open(self) -> None:
        self._leave()
        account = self._whose()
        self.local = Mirror(mirror_path(self.environment, account))
        self.account = account

    def _leave(self) -> None:
        self.account = ""
        local, self.local = self.local, None
        if local is not None:
            local.close()

    def close(self) -> None:
        self._leave()
        self.client.close()

    def check(self) -> None:
        """Raises AccountChanged unless this is still the zone of the account ``local`` is about."""
        if not self.account:
            raise AccountChanged("another Luma account may be signed in now")
        if self.client.changed():
            try:
                account = self._whose()
            except BaseException:
                self._leave()
                raise
            if account != self.account:
                self._leave()               # the service takes this connection for the new account's now
                raise AccountChanged("another Luma account is signed in now")

    def _call(self, method, *args) -> dict:
        self.check()
        try:
            return method(ZONE, *args)
        except AccountChanged:
            self._leave()
            raise

    def fetch(self) -> int:
        """Records changed since the last fetch, into the copy; how many changed."""
        changed = 0
        while True:
            self.check()
            page = self._call(self.client.fetch_changes, self.local.token())
            for row in page.get("records", []):
                self.local.set_record(row["name"], row["version"], None if row.get("deleted") else row.get("value"),
                                      row.get("writer", ""), row.get("updated", 0))
                changed += 1
            # Kept only once the page is applied: a crash re-reads it, never skips it.
            self.local.set_token(page.get("token", 0))
            if not page.get("more"):
                return changed

    def value(self, name: str):
        return self.local.record(name)[1]

    def names(self) -> dict[str, object]:
        return self.local.records()

    def save(self, name: str, value) -> tuple[bool, object]:
        return self.save_many({name: value})[name]

    def save_many(self, values: dict[str, object]) -> dict[str, tuple[bool, object]]:
        """Write each record over the version last seen, at most 200 and 4 MB to a call (the service takes 8): name -> (saved, the value now)."""
        out: dict[str, tuple[bool, object]] = {}
        names = list(values)
        start = 0
        while start < len(names):
            chunk, size = [], 0
            for name in names[start:start + 200]:
                size += len(json.dumps(values[name], ensure_ascii=False)) + 300
                if chunk and size > MOST_TO_A_CALL:
                    break
                chunk.append(name)
            start += len(chunk)
            self.check()
            answer = self._call(self.client.put, [{"name": name, "value": values[name],
                                                   "base": self.local.record(name)[0]} for name in chunk])
            for row in answer.get("saved", []):
                if row.get("name") in values:
                    self.local.set_record(row["name"], row["version"], values[row["name"]], "", int(time.time() * 1000))
                    out[row["name"]] = (True, values[row["name"]])
            for row in answer.get("conflicts", []):
                if row.get("name") in values:
                    now = None if row.get("deleted") else row.get("value")
                    self.local.set_record(row["name"], row["version"], now, row.get("writer", ""), row.get("updated", 0))
                    out[row["name"]] = (False, now)
            for name in chunk:
                out.setdefault(name, (False, self.value(name)))
        return out

    def get(self, key: str, default=None):
        return self.local.get(key, default)

    def put(self, key: str, value) -> None:
        self.local.put(key, value)


# ── This device's library ──────────────────────────────────────────────────

def catalog_path(environment: dict[str, str] | None = None) -> Path:
    return _data_home(environment) / "luma-photos" / "library.sqlite3"


def damaged(error: BaseException) -> bool:
    """SQLITE_CORRUPT or SQLITE_NOTADB: a power cut on a disk that hadn't kept its word, a dying disk."""
    return isinstance(error, sqlite3.DatabaseError) and (getattr(error, "sqlite_errorcode", 0) or 0) & 0xFF in (11, 26)


def _sound(path: Path, *, again: bool = False) -> bool:
    try:
        with closing(sqlite3.connect(path, timeout=20)) as db:
            if again:
                db.execute("REINDEX")
                db.commit()
            return db.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok"
    except sqlite3.DatabaseError as error:
        if not damaged(error):
            raise                               # locked, or no room: nothing is known about it
        return False


def mend(environment: dict[str, str] | None) -> str:
    """Photos' catalog and this device's copies of the account's records, each made whole again. A copy of a damaged
    catalog stays beside it. Its indexes are made anew, which is enough when the rows are right; else it is set aside, and
    Photos' next one takes the pictures from the folder and albums, favourites and captions from the account (a new
    catalog agrees nothing, so nothing is deleted anywhere). No file of a person is touched. "": nothing was damaged."""
    said = []
    catalog = catalog_path(environment)
    mirrors = sorted((_data_home(environment) / "luma" / "connect").glob("photos-library-*.sqlite"))
    for path in [catalog, *mirrors]:
        if not path.is_file() or _sound(path):
            continue
        beside = path.with_name("library-damaged.sqlite3")
        if path == catalog:
            shutil.copy2(path, beside)
        if _sound(path, again=True):
            said.append(f"{path.name}: its indexes were damaged and are made anew")
            continue
        for end in ("-wal", "-shm", ""):
            Path(f"{path}{end}").unlink(missing_ok=True)
        said.append(f"{path.name}: was damaged; a new one takes what the account has")
    if not catalog.exists() and said:
        from .photos_backend import PhotoLibrary
        PhotoLibrary(catalog)
    return "; ".join(said)


def photos_data(environment: dict[str, str] | None = None) -> Path:
    """Where Photos keeps what it deletes: from its sandbox it can't open, restore or empty the person's own Trash."""
    env = os.environ if environment is None else environment
    own = Path(env.get("HOME", str(Path.home()))) / ".var" / "app" / "org.projectluma.Photos" / "data"
    return own if own.is_dir() else _data_home(environment)


def trash_folders(environment: dict[str, str] | None = None) -> tuple[Path, ...]:
    """Where a deleted photo waits: the person's Trash and Photos' own (its Flatpak data folder)."""
    env = os.environ if environment is None else environment
    home = Path(env.get("HOME", str(Path.home())))
    return (_data_home(environment) / "Trash" / "files",
            home / ".var" / "app" / "org.projectluma.Photos" / "data" / "Trash" / "files")


def _path(uri: str | None) -> Path | None:
    if not uri:
        return None
    parsed = urlparse(uri)
    return Path(unquote(parsed.path)) if parsed.scheme == "file" else None


def _ms(value) -> int:
    from datetime import datetime, timezone
    if isinstance(value, (int, float)):
        return int(value)
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return int(time.time() * 1000)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return int(when.timestamp() * 1000)


def _media(path: Path) -> bool:
    """A photo or video connect_photos would sync, by name and by its first bytes."""
    from .connect_photos import MEDIA_SUFFIXES, sniff
    if path.suffix.casefold() not in MEDIA_SUFFIXES or not path.is_file():
        return False
    try:
        with path.open("rb") as stream:
            return sniff(stream.read(64)) is not None
    except OSError:
        return False


def _hash(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(_CHUNK), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def trash_entries(environment: dict[str, str] | None = None) -> dict[str, tuple[Path, Path, int]]:
    """Real original path -> (trashinfo, trashed file, deleted ms) for the freedesktop Trash."""
    from datetime import datetime
    home = _data_home(environment) / "Trash"
    found: dict[str, tuple[Path, Path, int]] = {}
    try:
        entries = list((home / "info").glob("*.trashinfo"))
    except OSError:
        return found
    env = os.environ if environment is None else environment
    for entry in entries:
        original, when = "", 0
        try:
            for line in entry.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Path="):
                    original = unquote(line[5:].strip())
                    if not original.startswith("/"):
                        original = str(Path(env.get("HOME", "/")) / original)
                elif line.startswith("DeletionDate="):
                    try:
                        when = int(datetime.fromisoformat(line[13:].strip()).timestamp() * 1000)
                    except ValueError:
                        when = 0
        except OSError:
            continue
        if original:
            found[os.path.realpath(original)] = (entry, home / "files" / entry.name[:-len(".trashinfo")],
                                                 when or int(time.time() * 1000))
    return found


class Library:
    """What this device holds: the Photos catalog (when Photos has made one) and the library files."""

    def __init__(self, environment: dict[str, str] | None, root: Path, cache: dict[str, list],
                 known: dict[str, str], same_catalog: bool = False, told: list[str] | None = None) -> None:
        self.environment = environment
        # The catalog this device last agreed with: a Recently Deleted copy whose row is gone from it
        # was destroyed in Photos (its own permanent delete), never lost with a catalog made again.
        self.same_catalog = same_catalog
        self.gone: set[str] = set()
        self.told = set(told or [])            # copies emptied in Photos that an earlier pass dealt with
        self.emptied: dict[str, str] = {}      # copy id -> sha: emptied in Photos since
        self.root = Path(os.path.realpath(root))
        self.database = catalog_path(environment)
        self.catalog = self.database.is_file()
        self.known = dict(known)               # copy id -> sha, for copies in the Trash
        unresolved = str(root)
        self.by_path: dict[str, list] = {}
        for key, entry in cache.items():
            real = str(self.root) + key[len(unresolved):] if key.startswith(unresolved + os.sep) else os.path.realpath(key)
            self.by_path[real] = entry
        self.trash = trash_entries(environment)
        self.photos: dict[str, dict] = {}      # sha -> view
        self.albums: dict[str, dict] = {}      # album id -> {"n", "c"}
        self.album_names: dict[str, str] = {}  # name.casefold() -> album id
        self.asset_sha: dict[str, str] = {}
        self.confirmed = 0                     # how many Photos said it would delete for good, and the person agreed
        self._read()

    def _inside(self, path: Path | None) -> bool:
        return path is not None and str(path).startswith(str(self.root) + os.sep)

    def _read(self) -> None:
        seen_paths: set[str] = set()
        if self.catalog:
            connection = sqlite3.connect(self.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
            connection.row_factory = sqlite3.Row
            try:
                assets = {row["id"]: row for row in connection.execute("SELECT id,favorite,caption,place FROM assets")}
                copies = connection.execute("SELECT id,asset_id,uri,bytes,trashed,original_uri,deleted_at FROM copies").fetchall()
                albums = connection.execute("SELECT id,name,created_at FROM albums").fetchall()
                members = connection.execute("SELECT album_id,asset_id,position FROM album_assets").fetchall()
                edits = {row["key"][len("photos.adjustments."):]: row["value"] for row in connection.execute(
                    "SELECT key,value FROM metadata WHERE key LIKE 'photos.adjustments.%'")}
                said = connection.execute("SELECT value FROM metadata WHERE key='photos.emptied'").fetchone()
                try:
                    said = json.loads(said[0]) if said else {}
                    if 0 <= time.time() - float(said.get("at", 0)) < 7 * 86400:
                        self.confirmed = int(said.get("count", 0))
                    emptied = [(str(copy_id), str(sha), int(at)) for copy_id, sha, at, original in said.get("photos", [])
                               if original and self._inside(Path(os.path.realpath(_path(original))))]
                except (TypeError, ValueError, AttributeError):
                    emptied = []
            finally:
                connection.close()
            if self.same_catalog:
                rows = {copy["id"] for copy in copies}
                for copy_id, sha in list(self.known.items()):
                    if copy_id.startswith("path:") or copy_id in rows:
                        continue
                    self.gone.add(copy_id)
                    self._view(sha, None)["copies"].append({"id": copy_id, "trashed": True, "present": False,
                                                            "path": None, "gone": True})
                for copy_id, sha, at in emptied:
                    if copy_id in rows or copy_id in self.told:
                        continue
                    self.emptied[copy_id] = sha
                    if copy_id not in self.known:
                        view = self._view(sha, None)
                        view["copies"].append({"id": copy_id, "trashed": True, "present": False, "path": None, "gone": True})
                        view["emptied_at"] = at
            for album in albums:
                self.albums[album["id"]] = {"n": album["name"], "c": album["created_at"]}
                self.album_names[album["name"].casefold()] = album["id"]
            for copy in copies:
                path = _path(copy["uri"])
                original = _path(copy["original_uri"])
                if copy["trashed"]:
                    if not self._inside(Path(os.path.realpath(original)) if original else None):
                        continue
                    sha = self.known.get(copy["id"])
                    if sha is None:
                        entry = self.by_path.get(os.path.realpath(original))
                        sha = entry[2] if entry and entry[0] == copy["bytes"] else (_hash(path) if path else None)
                    if sha is None:
                        continue
                    self.known[copy["id"]] = sha
                    present = bool(path and path.is_file())
                    view = self._view(sha, copy["asset_id"])
                    view["copies"].append({"id": copy["id"], "trashed": True, "present": present, "path": path})
                    if present:
                        view["trashed_at"] = max(view.get("trashed_at", 0), _ms(copy["deleted_at"]))
                    continue
                real = Path(os.path.realpath(path)) if path else None
                if not self._inside(real):
                    continue
                present = real.is_file()
                binned = self.trash.get(str(real)) if not present else None
                entry = self.by_path.get(str(real))
                if entry and entry[0] == copy["bytes"]:
                    sha = entry[2]
                elif binned:
                    sha = self.known.get(copy["id"]) or _hash(binned[1])   # deleted in Files since the last scan
                elif copy["id"] in self.known:
                    sha = _hash(real) if present else self.known[copy["id"]]        # present: just restored here
                else:
                    sha = None
                if sha is None:
                    continue  # not hashed yet: the next pass, after connect_photos scanned it
                if binned or not present:
                    self.known[copy["id"]] = sha
                seen_paths.add(str(real))
                view = self._view(sha, copy["asset_id"])
                view["copies"].append({"id": copy["id"], "trashed": False, "present": present, "path": real,
                                       "binned": binned})
                if binned and binned[1].exists():
                    view["trashed_at"] = max(view.get("trashed_at", 0), binned[2])
            for sha, view in self.photos.items():
                asset = assets.get(view["asset"])
                if asset is None:
                    continue
                state: dict = {}
                if asset["favorite"]:
                    state["f"] = 1
                if asset["caption"]:
                    state["c"] = asset["caption"]
                if asset["place"]:
                    state["pl"] = asset["place"]
                try:
                    adjustments = json.loads(edits.get(view["asset"], "{}"))
                except ValueError:
                    adjustments = {}
                if isinstance(adjustments, dict) and adjustments:
                    state["e"] = adjustments
                view["state"] = state
            by_asset: dict[str, str] = {view["asset"]: sha for sha, view in self.photos.items()}
            self.asset_sha = by_asset
            for member in members:
                sha = by_asset.get(member["asset_id"])
                if sha is not None and member["album_id"] in self.albums:
                    self.photos[sha]["state"].setdefault("al", {})[member["album_id"]] = member["position"]
        # Library files Photos hasn't catalogued (or no catalog at all): files only. A library file
        # deleted in Files since the last scan is in the Trash, not in the scan: hashed there, once.
        files = {real: entry[2] for real, entry in self.by_path.items()}
        for real, (_info, trashed, _when) in self.trash.items():
            if real not in files and real not in seen_paths and self._inside(Path(real)) and _media(trashed):
                sha = self.known.get(f"path:{real}") or _hash(trashed)
                if sha:
                    files[real] = self.known[f"path:{real}"] = sha
        for real, sha in files.items():
            if real in seen_paths or sha in self.photos:
                continue
            present = os.path.isfile(real)
            binned = self.trash.get(real) if not present else None
            view = self._view(sha, None)
            view["copies"].append({"id": None, "trashed": False, "present": present, "path": Path(real),
                                   "binned": binned})
            view["files_only"] = True
            if binned and binned[1].exists():
                view["trashed_at"] = max(view.get("trashed_at", 0), binned[2])

    def _view(self, sha: str, asset: str | None) -> dict:
        view = self.photos.get(sha)
        if view is None:
            view = self.photos[sha] = {"asset": asset, "copies": [], "state": {}}
        elif view["asset"] is None and asset is not None:
            view["asset"] = asset
        return view

    def status(self, sha: str) -> str:
        """live, trashed, emptied (was in the Trash, gone from it) or unknown (files missing, not in the Trash)."""
        view = self.photos.get(sha)
        if view is None:
            return "absent"
        copies = view["copies"]
        if any(copy["present"] and not copy["trashed"] for copy in copies):
            return "live"
        if any(copy["trashed"] and copy["present"] for copy in copies) or \
                any(copy.get("binned") and copy["binned"][1].exists() for copy in copies):
            return "trashed"
        if any(copy["trashed"] for copy in copies):
            return "emptied"
        return "unknown"

    def due(self, sha: str, base: dict, now: int) -> bool:
        """In Recently Deleted for DAYS, by the account's date and by this device's."""
        since = max(int(base.get("t") or 0), int(self.photos[sha].get("trashed_at") or 0)) if sha in self.photos else 0
        return bool(now and since and 0 < now - since and now - since >= DAYS * DAY_MS and self.status(sha) == "trashed")

    def local_state(self, sha: str, base: dict, now: int = 0, buried: bool = False) -> dict | None:
        """This device's state for a photo, or None when it holds nothing of it. ``now``: the time, when both clocks
        agree on it. ``buried``: deleted for good and gone from here before; here again means the person wants it."""
        status = self.status(sha)
        if status == "absent":
            return None
        view = self.photos[sha]
        state = {key: value for key, value in view["state"].items()}
        if view.get("files_only"):
            # No catalog row: favourites, albums and edits are the base's.
            state = {key: value for key, value in base.items() if key not in ("t", "x")}
        if status == "trashed":
            state["t"] = base.get("t") or view.get("trashed_at") or int(time.time() * 1000)
            if base.get("x"):
                state["x"] = base["x"]
            elif self.due(sha, base, now):
                state["x"] = now
        elif status == "emptied" or (status == "unknown" and (base.get("t") or base.get("x"))):
            # In the Trash before, in neither the library nor the Trash now: emptied.
            if base.get("t") or base.get("x"):
                state["t"] = base.get("t") or view.get("trashed_at") or int(time.time() * 1000)
                state["x"] = base.get("x") or int(time.time() * 1000)
            elif view.get("emptied_at") and all(copy.get("gone") for copy in view["copies"]):
                state["t"] = state["x"] = view["emptied_at"]    # deleted and emptied since the last pass
            else:
                return None   # never agreed it was deleted: no opinion
        elif status == "unknown":
            for key in ("t", "x"):
                if key in base:
                    state[key] = base[key]
        elif base.get("x") and not buried:
            state["x"] = base["x"]   # emptied elsewhere and still here: the Trash will take it
        return state

    # ── applying the account's state ────────────────────────────────────
    def _catalog(self):
        from .photos_backend import PhotoLibrary
        return PhotoLibrary(self.database)

    def backup(self) -> None:
        """One copy of the catalog before the first change sync makes to it."""
        if not self.catalog:
            return
        target = self.database.with_name("library-before-connect-sync.sqlite3")
        if target.exists():
            return
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        source = sqlite3.connect(self.database.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
        try:
            copy = sqlite3.connect(temporary)
            try:
                source.backup(copy)
            finally:
                copy.close()
            os.replace(temporary, target)
        finally:
            source.close()
            temporary.unlink(missing_ok=True)

    def apply(self, sha: str, before: dict, after: dict) -> list[str]:
        """Bring this device to ``after``. Returns what could not be done (empty when all was)."""
        view = self.photos[sha]
        failed: list[str] = []
        catalog = self._catalog() if self.catalog and view["asset"] else None
        status = self.status(sha)
        if catalog is not None:
            asset = view["asset"]
            if bool(after.get("f")) != bool(before.get("f")):
                catalog.set_favorite(asset, bool(after.get("f")))
            if after.get("c", "") != before.get("c", "") or after.get("pl", "") != before.get("pl", ""):
                catalog.set_metadata(asset, caption=after.get("c", ""), place=after.get("pl", ""))
            if after.get("e", {}) != before.get("e", {}):
                from .photos_adjustments import AdjustmentStore, changed_settings
                try:
                    AdjustmentStore(self.database).update(asset, changed_settings(before.get("e", {}), after.get("e", {})))
                except (ValueError, KeyError) as error:
                    failed.append(f"edit ({error})")
            albums_before, albums_after = before.get("al", {}), after.get("al", {})
            if albums_after != albums_before:
                with _writing(self.database) as connection:
                    for album, position in albums_after.items():
                        if album not in self.albums:
                            continue  # deleted, or not made here yet: the next pass
                        connection.execute("INSERT INTO album_assets(album_id,asset_id,position) VALUES(?,?,?) "
                                           "ON CONFLICT(album_id,asset_id) DO UPDATE SET position=excluded.position",
                                           (album, asset, position))
                    for album in set(albums_before) - set(albums_after):
                        connection.execute("DELETE FROM album_assets WHERE album_id=? AND asset_id=?", (album, asset))
        # The Trash.
        if after.get("x") and status in ("live", "trashed"):
            if status == "live":
                failed += self._to_trash(sha, catalog)
            else:
                failed += self._empty(sha, catalog)
        elif after.get("t") and not before.get("t") and status == "live":
            failed += self._to_trash(sha, catalog)
        elif before.get("t") and not after.get("t") and not after.get("x") and status == "trashed":
            failed += self._restore(sha, catalog)
        return failed

    def _to_trash(self, sha: str, catalog) -> list[str]:
        failed = []
        for copy in self.photos[sha]["copies"]:
            if copy["trashed"] or not copy["present"]:
                continue
            try:
                if copy["id"] and catalog is not None:
                    catalog.trash_copy(copy["id"], photos_data(self.environment))
                else:
                    _trash_file(copy["path"], self.environment)
            except (OSError, ValueError, KeyError) as error:
                failed.append(f"trash ({error})")
        return failed

    def _restore(self, sha: str, catalog) -> list[str]:
        failed = []
        for copy in self.photos[sha]["copies"]:
            try:
                if copy["trashed"] and copy["present"] and copy["id"] and catalog is not None:
                    catalog.restore_copy(copy["id"])
                elif copy.get("binned") and copy["binned"][1].exists():
                    info, file, _when = copy["binned"]
                    copy["path"].parent.mkdir(parents=True, exist_ok=True)
                    if copy["path"].exists():
                        raise FileExistsError(str(copy["path"]))
                    shutil.move(file, copy["path"])
                    info.unlink(missing_ok=True)
            except (OSError, ValueError, KeyError) as error:
                failed.append(f"restore ({error})")
        return failed

    def _empty(self, sha: str, catalog) -> list[str]:
        failed = []
        asset = self.photos[sha]["asset"]
        for copy in self.photos[sha]["copies"]:
            if copy.get("gone"):
                continue                        # destroyed in Photos already
            try:
                if copy.get("binned"):          # deleted in Files: in the person's Trash
                    info, file, _when = copy["binned"]
                    file.unlink(missing_ok=True)
                    info.unlink(missing_ok=True)
                if copy["id"] and catalog is not None and (copy["trashed"] or not copy["present"]):
                    if not copy["trashed"]:
                        catalog.mark_copy_trashed(copy["id"])   # never in Recently Deleted
                    catalog.delete_copy_permanently(copy["id"])
            except (OSError, ValueError, KeyError) as error:
                failed.append(f"empty ({error})")
        if asset and catalog is not None:
            # photos_backend leaves an orphaned asset's adjustments behind.
            with _writing(self.database) as connection:
                connection.execute("DELETE FROM metadata WHERE key=? AND NOT EXISTS(SELECT 1 FROM assets WHERE id=?)",
                                   (f"photos.adjustments.{asset}", asset))
        return failed

    def uncatalogued(self) -> set[str]:
        """Library files (in the library, not in a Trash) the catalog doesn't list."""
        return {str(copy["path"]) for view in self.photos.values() if view.get("files_only")
                for copy in view["copies"] if copy["present"]}

    def index(self, tried: set[str] = frozenset()) -> int:
        """Catalogue library files Photos hasn't seen yet, as Photos does when it opens. Never makes a catalog.

        Opening the catalog writes it, which is a local change: only when there is a file not tried before
        (Photos doesn't catalogue every format connect_photos syncs), or every pass would start the next.
        """
        if not self.catalog or not (self.uncatalogued() - set(tried)):
            return 0
        self.backup()
        catalog = self._catalog()
        for source in catalog.sources():
            if Path(os.path.realpath(source.root)) == self.root:
                return catalog.scan_source(source.id).added
        return 0

    def create_album(self, album: str, value: dict) -> None:
        with _writing(self.database) as connection:
            connection.execute("INSERT INTO albums(id,name,created_at) VALUES(?,?,?)",
                               (album, value["n"], value.get("c") or ""))
        self.albums[album] = dict(value)
        self.album_names[value["n"].casefold()] = album

    def rename_album(self, album: str, name: str) -> None:
        with _writing(self.database) as connection:
            connection.execute("UPDATE albums SET name=? WHERE id=?", (name, album))
        self.album_names.pop(self.albums[album]["n"].casefold(), None)
        self.albums[album]["n"] = name
        self.album_names[name.casefold()] = album

    def delete_album(self, album: str) -> None:
        with _writing(self.database) as connection:
            connection.execute("DELETE FROM album_assets WHERE album_id=?", (album,))
            connection.execute("DELETE FROM albums WHERE id=?", (album,))
        name = self.albums.pop(album, {}).get("n", "")
        self.album_names.pop(name.casefold(), None)
        for view in self.photos.values():
            view["state"].get("al", {}).pop(album, None)

    def merge_album(self, loser: str, winner: str) -> None:
        """Two albums of one name (made on two devices before either synced): one album."""
        with _writing(self.database) as connection:
            connection.execute("INSERT OR IGNORE INTO album_assets(album_id,asset_id,position) "
                               "SELECT ?,asset_id,position FROM album_assets WHERE album_id=?", (winner, loser))
        for view in self.photos.values():
            albums = view["state"].get("al", {})
            if loser in albums:
                albums.setdefault(winner, albums[loser])
        self.delete_album(loser)


@contextmanager
def _writing(database: Path):
    """One transaction on the Photos catalog, as photos_backend opens it."""
    connection = sqlite3.connect(database, timeout=20)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 20000")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def _trash_file(path: Path, environment: dict[str, str] | None) -> None:
    """A library file into the freedesktop Trash (no catalog on this device)."""
    from datetime import datetime
    import uuid
    home = _data_home(environment) / "Trash"
    (home / "files").mkdir(mode=0o700, parents=True, exist_ok=True)
    (home / "info").mkdir(mode=0o700, parents=True, exist_ok=True)
    name = path.name
    while (home / "files" / name).exists() or (home / "info" / f"{name}.trashinfo").exists():
        name = f"{path.stem}-{uuid.uuid4().hex[:8]}{path.suffix}"
    info = home / "info" / f"{name}.trashinfo"
    info.write_text(f"[Trash Info]\nPath={quote(str(path))}\nDeletionDate={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n")
    try:
        shutil.move(path, home / "files" / name)
    except BaseException:
        info.unlink(missing_ok=True)
        raise


# ── The merge ──────────────────────────────────────────────────────────────

def merge_state(local: dict | None, base: dict, remote: dict) -> dict:
    """One photo's agreed state. A side that didn't move from the base takes the other's; else the account's."""
    if local is None:
        return dict(remote)
    merged: dict = {}

    def pick(key):
        lv, bv, rv = local.get(key), base.get(key), remote.get(key)
        return rv if lv == bv or lv == rv else (lv if rv == bv else rv)

    for key in FIELDS:
        value = pick(key)
        if value not in (None, "", {}, 0):
            merged[key] = value
    albums: dict = {}
    la, ba, ra = local.get("al", {}), base.get("al", {}), remote.get("al", {})
    for album in set(la) | set(ba) | set(ra):
        lv, bv, rv = la.get(album), ba.get(album), ra.get(album)
        value = rv if lv == bv or lv == rv else (lv if rv == bv else rv)
        if value is not None:
            albums[album] = value
    if albums:
        merged["al"] = albums
    # Whoever deletes for good wins over any other change. Taken back (base has it, one side hasn't any more): the photo
    # was added or restored again after that.
    lx, bx, rx = local.get("x"), base.get("x"), remote.get("x")
    gone = rx if lx == bx else lx if rx == bx else (lx or rx)
    trashed = pick("t")
    if gone:
        merged["x"] = gone
        trashed = trashed or local.get("t") or remote.get("t") or base.get("t") or gone
    if trashed:
        merged["t"] = trashed
    return merged


def shard(sha: str) -> str:
    return f"p:{sha[:2]}"


def sync_photo_library(*, environment: dict[str, str] | None, state: dict, scope: str, fetch: bool = True,
                       answer: str = "", zone=None, signed_in=None, stored=None, now: int = 0, result: dict | None = None) -> str:
    """One pass: fetch (unless ``fetch`` is False), merge, apply here, send what moved here.

    ``state`` and ``scope`` are of one registration; ``signed_in()`` says whether it still is this device's.
    When Sync's account may have changed, the pass stops and starts over with what is kept for the account
    GetZone names then. ``stored``: the photos whose files the account has (None: not known, or readable ones).
    ``now``: the time in ms, when the Hub's clock agrees. ``answer``: "delete" or "keep", to the question about many;
    ``result`` gets ``trash``: how many it is about.
    """
    from .connect_photos import library_directory
    root = library_directory(environment)
    if not root.is_dir():
        return "photo library: no Pictures library, skipped"
    mine = None
    try:
        if zone is None:
            zone = mine = Zone(environment)
        for _round in range(ACCOUNT_ROUNDS):
            try:
                if not zone.account:
                    zone.open()
                if signed_in is not None and not signed_in():
                    return "photo library: not synced (another sign-in on this device; its own pass follows)"
                return _sync(environment, state, scope, root, zone, fetch, answer, stored, now, {} if result is None else result)
            except AccountChanged:
                fetch = True        # this account's news may never have been asked for
        return "photo library: not synced (the Luma account on this device is changing; next pass)"
    except ZoneUnavailable as error:
        return f"photo library: not synced ({error})"
    finally:
        if mine is not None:
            mine.close()


def _sync(environment, state: dict, scope: str, root: Path, zone, fetch: bool, answer: str, stored, now: int, about: dict) -> str:
    fetched = zone.fetch() if fetch else 0
    totals = {"applied": 0, "sent": 0, "catalogued": 0}
    for _round in range(CONFLICT_ROUNDS):
        # A record another device changed meanwhile came back in the mirror: merge again, no fetch.
        result = _pass(environment, state, scope, root, zone, answer, stored, now, about)
        for key in totals:
            totals[key] += result[key]
        if not result["conflicts"]:
            break
    line = (f"photo library: {result['albums']} albums, {result['stated']} photos with state; fetched {fetched}, "
            f"applied {totals['applied']}, sent {totals['sent']}") + result["note"]
    if totals["catalogued"]:
        line += f", catalogued {totals['catalogued']}"
    if result["conflicts"]:
        line += ", records still moving on another device: next pass"
    if result["failed"]:
        raise PhotoLibrarySyncError(line + "; " + "; ".join(result["failed"][:5]))
    return line


def _album(value) -> dict | None:
    if isinstance(value, dict) and isinstance(value.get("n"), str) and value["n"].strip():
        return {"n": value["n"].strip()[:400], "c": str(value.get("c") or "")}
    return None


def _three_way(local, base, remote):
    if local == base:
        return remote
    if remote == base or remote == local:
        return local
    return remote


def take_back(zone, state: dict, scope: str, shas: set[str]) -> None:
    """The person said "Keep Them" of photos deleted for good, whose files the account still has: nobody deletes them, and
    they come back on every device."""
    dirty: dict[str, dict | None] = {}
    for sha in shas:
        name = shard(sha)
        value = dirty.setdefault(name, {key: st for key, st in (zone.value(name) or {}).items() if isinstance(st, dict)})
        left = {key: part for key, part in value.pop(sha, {}).items() if key not in ("t", "x")}
        if left:
            value[sha] = left
    saved = zone.save_many({name: value or None for name, value in dirty.items()})
    record = state.setdefault(f"{scope}|photos", {})
    kept = {sha for sha in shas if saved[shard(sha)][0]}
    record["emptied"] = {sha: at for sha, at in record.get("emptied", {}).items() if sha not in kept}
    record["skip"] = [sha for sha in record.get("skip", []) if sha not in kept]
    record["downloaded"] = [sha for sha in record.get("downloaded", []) if sha not in kept]


def agreed_times(zone) -> list[list[int]]:
    """When the photos were deleted of which the person said "Delete", on whichever device."""
    value = zone.value(AGREED)
    rows = value.get("r") if isinstance(value, dict) else None
    return [row for row in rows if isinstance(row, list) and len(row) == 3 and all(type(n) is int for n in row)] if isinstance(rows, list) else []


def is_agreed(at, times: list[list[int]]) -> bool:
    return isinstance(at, int) and any(first <= at <= last for first, last, _written in times)


def agree(zone, moments: set[int]) -> None:
    """The person's "Delete" about the photos deleted at ``moments``. Those close together are one stretch."""
    now, new = int(time.time() * 1000), []
    for at in sorted(moments):
        if new and at - new[-1][1] <= AGREED_GAP_MS:
            new[-1][1] = at
        else:
            new.append([at, at, now])
    for _ in range(CONFLICT_ROUNDS):
        rows = [row for row in agreed_times(zone) if now - row[2] < AGREED_DAYS * DAY_MS] + new
        if zone.save(AGREED, {"r": rows[-AGREED_MOST:]})[0]:
            return


def _photos(zone) -> dict[str, dict]:
    """sha -> what the account's records say of it."""
    return {sha: st for name, value in zone.names().items() if name.startswith("p:") and isinstance(value, dict)
            for sha, st in value.items() if isinstance(st, dict) and len(sha) == 64}


def _pass(environment, state: dict, scope: str, root: Path, zone, answer: str, stored, now: int, about: dict) -> dict:
    import uuid
    photos = state.get(f"{scope}|photos", {})
    record = zone.get("library", {})
    tenure = photos.setdefault("tenure", uuid.uuid4().hex)
    if record and record.get("tenure") != tenure:
        # The library was another account's meanwhile: as a new catalog, it agrees nothing.
        record = {**record, "catalog": "another account's", "known": {}, "tried": []}
    kept = json.dumps(record, sort_keys=True)
    catalog_identity = file_identity(catalog_path(environment))
    same_catalog = bool(record.get("catalog")) and same_file(record.get("catalog"), catalog_identity)
    library = Library(environment, root, photos.get("cache", {}), record.get("known", {}), same_catalog, record.get("told", []))
    out = {"applied": 0, "sent": 0, "catalogued": 0, "conflicts": 0, "failed": [], "note": ""}
    base_photos: dict[str, dict] = record.get("photos", {})
    base_albums: dict[str, dict] = record.get("albums", {})
    if record.get("catalog") and not same_file(record.get("catalog"), catalog_identity):
        # A new catalog agrees nothing (its albums and states are not deletions): it takes the account's.
        base_photos = {sha: {key: value for key, value in st.items() if key in ("t", "x")}
                       for sha, st in base_photos.items()}
        base_albums = {}
        out["note"] = ", a new Photos catalog: taking the account's albums and states"
    tried = set(record.get("tried", []))
    if library.uncatalogued() - tried:
        out["catalogued"] = library.index(tried)
        library = Library(environment, root, photos.get("cache", {}), library.known, same_catalog, record.get("told", []))
        record["tried"] = sorted(library.uncatalogued())
    remote_photos = _photos(zone)
    remote_albums = {name[2:]: _album(value) for name, value in zone.names().items() if name.startswith("a:") and _album(value)}
    changed_here = False
    budget = _write_budget(zone)
    spent = 0

    def send(name: str, value) -> bool:
        nonlocal spent
        saved, _now = zone.save(name, value)
        spent += 1
        if saved:
            out["sent"] += 1
        else:
            out["conflicts"] += 1
        return saved

    # Albums first: photos name them.
    if library.catalog:
        gone: set[str] = set()
        for album in sorted(set(library.albums) | set(base_albums) | set(remote_albums)):
            local, base, remote = library.albums.get(album), base_albums.get(album), remote_albums.get(album)
            local = _album(local)
            merged = None if album in gone else _three_way(local, base, remote)
            if merged != local:
                library.backup()
                changed_here = True
                if merged is None:
                    if local is not None:
                        library.delete_album(album)
                else:
                    other = library.album_names.get(merged["n"].casefold())
                    if other is not None and other != album:
                        # One name, two albums (made on two devices before either synced): the
                        # lower id is the album on every device; the other's photos move into it.
                        if other < album:
                            if local is not None:
                                library.merge_album(album, other)
                            gone.add(album)
                            merged = None
                        else:
                            if local is None:
                                library.create_album(album, {"n": f"{merged['n']} ({album[:8]})", "c": merged["c"]})
                            library.merge_album(other, album)
                            library.rename_album(album, merged["n"])
                            gone.add(other)
                    elif local is None:
                        library.create_album(album, merged)
                    elif local["n"] != merged["n"]:
                        library.rename_album(album, merged["n"])
                out["applied"] += 1
            if merged != remote:
                if budget - spent < 1 or not send(f"a:{album}", merged):
                    continue
            if merged is None:
                base_albums.pop(album, None)
            else:
                base_albums[album] = merged
    # Photos. An album this device agreed on before and no longer has was deleted: photos leave it.
    # One it never had is still on its way (its record comes in a later pass): those photos wait.
    albums_here = set(library.albums)
    dead = set(record.get("albums", {})) - albums_here - set(remote_albums)
    plans: dict[str, tuple[dict, dict, dict]] = {}
    waiting: set[str] = set()
    buried = set(record.get("buried", []))
    if library.confirmed:
        about["confirmed"] = library.confirmed
    for sha in set(library.photos) | set(base_photos) | set(remote_photos):
        base, remote = base_photos.get(sha, {}), remote_photos.get(sha, {})
        if remote.get("x") and not base.get("x") and sha in buried:
            base = {**base, "t": remote.get("t") or remote["x"], "x": remote["x"]}      # known here, though nothing of it was here to agree
        local = library.local_state(sha, base, now, sha in buried)
        if local is None:
            if remote.get("x"):
                buried.add(sha)
            elif base.get("x"):         # taken back on another device: its file comes again
                buried.discard(sha)
                base_photos.pop(sha)
            continue   # nothing of it here: the base stays what this device last agreed
        if local.get("x") and not base.get("x") and not remote.get("x"):
            about.setdefault("emptied_here", []).append(sha)
        merged = merge_state(local, base, remote)
        here = library.status(sha)
        if not merged.get("x"):
            buried.discard(sha)
        elif here != "live":
            if here == "trashed" and not base.get("x") and not local.get("x") and stored is not None and sha in stored:
                waiting.add(sha)        # its file is still in the account: whoever deletes it there goes first
            else:
                buried.add(sha)
        if library.catalog and merged.get("al"):
            merged["al"] = {album: at for album, at in merged["al"].items() if album not in dead}
            if not merged["al"]:
                merged.pop("al")
            elif set(merged["al"]) - albums_here and not library.photos[sha].get("files_only"):
                waiting.add(sha)
        if not (local == merged == remote == base):
            plans[sha] = (local, base, merged)
    live = sum(1 for sha in library.photos if library.status(sha) == "live")
    leaving = [sha for sha, (local, _b, merged) in plans.items() if merged.get("t") and not local.get("t")]
    sending = [sha for sha, (local, base, _m) in plans.items() if local.get("t") and not base.get("t")]
    held: set[str] = set()
    times = agreed_times(zone)
    when = lambda sha: plans[sha][2].get("t")  # noqa: E731
    asked = [[sha for sha in some if not is_agreed(when(sha), times)] for some in (leaving, sending)]
    many = mass_drop(live, live - len(asked[0])), mass_drop(live + len(sending), live + len(sending) - len(asked[1]))
    if answer == "delete" and any(many):
        spent += 1
        agree(zone, {when(sha) for some, much in zip(asked, many) if much for sha in some if isinstance(when(sha), int)})
    for some, much in zip(asked, many):
        if not much or answer == "delete":
            continue
        if answer == "keep":            # theirs come back everywhere, this device's come out of the Trash
            for sha in some:
                local, base, merged = plans[sha]
                plans[sha] = (local, base, {key: value for key, value in merged.items() if key not in ("t", "x")})
            continue
        held |= set(some)
        about["trash"] = about.get("trash", 0) + len(some)
        out["note"] += f", {len(some)} of {live + len(sending)} photos deleted at once: held until you say so"
    agreed: set[str] = set()
    for sha, (local, base, merged) in plans.items():
        if sha in held or sha in waiting:
            continue
        if merged != local:
            library.backup()
            changed_here = True
            failed = library.apply(sha, local, merged)
            if failed:
                out["failed"].append(f"{sha[:12]}: {', '.join(failed)}")
                continue
            out["applied"] += 1
        agreed.add(sha)
    # Send what the account doesn't have yet, a shard at a time, over the version this device last saw.
    dirty: dict[str, set[str]] = {}
    for sha in agreed:
        if plans[sha][2] != remote_photos.get(sha, {}):
            dirty.setdefault(shard(sha), set()).add(sha)
    batch: dict[str, dict | None] = {}
    for name in sorted(dirty):
        if budget - spent - len(batch) < 1:
            out["note"] += ", more to send next pass"
            agreed -= dirty[name]
            continue
        value = {sha: st for sha, st in (zone.value(name) or {}).items() if isinstance(st, dict)}
        for sha in dirty[name]:
            if plans[sha][2]:
                value[sha] = plans[sha][2]
            else:
                value.pop(sha, None)
        batch[name] = value or None
    if batch:
        # 200 records to a call (Zone.save_many); each is still written over the version last seen.
        results = zone.save_many(batch)
        spent += len(batch)
        for name in batch:
            if results.get(name, (False, None))[0]:
                out["sent"] += 1
            else:
                out["conflicts"] += 1
                agreed -= dirty[name]
    _spend(zone, spent)
    for sha in agreed:
        merged = plans[sha][2]
        if library.photos.get(sha, {}).get("files_only"):
            # Not in the catalog yet: only the Trash was applied; the rest waits for its row.
            base = plans[sha][1]
            merged = {**{k: v for k, v in base.items() if k not in ("t", "x")},
                      **{k: merged[k] for k in ("t", "x") if k in merged}}
        if merged:
            base_photos[sha] = merged
        else:
            base_photos.pop(sha, None)
    record["buried"] = sorted(buried)
    record["told"] = sorted(library.told | {copy for copy, sha in library.emptied.items()
                                            if base_photos.get(sha, {}).get("x") or library.status(sha) != "emptied"})[-20_000:]
    record.update({"photos": base_photos, "albums": base_albums, "catalog": catalog_identity, "tenure": tenure,
                   "known": {copy: sha for copy, sha in library.known.items() if sha in library.photos
                             and not (copy in library.gone and base_photos.get(sha, {}).get("x"))}})
    # Emptied (here or elsewhere) and agreed: the catalog forgets the copies whose files are gone.
    for sha in list(library.photos):
        agreed_on = base_photos.get(sha, {})
        if agreed_on.get("x") and library.status(sha) == "trashed" and library.due(sha, agreed_on, now):
            library.backup()            # its time is over
            if not library._empty(sha, library._catalog() if library.catalog else None):
                changed_here = True
        elif library.status(sha) in ("emptied", "unknown") and agreed_on.get("x") and library.catalog:
            library.backup()
            if not library._empty(sha, library._catalog()):
                changed_here = True
    if json.dumps(record, sort_keys=True) != kept:
        zone.put("library", record)
    # What must not be downloaded, and what may be again after a restore: by the account's records as they are now.
    remote_photos = _photos(zone)
    skip = sorted(sha for sha, value in remote_photos.items() if value.get("t"))
    photos_record = state.setdefault(f"{scope}|photos", photos)
    restored = set(photos_record.get("skip", [])) - set(skip)
    if restored:
        photos_record["downloaded"] = sorted(set(photos_record.get("downloaded", [])) - restored)
    photos_record["skip"] = skip
    # Deleted for good, and since when: what connect_photo_files.py deletes in the account.
    photos_record["emptied"] = {sha: value["x"] for sha in skip if (value := remote_photos[sha]).get("x")}
    if changed_here:
        photos_record["manifest"] = ""   # files may have moved: the next photos round resends the library
    out["albums"] = len(base_albums)
    out["stated"] = len(base_photos)
    return out


def _write_budget(zone) -> float:
    tokens, at = zone.get("write_budget", [WRITE_BURST, time.time()])
    return min(float(WRITE_BURST), float(tokens) + max(0.0, time.time() - float(at)) * WRITES_PER_HOUR / 3600)


def _spend(zone, count: float) -> None:
    zone.put("write_budget", [max(0.0, _write_budget(zone) - count), time.time()])
