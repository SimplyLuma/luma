# SPDX-License-Identifier: Apache-2.0

"""Whether nothing of a service is on this device, for certain: then its library is the signed-in account's, as a
first sync, though nobody can say whose it was (connect_library.py).

- The app's store is there, can be read, and holds no item, nothing deleted and nothing waiting to be sent; or
- it was never made: no file of that name for any install of the app, no journal, backup or link either, and the
  folder it would be in is this home's own and can be read; or
- no photo is in the photo library, its folder is this home's own, and no sync state knows of one.

A folder is the home's own when it is on the same filesystem and nothing is ever mounted at, over or inside it: an
empty folder would otherwise look the same as one whose drive isn't there. Anything else, and any error, is not empty.
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3

MOUNTS = ("/etc/fstab", "/proc/self/mountinfo", "/etc/auto.*", "/etc/auto.master.d/*",
          *(f"{root}/{unit}" for root in ("/etc/systemd/system", "/run/systemd/system", "/run/systemd/generator", "/usr/lib/systemd/system",
                                          "/usr/local/lib/systemd/system")
            for unit in ("*.mount", "*.automount")))
USER_MOUNTS = ("systemd/user/*.mount", "systemd/user/*.automount")
# In a record of the sync state: what says nothing about items.
_ABOUT = frozenset({"path", "store", "file", "library", "fingerprint", "revision", "pulled_revision", "bootstrapped", "source_uid", "url",
                    "username", "migrated", "sorted", "removed"})


def empty(service: str, libraries) -> bool:
    environment = libraries.environment
    try:
        if service == "photos":
            return not _known(service, libraries) and _no_photos(environment)
        if service == "calendar":
            from .calendar_backend import export_ics, list_sources, task_lists
            from .connect_calendar import LOCAL_CALENDAR
            from .connect_tasks import LOCAL_TASK_LIST
            uids = {*(source.uid for source in list_sources()), *task_lists()[0]}
            return ({LOCAL_CALENDAR, LOCAL_TASK_LIST} <= uids and not any(uid.startswith("luma-connect-") for uid in uids)
                    and "BEGIN:VEVENT" not in export_ics(LOCAL_CALENDAR)
                    and "BEGIN:VTODO" not in export_ics(LOCAL_TASK_LIST, tasks=True))
        if service == "contacts":
            from .connect_contacts import LOCAL_BOOK, _all_cards, _client, _modules
            data_server, book, _contacts, _glib = _modules()
            registry = data_server.SourceRegistry.new_sync(None)
            uids = {source.get_uid() for source in registry.list_sources(data_server.SOURCE_EXTENSION_ADDRESS_BOOK)}
            return (LOCAL_BOOK in uids and all(own_copy(libraries, uid) for uid in uids if uid.startswith("luma-connect-"))
                    and not _all_cards(_client(registry, LOCAL_BOOK, book)))
        path, app = _store(service, environment)
        paths = _installs(path, app, environment)
        if not any(os.path.lexists(entry) for entry in paths):
            return not _known(service, libraries) and all(_never_made(entry, environment) for entry in paths)
        if service == "notes":
            return not _tables(path, but=("metadata", "kept_versions", "note_crdt"))
        if service in ("messages", "calls"):
            return not _tables(path, but=("meta", "metadata"))
        if service == "tide-sources":
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as database:
                return not any(database.execute(f"SELECT 1 FROM {rows} LIMIT 1").fetchone() for rows in (
                    "sources WHERE local=0", "tracks WHERE favorite=1", "playlists"))
        if service == "leaf-books":
            from .connect_leaf import read
            found = read(path)
            return path.is_file() and found is not None and not found[0]
        value = json.loads(path.read_text(encoding="utf-8"))
        # As the file has it, also what connect_collections wouldn't send.
        return not value if isinstance(value, list) else not any(
            value[name] for name in (("places",) if service == "weather-places" else ("world", "alarms")))
    except Exception:  # noqa: BLE001 - not readable, or not known
        return False


def _tables(path: Path, *, but=()) -> bool:
    """Whether a database has a row in any table, those named in ``but`` left out."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as database:
        names = [row[0] for row in database.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        if not names:
            raise ValueError("not set up yet")
        return any(database.execute(f'SELECT 1 FROM "{name}" LIMIT 1').fetchone() for name in names
                   if name not in but and not name.startswith("sqlite_"))


# ------------------------------------------------------------ a store that isn't there

def _store(service: str, environment) -> tuple[Path, str]:
    """(the store, its app where that can also be a Flatpak)"""
    from . import app_installs as apps
    if service == "notes":
        from .connect_sync import notes_store_path
        return notes_store_path(environment), apps.NOTES
    if service in ("messages", "calls"):
        from .connect_messages import _store as log
        return log(service, environment)[0], ""
    if service == "tide-sources":
        from .connect_tide import library
        found = library(environment)        # None: no library that can hold a music server
        return found[0] if found else apps.native_data_home(environment) / "luma-tide" / "library.db", apps.TIDE
    from .connect_collections import COLLECTIONS
    return (next(entry for entry in COLLECTIONS if entry.name == service).path(environment),
            {"weather-places": apps.WEATHER, "world-clocks": apps.CLOCK, "leaf-books": apps.LEAF}[service])


def _installs(path: Path, app: str, environment) -> list[Path]:
    """The same store for every install of the app: what another one holds may be the person's library."""
    from .app_installs import flatpak_data_home, native_data_home
    if not app:
        return [path]
    homes = [native_data_home(environment), flatpak_data_home(app, environment)]
    inside = next((path.relative_to(home) for home in reversed(homes) if path.is_relative_to(home)), None)
    return [path] if inside is None else [home / inside for home in homes]


def _known(service: str, libraries) -> bool:
    """Whether any sign-in's sync state, or what was noted as an account signed in, says that the library had something in it."""
    from .connect_library import TRACES
    def items(value) -> bool:
        if isinstance(value, dict):
            return any(items(entry) for name, entry in value.items() if name not in _ABOUT)
        return bool(value)
    suffixes = {*(suffix for suffix in TRACES[service] if not suffix.endswith("|store")),
                *{"tide-sources": ("tide-secrets",), "photos": ("photo-hashes",)}.get(service, ())}
    return any(items(record) for key, record in libraries.state.items()
               if key.count("|") >= 2 and key.split("|", 2)[2] in suffixes) or service in ("notes", "photos") and any(
        libraries._marks(name, service) for name in (libraries.data["signed_in"].get("before"), (libraries.away(service) or {}).get("before")) if name)


def _never_made(path: Path, environment) -> bool:
    folder = path.parent
    if os.path.lexists(folder):
        if any(name.startswith((path.name, f".{path.name}")) for name in os.listdir(folder)):
            return False
    while not os.path.lexists(folder):
        folder = folder.parent
    os.listdir(folder)
    return own_folder(path.parent, environment)


def own_folder(folder: Path, environment) -> bool:
    """``folder``, there or not yet, is in this home, on its filesystem, and no drive ever is."""
    env = os.environ if environment is None else environment
    home = Path(os.path.realpath(env.get("HOME") or Path.home()))
    real = Path(os.path.realpath(folder))
    if home not in real.parents:
        return False
    there = real
    while not os.path.lexists(there):
        there = there.parent
    if not there.is_dir() or not os.access(there, os.R_OK | os.X_OK) or os.stat(there).st_dev != os.stat(home).st_dev:
        return False
    mounts = {Path(os.path.realpath(entry)) for entry in _mount_points(env, home)}
    return not any(point == real or real in point.parents or (point in real.parents and home in point.parents) for point in mounts)


def _mount_points(env, home: Path) -> set[str]:
    """Every absolute path that the system's or the person's list of mounts names."""
    config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
    files = [found for pattern in MOUNTS for found in Path("/").glob(pattern.lstrip("/"))] + [
        found for pattern in USER_MOUNTS for found in config.glob(pattern)]
    points = set()
    for path in files:
        if path.is_dir():
            continue
        text = path.read_text(encoding="utf-8", errors="surrogateescape").replace("%h", str(home))
        for word in re.findall(r"(?:^|[\s=])(/[^\s]*)", text):
            points.add(re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), word))
        points.update(line.partition("=")[2].strip() for line in text.splitlines() if line.startswith("Where=/"))
    return points


def _no_photos(environment) -> bool:
    from .connect_photos import MEDIA_SUFFIXES, library_directory
    env = os.environ if environment is None else environment
    home = Path(env.get("HOME") or Path.home())
    def stop(error):
        raise error
    # Without a configured folder it is whichever of these two is there (user_directories.py).
    for root in {library_directory(environment), home / "Pictures", home / "Photos"}:
        if not own_folder(root, environment):
            return False
        if os.path.lexists(root) and any(Path(name).suffix.casefold() in MEDIA_SUFFIXES
                                         for _folder, _folders, files in os.walk(root, onerror=stop) for name in files):
            return False
    return True


def photo_folder(environment) -> int:
    """The empty photo folder, made if need be: what is kept of it."""
    from .connect_photos import library_directory
    root = library_directory(environment)
    root.mkdir(exist_ok=True)
    return os.stat(root).st_ino


def same_folder(number: int, environment) -> bool:
    """Whether the photo folder is still the one that was empty, not a drive mounted there since in a way no list names."""
    from .connect_photos import library_directory
    root = library_directory(environment)
    try:
        return own_folder(root, environment) and os.stat(root).st_ino == number
    except OSError:
        return False


# --------------------------------------------------- the address book of an earlier sign-in

def own_copy(libraries, uid: str) -> bool:
    """Whether a Luma address book that an older version left here at a sign-out is only a copy of what this account
    had then: one of the account's own registrations made it, and Evolution has no change in it that never went out.
    Nothing in such a book is ever sent."""
    from .connect_contacts import source_uid
    if uid not in {source_uid(device) for device in libraries._own_devices()}:
        return False
    return not unsent(uid, libraries.environment)


def unsent(uid: str, environment) -> bool:
    """From Evolution's cache of an address book; what can't be read counts as a change."""
    env = os.environ if environment is None else environment
    cache = Path(env.get("XDG_CACHE_HOME") or Path(env.get("HOME") or Path.home()) / ".cache")
    path = cache / "evolution" / "addressbook" / uid / "cache.db"
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as database:
            return database.execute("SELECT 1 FROM ECacheObjects WHERE ECacheState IS NOT 0 LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return True
