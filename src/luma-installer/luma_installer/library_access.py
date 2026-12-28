# SPDX-License-Identifier: Apache-2.0
"""The folders a person's books and music lie in, for the Luma apps that keep a library of files.

Leaf, Tide and Photos record where a file is and open it from there. As
Flatpaks they see no folder their package does not name, so a library that
came from the copy Luma used to ship in the system (``app_data_migration``)
listed files the app could not open, and ~/Books and the Music folder stayed
empty for everyone.

``wanted``: exactly the folders the library names, read-only, plus ~/Books for
Leaf and the Music folder for Tide. The guard (``flatpak_guard._give``) writes
them into the app's override and records them; Settings shows them, and one the
person takes away stays away (``take``). Never the home folder: a file that lies
directly in it, or in a hidden folder, is given as that one file. A library on
a removable drive gets /run/media/NAME, not the drive's own folder: a sandbox
that holds a mounted drive itself keeps it busy after "Eject" and doesn't see
it when it is plugged in again.

``repair``: what an imported library says about its files and is wrong inside
the sandbox: covers and downloads in the old copy's folders, books marked as
gone although they are there. Files opened from Filer arrive as documents that
end with the session; they are kept (``_documents``), for that app and that
file alone. The person's files are only ever read.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from . import flatpak_places
from .permission_views import PROTECTED

LEAF, TIDE, PHOTOS = "org.projectluma.Leaf", "org.projectluma.Tide", "org.projectluma.Photos"
DARKROOM = "org.projectluma.Darkroom"
#: application -> (the library in its own profile, the old copy's, both below the home folder)
LIBRARIES = {
    LEAF: (f".var/app/{LEAF}/data/leaf/library.sqlite3", ".local/share/leaf/library.sqlite3"),
    TIDE: (f".var/app/{TIDE}/data/luma-tide/library.db", ".local/share/luma-tide/library.db"),
    PHOTOS: (".local/share/luma-photos/library.sqlite3", None),
    # Lists the Pictures folder; its own data only says what was done to a picture.
    DARKROOM: (f".var/app/{DARKROOM}/data/luma-photos/library.sqlite3", None),
}
#: What an application reads before anything is in its library.
ALWAYS = {LEAF: ("~/Books:ro",), TIDE: ("xdg-music:ro",), PHOTOS: (), DARKROOM: ("xdg-pictures:ro",)}
FOLDERS = 24   # more than this and neighbours are given as the folder they share
FILES = 64
REUSE, PERSISTENT, DIRECTORY = 1, 2, 8  # org.freedesktop.portal.Documents.AddFull


def _receipts() -> Path:
    return Path.home() / ".local/state/luma/app-migration"


def _open(path: Path, *, write: bool = False) -> sqlite3.Connection:
    database = sqlite3.connect(f"{path.as_uri()}?mode={'rw' if write else 'ro'}", uri=True, timeout=5)
    database.row_factory = sqlite3.Row
    return database


def _library(app: str) -> Path | None:
    """The library the application reads: its own, or the old copy's while that is still to come."""
    own, old = LIBRARIES[app]
    if (Path.home() / own).is_file():
        return Path.home() / own
    if old and (Path.home() / old).is_file() and not (_receipts() / f"{app}.json").exists():
        return Path.home() / old
    return None


def _local(uri: str) -> str:
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        return unquote(parsed.path)
    return uri if uri.startswith("/") else ""


def _named(app: str) -> tuple[set[str], set[str]]:
    """What the library names: (folders it watches, single files)."""
    path = _library(app)
    if path is None:
        return set(), set()
    folders: set[str] = set()
    files: set[str] = set()
    database = _open(path)
    try:
        if app == LEAF:
            files = {row[0] for row in database.execute(
                "SELECT path FROM books WHERE source='device' AND path IS NOT NULL")}
        elif app == TIDE:
            for identifier, uri in database.execute("SELECT id, uri FROM sources WHERE local=1").fetchall():
                root = _local(uri)
                if root and os.path.realpath(root) == flatpak_places.home():
                    # A song opened from the home folder: its songs, not everything in it.
                    files |= {_local(row[0]) for row in database.execute(
                        "SELECT uri FROM copies WHERE source_id=?", (identifier,))}
                elif root:
                    folders.add(root)
        else:
            folders = {_local(row[0]) for row in database.execute("SELECT root_uri FROM sources")}
    finally:
        database.close()
    return {item for item in folders if item.startswith("/")}, {item for item in files if item.startswith("/")}


def _below(*places: str) -> tuple[str, ...]:
    """For (path + "/").startswith: whether it is one of these places or in one. 5,000 books ask often."""
    return tuple(place.rstrip("/") + "/" for place in places)


class _Judge:
    """What may be given of the places one library names; everything it compares with is read once."""

    def __init__(self, app: str, declared: list[str], others: list[str], refused: list[str]) -> None:
        import pwd
        from .flatpak_permissions import _real, _standing
        self.app, self.home = app, flatpak_places.home()
        self.protected = [os.path.realpath(os.path.join(self.home, name)) for name in PROTECTED]
        self.around = {str(parent) for place in self.protected for parent in (Path(place), *Path(place).parents)}
        self.shut = _below(*self.protected, f"{self.home}/.var")
        self.ours = _below(self.home, *_homes())
        self.system = _below(*flatpak_places._SYSTEM_FOLDERS, "/home", "/var/home")
        self.roots = [os.path.realpath(root) for root in flatpak_places.REMOVABLE]
        self.media = f"/run/media/{pwd.getpwuid(os.getuid()).pw_name}"
        self.away = [place for place in map(_real, refused) if place]
        self.have = [place for place in map(_real, _standing(others, declared)) if place]
        self.kept_out = [place for place in (_real(item[1:]) for item in others if item.startswith("!")) if place]
        self.again = flatpak_places.home_again()

    def inside(self, real: str) -> bool:
        return flatpak_places.within(real, self.home)

    def outside(self, real: str) -> bool:
        """Not a place a person keeps files in: the system, another person's folder, a document."""
        real += "/"
        return real.startswith(self.system) and not real.startswith(self.ours) \
            and not real.startswith(_below(*self.roots))

    def closed(self, real: str) -> bool:
        return f"{real}/".startswith(self.shut) or \
            any(flatpak_places.within(real, point) and flatpak_places.within(real, place) for point, place in self.again)

    def folder(self, folder: str) -> bool:
        """Whether a whole folder may be given: not the home folder or one above it, nothing hidden
        or closed, not the parent of every drive, and nothing the person took away in or around it."""
        real = os.path.realpath(folder)
        if flatpak_places.within(self.home, real) or self.outside(real) or self.outside(os.path.normpath(folder)) \
                or self.closed(real) or real in self.roots:
            return False
        if self.inside(real) and ("/." in real[len(self.home):] or real in self.around):
            return False
        return not any(flatpak_places.within(place, real) or flatpak_places.within(real, place) for place in self.away)

    def file(self, path: str) -> bool:
        real = os.path.realpath(path)
        return not (self.outside(real) or self.outside(os.path.normpath(path)) or self.closed(real)
                    or any(flatpak_places.within(real, place) for place in self.away))

    def reads(self, path: str) -> bool:
        """What its package and the person give already (``flatpak_permissions._reads``)."""
        real = os.path.realpath(path)
        def nearest(places) -> int:
            return max((len(place) for place in places if flatpak_places.within(real, place)), default=0)
        given = nearest(self.have)
        return given > 0 and given >= nearest(self.kept_out)

    def drive(self, path: str) -> str:
        """The folder the session mounts this person's drives in, for a path on one of them."""
        return self.media if flatpak_places.within(path, self.media) and path != self.media else path


def _outermost(folders: set[str]) -> set[str]:
    found: list[str] = []
    for folder in sorted(folders):
        if not found or not flatpak_places.within(folder, found[-1]):
            found.append(folder)
    return set(found)


def _merged(judge: _Judge, folders: set[str]) -> set[str]:
    """At most ``FOLDERS`` of them where that is possible: the deepest go into their parents first."""
    folders = _outermost(folders)
    while len(folders) > FOLDERS:
        parents = {folder: os.path.dirname(folder) for folder in folders}
        good = {parent for parent in set(parents.values()) if judge.folder(parent)}
        movable = [folder for folder in folders if parents[folder] in good]
        if not movable:
            break
        depth = max(folder.count("/") for folder in movable)
        folders = _outermost({parents[folder] if parents[folder] in good and folder.count("/") == depth else folder
                              for folder in folders})
    return folders


def _entry(path: str) -> str:
    """As it stands in an override: "~/" in the home folder, otherwise as the library spells it
    (Flatpak makes the links on the way there too)."""
    from .flatpak_permissions import written
    for home in _homes():
        if path.startswith(home + "/"):
            path = "~" + path[len(home):]
            break
    return written(path) + ":ro"


def wanted(app: str, declared: list[str] | None = None) -> list[str] | None:
    """The filesystems entries this application needs for its library, with the ones the person took
    away (they stay recorded as that). None: it could not be read just now; what it has stays."""
    from .flatpak_permissions import _items, _override_path, _read, _real, deployed_filesystems
    if app not in LIBRARIES:
        return []
    try:
        folders, files = _named(app)
    except (OSError, sqlite3.Error) as error:
        print(f"luma-library-access: {app}: {error}", file=sys.stderr)
        return None
    refused, given = _lines(app, "declined"), set(_lines(app, "given"))
    others = [item for item in _items(_read(_override_path(app)), "filesystems") if item not in given]
    judge = _Judge(app, (deployed_filesystems(app) or []) if declared is None else list(declared), others, refused)
    # (a Music folder that is set to the home folder itself is none: Flatpak leaves it out too)
    always = [item for item in ALWAYS[app] if not flatpak_places.within(judge.home, _real(item) or "/")]
    judge.have += map(_real, always)
    watched = {judge.drive(os.path.normpath(path)) for path in folders}
    parents = {path: judge.drive(os.path.dirname(os.path.normpath(path))) for path in files}
    good = {folder for folder in {*watched, *parents.values()} if judge.folder(folder)}
    single = sorted(path for path, folder in parents.items() if folder not in good and judge.file(path)
                    and not judge.reads(path))
    whole = _merged(judge, {folder for folder in good if not judge.reads(folder)})
    return list(dict.fromkeys([*always, *map(_entry, sorted(whole)), *map(_entry, single[:FILES]), *refused]))


# -- what Settings shows and takes away -------------------------------------------------

def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def _name(item: str) -> str:
    """An entry as Settings names a folder: by its name in the home folder, else by its path."""
    from .flatpak_permissions import _real
    path = _real(item)
    mine = flatpak_places.home()
    return os.path.relpath(path, mine) if path and flatpak_places.within(path, mine) else path


def _lines(app: str, key: str) -> list[str]:
    from .flatpak_guard import _read_added
    if app not in LIBRARIES:
        return []
    return [item for item in _read_added(_data_home(), app)[key] if item.endswith(":ro")]


def folders(app: str) -> list[str]:
    """What Luma gave the application for its library and it still has, by the names Settings uses."""
    from .flatpak_permissions import _items, _override_path, _read
    given = _lines(app, "given")
    if not given:
        return []
    present = _items(_read(_override_path(app)), "filesystems")
    return list(dict.fromkeys(name for name in (_name(item) for item in given if item in present) if name))


def choose(app: str, folder: str, allowed: bool) -> bool:
    """Settings' switch for one of these folders. False: it is not one of them."""
    from .flatpak_guard import _read_added, _write_added
    from .flatpak_permissions import _items, _override_path, _read, _replace, _with
    here, there = ("declined", "given") if allowed else ("given", "declined")
    items = [item for item in _lines(app, here) if _name(item) == folder
             or allowed and _name(item).startswith("/run/media/") and flatpak_places.within(folder, _name(item))]
    if not items:
        return False
    override = _override_path(app)
    for _attempt in range(5):
        text = _read(override)
        kept = [item for item in _items(text, "filesystems") if item not in items]
        if _replace(override, text, _with(text, [*kept, *items] if allowed else kept)):
            break
    else:
        raise ValueError(f"The access of {app} is being changed. Try again.")
    added = _read_added(_data_home(), app)
    for item in items:
        added[here].pop(item, None)
        added[there][item] = True
    _write_added(_data_home(), app, added)
    return True


def close(app: str) -> None:
    """Settings' "File picker only": each of these folders is taken away."""
    for folder in folders(app):
        choose(app, folder, False)


# -- what the library says about its files ----------------------------------------------

def running(app: str) -> bool:
    """Whether an instance of the application is open (Flatpak's own records)."""
    root = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / ".flatpak"
    for info in root.glob("*/info"):
        try:
            if f"\nname={app}\n" in info.read_text(encoding="utf-8") and \
                    Path("/proc", (info.parent / "pid").read_text().strip()).is_dir():
                return True
        except OSError:
            continue
    return False


def _homes() -> list[str]:
    """The home folder as libraries spell it: /home is a link here."""
    mine = [str(Path.home()), flatpak_places.home()]
    for home in list(mine):
        if home.startswith("/var/home/"):
            mine.append(home[4:])
    return list(dict.fromkeys(mine))


def _moved(app: str) -> list[tuple[str, str]]:
    """(old folder, the application's own) for what its profile keeps beside the library."""
    profile = f"{Path.home()}/.var/app/{app}"
    pairs = {LEAF: ((".cache/leaf/", "cache/leaf/"), (".local/share/leaf/", "data/leaf/")),
             TIDE: ((".cache/luma-tide/", "cache/luma-tide/"), (".local/share/luma-tide/", "data/luma-tide/"))}
    return [(f"{home}/{old}", f"{profile}/{new}") for home in _homes() for old, new in pairs.get(app, ())]


def _renamed(database: sqlite3.Connection, table: str, column: str, old: str, new: str) -> None:
    for before, after in ((old, new), ("file://" + quote(old), "file://" + quote(new))):
        database.execute(f"UPDATE {table} SET {column}=? || substr({column}, ?) WHERE substr({column}, 1, ?)=?",
                         (after, len(before) + 1, len(before), before))


def _repair_leaf(database: sqlite3.Connection, reads) -> None:
    for old, new in _moved(LEAF):
        if "/.cache/" not in old:
            continue
        for identifier, cover in database.execute(
                "SELECT id, cover FROM books WHERE substr(cover, 1, ?)=?", (len(old), old)).fetchall():
            target = new + cover[len(old):]
            if ".." in cover or not _copied(cover, target):
                continue
            database.execute("UPDATE books SET cover=? WHERE id=?", (target, identifier))
        # Read from a server and kept in the old copy's cache: fetched again when it is opened.
        database.execute("UPDATE books SET path=NULL, missing=0 WHERE source<>'device' AND remote_url IS NOT NULL "
                         "AND substr(path, 1, ?)=?", (len(old), old))
    gone = database.execute("SELECT id, path FROM books WHERE missing=1 AND source='device' AND path IS NOT NULL").fetchall()
    database.executemany("UPDATE books SET missing=0 WHERE id=?",
                         [(book,) for book, place in gone if os.access(place, os.R_OK) and reads(place)])


def _copied(source: str, target: str) -> bool:
    if os.path.isfile(target):
        return True
    try:
        os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
        shutil.copyfile(source, target + ".part", follow_symlinks=False)
        os.replace(target + ".part", target)
    except OSError:
        return False
    return True


def _repair_tide(database: sqlite3.Connection, reads) -> None:
    for old, new in _moved(TIDE):
        _renamed(database, "copies", "artwork_uri", old, new)
        _renamed(database, "offline_items", "path", old, new)
    # What it could not see is offline until it was read again, and a song that was in the queue at
    # the start stays silent as long as the window is open.
    def here(query: str) -> list[tuple[str]]:
        return [(row,) for row, uri in database.execute(query).fetchall()
                if os.access(_local(uri) or "/nowhere", os.R_OK) and reads(_local(uri))]
    database.executemany("UPDATE sources SET state='online' WHERE id=?", here(
        "SELECT id, uri FROM sources WHERE local=1 AND state='offline'"))
    database.executemany("UPDATE copies SET availability='available' WHERE id=?", here(
        "SELECT copies.id, copies.uri FROM copies JOIN sources ON sources.id=source_id "
        "WHERE local=1 AND availability='unavailable'"))


def _state_path(app: str) -> Path:
    return _data_home() / "luma/installer/library-access" / f"{app}.json"


def _state(app: str) -> dict:
    try:
        value = json.loads(_state_path(app).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _imports(app: str) -> list[int]:
    """Changes with every import from the old copy."""
    found = []
    for name in (f"{app}.json", f"{app}.old-copy-known.json"):
        try:
            found.append((_receipts() / name).stat().st_mtime_ns)
        except OSError:
            found.append(0)
    return found


def repair(app: str, *, starting: bool = False) -> bool:
    """Put right what the application's own library says about its files. ``starting``: its start
    waits for this. Books are marked as here again only when no window that can't see them is open."""
    from .flatpak_permissions import _items, _override_path, _read, deployed_filesystems
    path = Path.home() / LIBRARIES[app][0]
    state, imports = _state(app), _imports(app)
    if app in (PHOTOS, DARKROOM) or not path.is_file() or path.is_symlink():
        return False
    first = state.get("imports") != imports
    if app == TIDE and not first or app == LEAF and not starting and running(app):
        return False
    judge = _Judge(app, deployed_filesystems(app) or [], _items(_read(_override_path(app)), "filesystems"), [])
    database = _open(path, write=True)
    try:
        with database:
            (_repair_leaf if app == LEAF else _repair_tide)(database, judge.reads)
        changed = database.total_changes > 0
    finally:
        database.close()
    if first:
        _remember(app, {**state, "imports": imports})
    return changed


def _remember(app: str, state: dict) -> None:
    path = _state_path(app)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_suffix(".writing")
    temporary.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


# -- files that came as documents --------------------------------------------------------

class Portal:
    """org.freedesktop.portal.Documents, asked from outside every sandbox."""
    NAME, PATH = "org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents"

    def __init__(self) -> None:
        from gi.repository import Gio
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.root = os.fsdecode(bytes(self._call("GetMountPoint", None)[0]).rstrip(b"\0"))

    def _call(self, method, arguments, descriptors=None):
        from gi.repository import Gio
        result = self.bus.call_with_unix_fd_list_sync(self.NAME, self.PATH, self.NAME, method, arguments, None,
                                                      Gio.DBusCallFlags.NONE, 20000, descriptors, None)
        return result[0].unpack()

    def host(self, identifier: str) -> str:
        """Where a document's file is, "" when there is no such document (any more)."""
        from gi.repository import GLib
        try:
            path = self._call("Info", GLib.Variant("(s)", (identifier,)))[0]
        except GLib.Error:
            return ""
        return os.fsdecode(bytes(path).rstrip(b"\0"))

    def keep(self, path: str, app: str) -> str:
        """The file as a document of this application that stays; its ID."""
        from gi.repository import Gio, GLib
        descriptor = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            files = Gio.UnixFDList.new()
            index = files.append(descriptor)
        finally:
            os.close(descriptor)
        flags = REUSE | PERSISTENT | (DIRECTORY if os.path.isdir(path) else 0)
        return self._call("AddFull", GLib.Variant("(ahusas)", ([index], flags, app, ["read"])), files)[0][0]


def _documents(app: str, portal=Portal) -> bool:
    """Every document the library names stays readable for this application after the session, and
    finds its file again when the document broke (a drive's number changed, the file was replaced)."""
    path = Path.home() / LIBRARIES[app][0]
    if app not in (LEAF, TIDE) or not path.is_file():
        return False
    query = "SELECT path FROM books WHERE path IS NOT NULL" if app == LEAF else "SELECT uri FROM sources WHERE local=1"
    database = _open(path)
    try:
        named = [name for name in (_local(row[0]) for row in database.execute(query)) if "/doc/" in name]
    finally:
        database.close()
    if not named:
        return False
    portal = portal()
    root = portal.root.rstrip("/") + "/"
    state = _state(app)
    known = {key: value for key, value in (state.get("documents") or {}).items() if isinstance(value, str)}
    kept: dict[str, str] = {}
    changes: list[tuple[str, str]] = []
    for name in named:
        match = re.fullmatch(re.escape(root) + r"([A-Za-z0-9_-]+)(/.*)?", name)
        if match is None or match[1] in kept:
            continue
        identifier = match[1]
        host = portal.host(identifier) or known.get(identifier, "")
        if not host:
            continue
        kept[identifier] = host
        if identifier in known and os.path.exists(f"{root}{identifier}/{os.path.basename(host)}"):
            continue
        if not os.path.exists(host):
            continue
        new = portal.keep(host, app)
        if new != identifier:
            kept[new] = kept.pop(identifier)
            changes.append((root + identifier, root + new))
    if changes:
        database = _open(path, write=True)
        try:
            with database:
                for old, new in changes:
                    if app == LEAF:
                        _renamed(database, "books", "path", old + "/", new + "/")
                        continue
                    database.execute("UPDATE sources SET uri=? WHERE uri=?", ("file://" + quote(new), "file://" + quote(old)))
                    for table, column in (("sources", "uri"), ("copies", "uri")):
                        _renamed(database, table, column, old + "/", new + "/")
        finally:
            database.close()
    if kept != known:
        _remember(app, {**state, "documents": kept})
    return bool(changes)


# -- when ----------------------------------------------------------------------------------

def _tried(app: str, what, *arguments, **options) -> bool:
    """A library that can't be put right just now never keeps an application from starting."""
    try:
        return bool(what(app, *arguments, **options))
    except Exception as error:  # noqa: BLE001 - said, and tried again by the guard
        print(f"luma-library-access: {app}: {error}", file=sys.stderr)
        return False


def prepared(app: str) -> None:
    """The application's start waits: only what its library needs before it is opened."""
    if app in LIBRARIES:
        _tried(app, repair, starting=True)


def look_again(app: str, runner=subprocess.run) -> None:
    """A moment after its start: what it was opened with is in the library now."""
    if app not in LIBRARIES:
        return
    _tried(app, _documents)
    if not set(wanted(app) or ()) <= {*_lines(app, "given"), *_lines(app, "declined")}:
        try:
            runner(["systemctl", "--user", "--no-block", "start", "luma-flatpak-guard.service"], capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"luma-library-access: {app}: {error}", file=sys.stderr)


def refresh(app: str) -> None:
    """The guard's run, after it gave the folders."""
    _tried(app, _documents)
    _tried(app, repair)
