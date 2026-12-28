# SPDX-License-Identifier: Apache-2.0

"""Whose library is it: the one check every Luma Connect service passes before it syncs.

What an app keeps on this device (notes, contacts, calendar, photos, cities, books, music servers,
messages) is one library per person at the device, not one per Luma account. Another account that signs
in here finds the first one's library. So each library remembers the account it syncs with, and:

- the library's own account: it syncs;
- another account, or one that can't be told yet (offline, a Hub that names no account, state from
  before this was kept that doesn't say): it is held. Nothing is sent, received, changed or deleted;
- its own account again after another was signed in here: it syncs, as ``returning``. What was changed on
  this device in between (``away``) is never taken as that account's. The service keeps it on this device
  and takes the account's version; without a way to compare, the library stays held.

The Notes library says itself whose it is, and under which sign-ins it was used since it was last compared
(``sync-owner``, notes_versions): people put backups back. That goes before what this record says. One that names
another account is held, and asked about; one used under another account's sign-in is compared as after a return.
Each check leaves a ``mark`` in it: a library without the last one was put back, and is ``checking`` until a pass
has looked at it.

What was changed in between is told from what the library held when the other account signed in
(``before``), never from the clock. Until that is sorted out and saved (``settled``) the library is
``checking``: its service works on it, and the apps and luma-coeditd still take it as held.

``Libraries.gate`` is called once per pass, under the sync lock, before anything is requested for a
service. A service missing from ``RETURN`` is never let through.

``libraries.json`` beside the sync state, kept through a sign-out. It names no account, only hashes:
``signed_in`` {registration, account, first, before}; ``accounts`` {account: its registrations here};
``libraries`` {service: {account, away: {before, after}, mark: what the last check left in the library {mark, was, sign_in, compared, path}, left: [items still held], different: registration compared
in vain (connect_recognise)}}; ``held`` {service: reason} for every service,
on or off: what ``status``, the apps (``why_held``) and luma-coeditd go by; ``lasting``: those of them held by
the pass before as well; ``told``, see connect_notice.py. ``before`` and ``after`` name files next to it with a mark for every page
(``_remember``); ``before`` is null when it wasn't taken as the other account signed in. ``signed_in`` also has
``unnamed``: the sign-ins just before it whose account nobody could ask for.
"""

from __future__ import annotations

import base64
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import unquote, urlsplit

from . import notes_versions

# How a service comes back to its own account after another was signed in here:
# "compare": it takes the account's version and keeps this device's changes here (returning());
# "proof": it goes on when every photo here is known to be its own (look), else it stays held;
# "hold": it can't tell what was added meanwhile, so it stays held.
RETURN = {
    "notes": "compare", "contacts": "compare", "calendar": "compare", "world-clocks": "compare",
    "weather-places": "compare", "leaf-books": "compare", "tide-sources": "compare",
    "photos": "proof", "messages": "hold", "calls": "hold",
}
# What each service leaves in the sync state once it has synced: "hub|device id|" + one of these.
TRACES = {
    "notes": ("notes", "notes-delta"),
    "contacts": ("contacts", "contacts-dav"),
    "calendar": ("calendar", "tasks"),
    "world-clocks": ("collection|world-clocks", "collection|clock-alarms-computer",
                     "collection|clock-alarms-handheld", "collection|clock-alarms-tv"),
    "weather-places": ("collection|weather-places",),
    "leaf-books": ("collection|leaf-books",),
    "tide-sources": ("collection|tide-sources", "collection|tide-library"),
    "photos": ("photos",),
    "messages": ("messages|sent", "messages|store"),
    "calls": ("calls|sent", "calls|store"),
}
# What the next registration of the same account goes on from; the rest belongs to one registration.
CARRIED = ("account-id", "photos-withheld", "photos-closed", "photos-asked", "notes", "notes-delta", *(suffix for suffixes in TRACES.values() for suffix in suffixes
                                                  if suffix.startswith("collection|")), "dav-withheld")

NOUNS = {
    "notes": "These notes", "contacts": "These contacts", "calendar": "This calendar", "photos": "These photos",
    "world-clocks": "These clocks", "weather-places": "These places", "leaf-books": "These books",
    "tide-sources": "This music library", "messages": "These messages", "calls": "This call history",
}
SINGULAR = frozenset({"calendar", "tide-sources", "calls"})
OTHER, OWNER_UNKNOWN, ACCOUNT_UNKNOWN, ADDED, OLD_HUB, CHECKING, TOO_MANY = (
    "other-account", "owner-unknown", "account-unknown", "changed-meanwhile", "cannot-compare", "checking", "too-many")


def sentence(service: str, reason: str, environment=None) -> str:
    """Why a library isn't syncing, for a person."""
    noun = NOUNS.get(service, "These items")
    one = service in SINGULAR
    stop = "so it isn’t syncing." if one else "so they aren’t syncing."
    if reason == OTHER:
        from .connect_device import device_word
        here = f"on this {device_word(environment)}"
        if one:
            return (f"{noun} belongs to another Luma account, so it stays {here} and doesn’t sync. "
                    "Sign in to that account again to sync it.")
        return (f"{noun} belong to another Luma account, so they stay {here} and don’t sync. "
                "Sign in to that account again to sync them.")
    if reason in (ADDED, OLD_HUB):
        return f"{noun} may include changes made while another Luma account was signed in, {stop}"
    if reason == TOO_MANY:
        return f"{noun} are more than Luma Connect can sync yet, {stop}"
    if reason == CHECKING:
        return f"Luma Connect is still checking {noun[0].lower() + noun[1:]}, {stop}"
    if reason == ACCOUNT_UNKNOWN:
        return f"Luma Connect can’t tell yet which account this is, {stop}"
    return (f"Luma can’t tell which account {noun[0].lower() + noun[1:]} {'belongs' if one else 'belong'} to, "
            f"so {'it’s' if one else 'they’re'} paused.")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _registration(identity) -> str:
    """This sign-in: its device id is new each time and in no other account's list, at whatever address."""
    return _hash(identity.device_id)


def _hub(address: str) -> str:
    """One Hub, however its address is written."""
    parts = urlsplit(address)
    port = "" if parts.port in (None, {"https": 443, "http": 80}.get(parts.scheme)) else f":{parts.port}"
    return f"{parts.scheme}://{(parts.hostname or '').rstrip('.')}{port}{parts.path.rstrip('/')}"


def account_fingerprint(address: str, reply: dict) -> str:
    """The account behind GET /api/hub/sync/account, hashed; "" when the Hub doesn't name one. Both names are
    the Hub's permanent number for the account ("u12", 12): the same in every sign-in, whatever its
    email address, name or phone number."""
    name = reply.get("dav_username")
    if not isinstance(name, str) or not name:
        account = reply.get("account")
        number = account.get("id") if isinstance(account, dict) else None
        name = f"u{number}" if isinstance(number, (int, str)) and not isinstance(number, bool) and number != "" else ""
    return _hash(f"{_hub(address)}|{name}") if name else ""


def _file(environment) -> Path:
    from .connect_sync import connect_data_directory
    return connect_data_directory(environment) / "libraries.json"


def _load(environment) -> dict:
    """{} only when there is no file yet: an unreadable one is an error, never "no owner"."""
    from .connect_sync import ConnectError
    path = _file(environment)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not all(isinstance(value.get(key), dict)
                                                  for key in ("signed_in", "libraries", "held")):
            raise ValueError("not a library record")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ConnectError(f"{path} could not be read ({error}); nothing is syncing.") from None
    return value


def _save(data: dict, environment) -> None:
    _write(_file(environment), data)


def _write(path: Path, value) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".libraries-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def page_contents(note) -> str:
    return _hash(json.dumps([note.title, note.body, list(note.runs)], sort_keys=True))


def mark(store, note, names: dict) -> list:
    """This very version of a page: [its title and contents, everything that is sent for it and whether it is
    deleted]. Built from what connect_notes sends, so a field sent later is compared as well."""
    from .connect_notes import _details, _item, _sent_hash
    return [page_contents(note),
            f"{_sent_hash(_item(note, names, _details(store, note)))}|{note.deleted_at}"]


@contextmanager
def _notes(environment):
    """The Notes library; None when there is none."""
    from .connect_sync import notes_store_path
    from .notes_backend import NotesStore
    path = notes_store_path(environment)
    if not path.exists():
        yield None
        return
    if not path.stat().st_size:
        raise OSError("cut short")      # opening it would make an empty library of it
    store = NotesStore(path)
    try:
        yield store
    finally:
        store.close()


def _remember(environment, name: str) -> str:
    """A mark for every page here now, in a file; its name. None when they can't be read."""
    notes: dict | None = {}
    try:
        with _notes(environment) as store:
            if store:
                names = {folder.id: folder.name for folder in store.list_folders()}
                notes = {note.id: mark(store, note, names) for deleted in (False, True) for note in store.list_notes(deleted=deleted)}
    except Exception:  # noqa: BLE001 - any reason at all: nothing here counts as known
        notes = None
    name = f"library-{name}.json"
    _write(_file(environment).parent / name, {"notes": notes})
    return name


# Whose each photo is, in library-photos.json: ``of`` {the sign-in it is of, "" when that isn't known: marks}, and ``last``
# {store: the sign-in of the last complete look at it}. A photo that is new in a look is of the sign-in only when the
# look before at the same store was of the same one: in between it was there for nobody else. What can't be looked at
# (missing, unreadable) notes nothing, and an empty folder says nothing of the drive that belongs there: that is another store.

def _seen(environment) -> dict:
    try:
        value = json.loads((_file(environment).parent / "library-photos.json").read_text(encoding="utf-8"))
        return {"of": dict(value["of"]), "last": dict(value["last"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"of": {}, "last": {}}       # nothing is proved


def _mark(name: str, size: int, changed: int) -> str:
    return _hash(f"{name}|{size}|{changed}")[:16]


def _stores(root: Path):
    """folder -> the store it is on: the photo folder itself, or another filesystem mounted inside it."""
    home, known = os.stat(root), {}
    def store(folder: Path) -> str:
        if folder not in known:
            device = os.stat(folder).st_dev
            known[folder] = f"{os.statvfs(folder).f_fsid or f'device {device}'}|{home.st_ino if device == home.st_dev else ''}"
        return known[folder]
    return store


def _proved(data: dict, seen: dict, store: str) -> str:
    """The sign-in a photo not seen before is of. ``alone``: the first one ever on this device, nobody was here before."""
    signed = data["signed_in"]
    return signed["registration"] if signed.get("alone") or seen["last"].get(store) == signed["registration"] else ""


def look(data: dict, environment, *, synced: dict | None = None, all_here: bool = False) -> set[str]:
    """Looks at every photo here, and returns the sign-ins they are of. ``synced`` (the sync state): what was read of
    photos the account has. ``all_here``: the library was found, or said, to be this account's: also what nobody knew."""
    from .connect_photos import PhotoSyncError, library_directory, photos_here
    root, registration = library_directory(environment), data["signed_in"]["registration"]
    here: dict[str, str] = {}
    complete = True
    try:
        folders: set[Path] = set()
        paths, store = photos_here(root, folders), _stores(root)
        for path in paths:
            found = path.lstat()
            here[_mark(path.name, found.st_size, found.st_mtime_ns)] = store(path.parent)
        stores = {store(folder) for folder in folders}     # also one without a photo: its first is new then
    except (OSError, PhotoSyncError):
        here, stores, complete = {}, set(), False
    seen = _seen(environment)
    owner = {mark: of for of, marks in seen["of"].items() for mark in marks}
    was = dict(owner), dict(seen["last"])
    for mark, at in here.items():
        owner.setdefault(mark, _proved(data, seen, at))
    owner.update({_mark(Path(path).name, *entry[:2]): registration for key, record in (synced or {}).items()
                  if key.endswith("|photos") for path, entry in record.get("cache", {}).items()})
    if all_here:
        owner.update({mark: registration for mark in here if not owner[mark]})
    seen["last"].update(dict.fromkeys(stores, registration))
    if was != (owner, seen["last"]):
        of: dict[str, list] = {}
        for mark, whose in owner.items():
            of.setdefault(whose, []).append(mark)
        _write(_file(environment).parent / "library-photos.json", {**seen, "of": of})
    return {owner[mark] for mark in here} if complete else set()


def _own(data: dict) -> set[str]:
    signed = data["signed_in"]
    return {signed["registration"], *data.get("accounts", {}).get(signed.get("account"), ())}


def photos_not_own(environment, files: dict[str, list]) -> tuple[set[str], set[str]]:
    """Of the photos a pass is about to send ({path: [size, time, sha256, ...]}): what is another sign-in's, and what
    nobody knows. A drive may have come since the check."""
    data = _load(environment)
    if not data or not files:
        return set(), set()
    from .connect_photos import library_directory
    seen, own, store = _seen(environment), _own(data), _stores(library_directory(environment))
    owner = {mark: of for of, marks in seen["of"].items() for mark in marks}
    mine, others, unknown = set(), set(), set()
    for path, (size, changed, sha, *_rest) in files.items():
        whose = owner.get(_mark(Path(path).name, size, changed))
        if whose is None:
            whose = _proved(data, seen, store(Path(path).parent))
        (mine if whose in own else others if whose else unknown).add(sha)
    return others - mine, unknown - mine


def _away(data: dict, account: str, before: str | None) -> None:
    """``account`` ("" for not known) was signed in, and ``before`` is what was here when it did: every
    other account's library was away."""
    for entry in data["libraries"].values():
        if merging := entry.get("away", {}).get("adopt"):
            # The answer was for what was here then, and nothing says what came since: asked again.
            entry["away"] = {"adopt": merging, "ended": True}
        elif not account or entry.get("account") != account:
            entry.pop("left", None)
            entry["away"] = {"before": entry.get("away", {}).get("before", before)}


def record_sign_in(identity, environment=None, *, late: bool = False) -> dict:
    """A registration this record hasn't seen, noted as it is made (save_identity). ``late``: found by a pass
    instead, so what was here when it was made isn't known."""
    data = _load(environment) or {"signed_in": {}, "libraries": {}, "held": {}}
    before, registration = data["signed_in"], _registration(identity)
    if before.get("registration") == registration:
        return data
    # Signed in and out again before anyone could ask who it was: told once this one's account is known (_unnamed).
    unnamed = [*before.get("unnamed", ()), {key: before.get(key) for key in ("registration", "before", "first", "old")}
               | {"synced_before": before.get("synced_before", [])}] if before and not before.get("account") else []
    # The lock file is made by the first pass of a signed-in device (push). A registration nobody could name has
    # synced nothing, but one from before this record may have.
    first = (bool(before.get("first")) and not before.get("account") and not before.get("old") if before
             else not (_file(environment).parent / ".sync.lock").exists())
    if before and not before.get("ended"):
        look(data, environment)
    data["signed_in"] = {"registration": registration, "account": "", "first": first,
                         "before": None if late else _remember(environment, f"before-{registration[:12]}")}
    if unnamed:
        data["signed_in"]["unnamed"] = unnamed
    if not before:
        (_file(environment).parent / "library-photos.json").unlink(missing_ok=True)
        data["signed_in"]["alone"] = first and not late
    look(data, environment)
    data.update(held={}, lasting=[])
    _save(data, environment)
    note_use(environment, registration)
    return data


def note_use(environment=None, registration: str = "") -> dict | None:
    """What the Notes library says of itself, and from now on that it is used under this sign-in: also in a backup
    made before the next pass. None when there is no library, {} when it can't be read."""
    from .connect_sync import load_identity
    try:
        with _notes(environment) as store:
            if store is None:
                return None
            return notes_versions.used(store, registration or _registration(load_identity(environment)))
    except Exception:  # noqa: BLE001 - then it is taken as one no pass has looked at
        return {}


def signed_out(environment=None) -> None:
    """What is here as a sign-in ends is of it; what comes after isn't."""
    from .connect_sync import ConnectError
    try:
        data = _load(environment)
        if data:
            look(data, environment)
            data["signed_in"]["ended"] = True
            _save(data, environment)
    except (ConnectError, OSError):
        pass        # the next sign-in notes it


_asked: dict[str, tuple] = {}       # {library: (its files, sign-in, what it said)}


def _in_use(environment, registration: str) -> dict | None:
    """note_use for a window that asks again and again. Opening the library touches its directory, which starts a
    pass, so it is only opened when it has changed."""
    from .connect_sync import notes_store_path
    path, files = notes_store_path(environment), []
    for name in (path, path.with_name(path.name + "-wal")):
        try:
            found = name.stat()
            # As root, SQLite sets the owner of the -wal each time: its st_ctime says nothing.
            files.append((found.st_ino, found.st_size, found.st_ctime_ns if name == path else found.st_mtime_ns))
        except OSError:
            files.append(None)
    known = _asked.get(str(path))
    if known and known[:2] == (files, registration):
        return known[2]
    said = note_use(environment, registration)
    if said != {}:
        _asked[str(path)] = (files, registration, said)
    return said


def _reason_held(service: str, environment, item: str = "", *, using: bool = False) -> str:
    from .connect_sync import ConnectError, load_identity
    try:
        identity = load_identity(environment)
        if identity is None:
            return ""
        said = _in_use(environment, _registration(identity)) if using and service == "notes" else None
        data = _load(environment)
    except ConnectError:
        return ACCOUNT_UNKNOWN
    if data.get("signed_in", {}).get("registration") != _registration(identity):
        return CHECKING     # no pass has run since this sign-in, or since the update
    if not data["signed_in"].get("account"):
        return ACCOUNT_UNKNOWN if service in data.get("lasting", ()) else CHECKING
    if item and item in data["libraries"].get(service, {}).get("left", ()):
        return CHECKING
    if said is not None and service not in data["held"] and not _last_seen(data, said):
        return CHECKING     # put back since the last pass
    return _shown(data, service)


def _says_now(said: dict, sign_in: str) -> tuple:
    return said.get("account", ""), said.get("mark"), {*said.get("sign_ins", ()), sign_in}


def _last_seen(data: dict, said: dict) -> bool:
    """Whether the Notes library that says this is the one the last pass looked at."""
    mark = data["libraries"].get("notes", {}).get("mark", {})
    return said.get("mark") in (mark.get("mark"), mark.get("was", mark.get("mark")))


def _shown(data: dict, service: str) -> str:
    """What passes by itself is called "checking" until it has lasted longer than one pass."""
    reason = data["held"].get(service, "")
    return reason if reason in ("", OTHER, OWNER_UNKNOWN) or service in data.get("lasting", ()) else CHECKING


def lasting(service: str, environment=None) -> bool:
    """Whether a hold that usually ends with the pass is still there after one."""
    from .connect_sync import ConnectError
    try:
        return service in _load(environment).get("lasting", ())
    except ConnectError:
        return True


def passing(service: str, notice: str) -> bool:
    """Whether what why_held says ends by itself with the next pass: nothing to tell a person."""
    return notice == sentence(service, CHECKING)


def why_held(service: str, environment=None, item: str = "") -> str:
    """Why this library, or this ``item`` of it, isn't syncing, or "", for the app that has it open: the
    Notes library is in use under this sign-in from then on (note_use)."""
    env = os.environ if environment is None else environment
    if env.get("FLATPAK_ID"):
        from .collaboration_transport import library_notice
        return library_notice()     # the record is the host's, not in the sandbox
    reason = _reason_held(service, environment, item, using=True)
    return sentence(service, reason, environment) if reason else ""


def ask_held(service: str, answer, item: str = "") -> None:
    """``answer(why_held(...))`` for an app's window, which never waits for Connect: at once, or in a sandbox from the
    main loop when the host has answered. Until then nothing is known: what is saved is saved here, and nothing opens live."""
    if os.environ.get("FLATPAK_ID"):
        from .collaboration_transport import ask_library_notice
        ask_library_notice(answer)
    else:
        answer(why_held(service, item=item))


def held_row(service: str, environment=None) -> dict:
    """What ``status`` says of a service that is on: ``held``, the sentence or "". A library of another or of no
    known account also has ``held_reason`` and, where it is cheap to know, ``local_count``: how much of it is here, never 0.
    Any other reason is left out while it is new. Once it lasts it is ``changed-meanwhile`` for what doesn't end by
    itself (messages, calls), ``too-many`` for photos that can't be synced however the question is answered, else ``checking``."""
    reason = _reason_held(service, environment)
    if reason not in ("", OTHER, OWNER_UNKNOWN):
        if not lasting(service, environment):
            return {"held": ""}
        from .connect_adopt import too_many
        if reason == CHECKING and service == "photos" and too_many(environment):
            return {"held": sentence(service, TOO_MANY), "held_reason": TOO_MANY}
        return {"held": sentence(service, reason, environment), "held_reason": reason if reason == ADDED else CHECKING}
    row: dict = {"held": sentence(service, reason, environment) if reason else ""}
    if reason in (OTHER, OWNER_UNKNOWN):
        row["held_reason"] = reason
        count = _local_count(service, environment, account=_account_of(service, reason, environment))
        if count:       # none to be seen, and still not known to be empty: shown without a number
            row["local_count"] = count
        from .connect_adopt import kept, taken_on
        from .connect_photos import MAX_MANIFEST_ITEMS
        if reason == OWNER_UNKNOWN and service == "photos" and (count or 0) > MAX_MANIFEST_ITEMS:
            row.update(held=sentence(service, TOO_MANY), held_reason=TOO_MANY)
        if reason == OWNER_UNKNOWN and taken_on(service, count):
            row["answers"] = True       # Luma Connect can ask about it
            if kept(service, environment):
                row["answer"] = "keep"
        if reason == OWNER_UNKNOWN and service == "tide-sources" and _only_servers(environment):
            row["reconnect"] = True     # removed and added again in Tide, they are this account's
    elif service == "photos":
        from .connect_adopt import withheld_photos
        count = withheld_photos(environment)
        if count:
            row["withheld_count"] = count
    return row


def _account_of(service: str, reason: str, environment) -> str:
    data = _load(environment)
    return (data["libraries"].get(service, {}) if reason == OTHER else data["signed_in"]).get("account") or ""


def _local_count(service: str, environment, account: str = "") -> int | None:
    """None for what can't be counted cheaply or can't be read now."""
    try:
        if service in ("messages", "calls"):
            from .connect_messages import LUMA_TRANSPORT, _read_rows, _store
            sent = f" WHERE coalesce(transport_id,'') NOT LIKE '{LUMA_TRANSPORT}%'" if service == "messages" else ""
            rows = _read_rows(_store(service, environment)[0], f"SELECT count(*) FROM {service}{sent}")
            return rows[0][0] if rows else 0
        if service == "tide-sources":
            from .connect_tide import library
            found = library(environment)
            if found is None or not found[0].exists():
                return 0
            with closing(sqlite3.connect(f"file:{found[0]}?mode=ro", uri=True, timeout=5)) as database:
                servers, other = (database.execute(f"SELECT count(*) FROM {rows}").fetchone()[0] for rows in (
                    "sources WHERE local=0", "(SELECT 1 FROM tracks WHERE favorite=1 UNION ALL SELECT 1 FROM playlists)"))
            return servers or (None if other else 0)
        if service == "notes":
            from .connect_sync import notes_store_path
            from .notes_backend import NotesStore
            path = notes_store_path(environment)
            if not path.exists():
                return 0
            store = NotesStore(path)
            try:
                return len(store.list_notes())
            finally:
                store.close()
        if service == "photos":
            from .connect_photos import library_directory, photos_here
            paths = photos_here(library_directory(environment))
            if not all(os.access(path, os.R_OK) for path in paths):
                return None
            return len(paths) or (None if _had_photos(environment) else 0)
        if service == "contacts":
            from .connect_sources import count
            return count(service, account) or None
        if service == "calendar":
            from .connect_sources import count
            return count(service, account)
        from .connect_collections import active_collections
        for collection in active_collections(environment):
            if collection.name == service:
                found = collection.read(collection.path(environment))
                return len(found[0]) if found else None
    except Exception:  # noqa: BLE001 - a count is extra: status never fails over it
        pass
    return None


def _only_servers(environment) -> bool:
    """Whether Tide's library is empty once its servers are removed: no playlist, and no favourite that has a copy
    in a folder on this device."""
    from .connect_tide import library
    try:
        with closing(sqlite3.connect(f"file:{library(environment)[0]}?mode=ro", uri=True, timeout=5)) as database:
            return database.execute("SELECT count(*) FROM sources WHERE local=0").fetchone()[0] > 0 and not any(
                database.execute(f"SELECT 1 FROM {rows} LIMIT 1").fetchone() for rows in (
                    "playlists", "tracks t JOIN copies c ON c.track_id=t.id JOIN sources s ON s.id=c.source_id "
                    "WHERE t.favorite=1 AND s.local=1"))
    except Exception:  # noqa: BLE001 - not known: nothing is promised
        return False


def _had_photos(environment) -> bool:
    """Whether an empty photo folder held any before: its drive may be away."""
    from .connect_sync import _load_state
    for key, record in _load_state(environment).items():
        if key.endswith("|photo-hashes") and record or key.endswith("|photos") and record.get("cache"):
            return True
    return bool(_seen(environment)["of"])


def settle_owners(**how) -> None:
    """Before a sign-out or a service turned off takes away what tells the owner, if no pass has settled it yet."""
    from .connect_sync import ConnectError
    try:
        libraries = Libraries(**how)
        if not libraries.data["signed_in"].get("account"):
            libraries.gate({})
    except (ConnectError, OSError):
        pass        # signing out goes on; what is known so far is written down


class Libraries:
    """The owners, for one pass of one registration. Called under the sync lock."""

    def __init__(self, *, environment, identity, address: str, http, state: dict, scope: str):
        self.environment, self.identity, self.address = environment, identity, address
        self.http, self.state, self.scope = http, state, scope
        self.account = ""
        self.problem: Exception | None = None      # why the account couldn't be asked for; worth a retry
        self._reply: dict | None = None
        self.after: str | None = None
        self.unsure = False         # what the Notes library says couldn't be checked
        self.looked: dict | None = None     # what it said then
        self.data = _load(environment)
        if self.data.get("signed_in", {}).get("registration") != _registration(identity):
            recorded, self.data = bool(self.data), record_sign_in(identity, environment, late=True)
            if not recorded:
                # Signed in before this record was kept.
                signed = self.data["signed_in"]
                signed.update(first=not self._earlier_sign_in(), old=True)
                signed["alone"] = signed["first"]
                if f"{scope}|revision" in state:
                    from .connect_services import enabled_services
                    services = enabled_services(_file(environment).parent)
                    signed["synced_before"] = [name for name, on in services.items() if on]
                self._save()

    def _save(self) -> None:
        _save(self.data, self.environment)

    # ------------------------------------------------------------ the account

    def _ask(self) -> dict:
        from .connect_sync import _account
        if self._reply is None:
            self._reply = _account(self.http, self.identity, self.address)
        return self._reply

    def _unnamed(self) -> None:
        """The sign-ins just before this one whose account nobody could ask for. This account lists them: nobody
        else was here, and what the first of them says of its library is true of this one's."""
        from .connect_sync import ConnectError
        signed = self.data["signed_in"]
        unnamed = signed.pop("unnamed", [])
        try:
            own = {_hash(device) for device in self._own_devices()} if unnamed else set()
        except ConnectError:
            own = set()
        for earlier in unnamed:
            mine = earlier["registration"] in own
            if not mine:
                for service in RETURN:      # also a library that never synced: what was made under that account isn't this one's
                    self.data["libraries"].setdefault(service, {"account": ""})
            _away(self.data, self.account if mine else "", earlier.get("before"))
            if mine:
                self.data.setdefault("accounts", {}).setdefault(self.account, []).append(earlier["registration"])
        # Only the first can be from before this record; those after it have synced nothing.
        if unnamed and unnamed[0].get("old") and all(earlier["registration"] in own for earlier in unnamed):
            signed.update(first=bool(unnamed[0].get("first")), synced_before=unnamed[0]["synced_before"])

    def _identify(self) -> None:
        """Whose this registration is; asked once, a registration never changes account."""
        from .connect_sync import AuthorisationError, ConnectError
        key = f"{self.scope}|account-id"
        if not self.state.get(key):
            try:
                found = account_fingerprint(self.address, self._ask())
            except AuthorisationError:
                raise
            except ConnectError as error:
                found, self.problem = "", error
            if found:
                self.state[key] = self._known(found)
        self.account = str(self.state.get(key) or "")
        if self.account and self.data["signed_in"].get("account") != self.account:
            self._unnamed()
            self.data["signed_in"]["account"] = self.account
            _away(self.data, self.account, self.data["signed_in"].get("before"))
            registrations = self.data.setdefault("accounts", {}).setdefault(self.account, [])
            registrations.append(self.data["signed_in"]["registration"])

    def _known(self, account: str) -> str:
        """The account as it is already written down. A Hub that moved to another address gives every account
        a new hash, but still lists the account's earlier registrations here: ids made on this device,
        which no other Hub and no other account has."""
        accounts = self.data.get("accounts", {})
        if account in accounts:
            return account
        own = {_hash(device) for device in self._own_devices()} if accounts else set()
        return next((name for name, registrations in accounts.items() if own & set(registrations)), account)

    def _own_devices(self) -> set[str]:
        """This account's registrations, signed-out ones included, as the Hub lists them to itself."""
        overview = self._ask().get("overview")
        rows = overview.get("devices") if isinstance(overview, dict) else None
        return {str(row["id"]) for row in rows or [] if isinstance(row, dict) and row.get("id")}

    # ------------------------------------------------- an owner not written down

    def _scopes(self, service: str) -> set[str]:
        """The registrations this library has synced under, from the sync state."""
        return {key[:-len(suffix) - 1] for key in self.state for suffix in TRACES[service]
                if key.endswith(f"|{suffix}") and key.count("|") == suffix.count("|") + 2}

    def _earlier_sign_in(self) -> bool:
        """For a sign-in from before this record. The lock file is made by the first sync ever and never
        written: older than this sign-in, there was another before it whose state went with its sign-out."""
        try:
            made = (_file(self.environment).parent / ".sync.lock").stat().st_mtime
        except OSError:
            return False
        try:
            return made < datetime.fromisoformat(self.identity.registered_at).timestamp()
        except (TypeError, ValueError):
            return True

    def own(self, device: str) -> bool | None:
        """Whether an earlier registration of this device is this account's; None when that can't be known now."""
        from .connect_sync import ConnectError
        if not self.account:
            return None
        for account, registrations in self.data.get("accounts", {}).items():
            if _hash(device) in registrations:
                return account == self.account
        try:
            if device not in self._own_devices():
                return False
        except ConnectError:
            return None
        self.data.setdefault("accounts", {}).setdefault(self.account, []).append(_hash(device))
        self._save()
        return True

    def _first_owner(self, service: str) -> bool:
        """Whether a library whose owner was never written down is this account's. Only on what covers every
        sign-in it can have synced under; UPGRADE.md says why what a sign-out leaves behind doesn't."""
        others = {device for scope in self._scopes(service) - {self.scope}
                  if (device := scope.rsplit("|", 1)[-1]) != self.identity.device_id}
        if self.data.get("accounts", {}).keys() - {self.account}:
            return False        # another account was here since: what was made under it is in the library too
        if others:
            return others <= self._own_devices()
        signed = self.data["signed_in"]
        return bool(self._scopes(service) or signed.get("first") or service in signed.get("synced_before", ()))

    # --------------------------------------------------------------- the check

    def gate(self, enabled: dict[str, bool]) -> dict[str, str]:
        """Turns off in ``enabled`` every service whose library isn't this account's. Returns why, per service."""
        from . import connect_adopt
        from .connect_sync import AuthorisationError, ConnectError
        self._identify()
        self.data["signed_in"].pop("ended", None)       # the sign-out was cut off
        held: dict[str, str] = {}
        stopped: dict[str, str] = {}
        # Every service, also one that is off: whose it is can be known now, and perhaps not when it is turned on.
        for service in dict.fromkeys((*RETURN, *enabled)):
            on = bool(enabled.get(service))
            try:
                reason = self._reason(service, on)
            except AuthorisationError:
                raise
            except ConnectError as error:
                reason = getattr(error, "held_reason", ACCOUNT_UNKNOWN)
                self.problem = error if on else self.problem
            if reason:
                held[service] = reason
                enabled[service] = False
                if on:
                    stopped[service] = reason
            elif self.away(service) and "left" not in self.data["libraries"][service]:
                held[service] = CHECKING        # until settled()
        before = self.data["held"]
        self.data.update(held=held, lasting=[service for service, reason in held.items()
                                             if reason not in (OTHER, OWNER_UNKNOWN) and service in before])
        if self.account:
            self._carry()
        self.state[f"{self.scope}|returning"] = sorted(
            service for service, entry in self.data["libraries"].items() if enabled.get(service) and entry.get("away")
            and "adopt" not in entry["away"])
        merging = sorted(service for service in self.data["libraries"] if connect_adopt.pending(self, service))
        self.state.pop(f"{self.scope}|adopting", None)
        if merging:
            self.state[f"{self.scope}|adopting"] = merging
        self._save()
        self._say_whose()
        self._forget()
        return stopped

    def _forget(self) -> None:
        """Marks no library needs any more."""
        used = {"library-photos.json"} | {name for entry in self.data["libraries"].values()
                                           for key, name in entry.get("away", {}).items() if key in ("before", "after")}
        if not self.account:
            signed = self.data["signed_in"]
            used.update(entry.get("before") for entry in (signed, *signed.get("unnamed", ())))
        if not self.data["libraries"].get("notes", {}).get("account"):
            used.add(self.data["signed_in"].get("before"))      # connect_empty: what was here is gone since
        for path in _file(self.environment).parent.glob("library-*.json"):
            if path.name not in used:
                path.unlink(missing_ok=True)

    def _says(self) -> dict | None:
        """What the Notes library says of itself; {} nothing, None: there is no library."""
        from .connect_sync import ConnectError
        self.unsure = True
        try:
            with _notes(self.environment) as store:
                said = store and (notes_versions.owner(store) or {})
        except (OSError, sqlite3.Error) as error:
            raise ConnectError(f"The Notes library could not be read ({error}).") from None
        self.unsure, self.looked = False, said or {}
        return said

    def _put_back(self) -> bool:
        """Whether the Notes library is another account's, or of nobody known, whatever the record says. One used
        under another account's sign-in comes back like after a return, with nothing known of what was written then."""
        from .connect_sync import ConnectError
        entry = self.data["libraries"]["notes"]
        try:
            said = self._says()
        except ConnectError:
            if entry["account"] != self.account:
                return True         # held, or asked about, as it is
            raise
        if said is None:
            return False
        if whose := said.get("account"):
            another = whose != self.account
        else:       # a copy from before libraries said it, or of unknown origin
            another = bool(entry.get("mark") and self.data.get("accounts", {}).keys() - {self.account})
        if another:
            own = {self.data["signed_in"]["registration"], *self.data.get("accounts", {}).get(entry["account"], ())}
            if entry["account"] == self.account:
                entry["account"] = ""
            elif not _last_seen(self.data, said) and (not whose or set(said["sign_ins"]) - own):
                # Put back while its account is away: what was here when this one signed in says nothing of it.
                entry["away"] = {"before": None}
                entry.pop("left", None)
            return True
        others = set(said.get("sign_ins", ())) - _own(self.data)
        if others and (entry["account"] != self.account or not entry.get("away") or not _last_seen(self.data, said)):
            self.unsure = True      # until the Hub has said whose they are
            others -= {_hash(device) for device in self._own_devices()}
            self.unsure = False
            if others:
                entry["away"] = {"before": None}
                entry.pop("left", None)
        if whose and entry["account"] != self.account:
            entry["account"] = self.account
            if not others:
                entry.pop("away", None)     # nobody else has used this one
        return False

    def notes_replaced(self) -> bool:
        """Whether the Notes library isn't the one the last pass looked at."""
        said = self._says()
        return said is not None and not _last_seen(self.data, said)

    def notes_mark(self) -> str | None:
        return self.data["libraries"].get("notes", {}).get("mark", {}).get("mark")

    def _say_whose(self) -> None:
        """Once this record is saved, in the library too. The sign-ins it was used under stay until what was written
        then is sorted out."""
        entry, now = self.data["libraries"].get("notes", {}), self.data["signed_in"]["registration"]
        if not self.account or self.unsure:
            note_use(self.environment, now)
            return
        away = entry.get("away") or {}
        mine = self.account == (entry.get("account") if "adopt" not in away else not away.get("ended") and away["adopt"])
        compared = mine and (not away or "adopt" in away)
        try:
            with _notes(self.environment) as store:
                if store is None:
                    return
                said = notes_versions.used(store, now)
                if self.looked is not None and _says_now(said, now) != _says_now(self.looked, now):
                    entry["mark"] = {"mark": "another"}     # put back since: nothing is sent, the next pass looks at it
                    self._save()
                    return
                whose, sign_ins = (self.account if mine else said["account"] or entry.get("account", "")), said["sign_ins"]
                mark = {"mark": said.get("mark"), "sign_in": now, "compared": compared, "path": str(store.path)}
                if not said.get("mark") or mark != entry.get("mark") or whose != said["account"] or compared and sign_ins != [now]:
                    entry["mark"] = {**mark, "mark": os.urandom(8).hex(), "was": said.get("mark")}
                    self._save()        # a pass cut off here knows both
                    notes_versions.put_owner(store, whose, [now] if compared else sign_ins, entry["mark"]["mark"])
                    del entry["mark"]["was"]
                    self.looked = notes_versions.owner(store)
                    self._save()
        except (OSError, sqlite3.Error):
            pass        # it says what it did, and is compared next time

    def _marks(self, name: str | None):
        try:
            return json.loads((_file(self.environment).parent / str(name)).read_text(encoding="utf-8"))["notes"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _reason(self, service: str, enabled: bool) -> str:
        if not self.account:
            return ACCOUNT_UNKNOWN
        if service not in RETURN:
            return OWNER_UNKNOWN
        entry = self.data["libraries"].setdefault(service, {"account": ""})
        from . import connect_adopt
        away = entry.get("away") or {}
        if service == "notes" and away.get("adopt") == self.account and not away.get("ended"):
            if self.notes_replaced():
                entry["away"] = {"adopt": self.account, "ended": True}      # the answer was for another library
                if self.looked.get("account") == self.account:
                    entry["account"] = ""       # this one says itself whose it is
                    del entry["away"]
        if connect_adopt.pending(self, service):
            return ""
        if half := (entry.get("away") or {}).get("adopt"):
            return OWNER_UNKNOWN if half == self.account else OTHER     # its items are in that account now
        another = service == "notes" and self._put_back()
        if entry["account"] not in ("", self.account):
            return OTHER
        if not entry["account"]:
            if another or not self._first_owner(service):
                from .connect_empty import empty
                from .connect_photos import library_directory
                from .connect_recognise import recognised
                if empty(service, self):
                    self.start_over(service)
                    if service == "photos":     # made if need be, so that it can be looked at from now on
                        library_directory(self.environment).mkdir(exist_ok=True)
                elif not (enabled and recognised(self, service)):
                    return OWNER_UNKNOWN
                entry.pop("away", None)
            entry["account"] = self.account
            if service == "photos" and not self.data["signed_in"].get("first"):
                look(self.data, self.environment, synced=self.state, all_here=True)
        if RETURN[service] == "proof":
            entry.pop("away", None)
            strangers = look(self.data, self.environment) - _own(self.data)
            return OWNER_UNKNOWN if "" in strangers else ""      # another sign-in's are kept back (connect_adopt)
        away = entry.get("away")
        if away:
            if "after" not in away:
                if self.after is None:
                    self.after = _remember(self.environment, f"after-{_registration(self.identity)[:12]}")
                away["after"] = self.after
                self.state.pop(f"{self.scope}|returned", None)
            if RETURN[service] == "hold":
                return ADDED
        return ""

    def start_over(self, service: str, agreed: dict | None = None) -> None:
        """Whose it was isn't known, and nothing is here, or only what the account has too (``agreed``: the state
        to go on from, connect_recognise): a first sync for this account. What any earlier sign-in acknowledged
        goes first, so that nothing missing here now is taken as deleted."""
        from .connect_sync import _save_state, notes_store_path
        suffixes = {*TRACES[service], *({"tide-secrets"} if service == "tide-sources" else ())}
        for key in [key for key in self.state if key.count("|") >= 2 and key.split("|", 2)[2] in suffixes]:
            del self.state[key]
        for key, record in self.state.items():
            if key.endswith("|dav-withheld"):
                for kind in {"contacts": ("contacts",), "calendar": ("calendar", "tasks")}.get(service, ()):
                    record.pop(kind, None)
        for suffix, record in (agreed or {}).items():
            if suffix == "dav-withheld":
                self.state.setdefault(f"{self.scope}|{suffix}", {}).update(record)
            else:
                self.state[f"{self.scope}|{suffix}"] = record
        for suffix in ("revision", "revision-held"):       # everything is fetched, whatever another service saw
            self.state.pop(f"{self.scope}|{suffix}", None)
        if service == "notes" and notes_store_path(self.environment).exists():
            from .notes_backend import NotesStore
            store = NotesStore(notes_store_path(self.environment))
            try:
                store.forget_sync() if agreed is None else store.forget_versions()
            finally:
                store.close()
        _save_state(self.state, self.environment)       # before the library has an owner

    def foreign(self, service: str) -> bool:
        """For sharing that goes on while its service is switched off: not with another account's library."""
        return not self.account or self.data["held"].get(service, CHECKING) != CHECKING

    def _carry(self) -> None:
        """A new registration of the same account goes on from what the one before had acknowledged."""
        own = {key[:-len("|account-id")] for key, value in self.state.items()
               if key.endswith("|account-id") and value == self.account} - {self.scope}
        for scope in own:
            # The same registration at another address of its Hub goes on from everything.
            same = scope.rsplit("|", 1)[-1] == self.identity.device_id
            for suffix in [key[len(scope) + 1:] for key in self.state if key.startswith(f"{scope}|")] if same else CARRIED:
                value = self.state.pop(f"{scope}|{suffix}", None)
                if suffix == "dav-withheld" and value and f"{self.scope}|{suffix}" in self.state:
                    # One service was looked at already (start_over): what is kept back of the others goes along.
                    for kind, items in value.items():
                        self.state[f"{self.scope}|{suffix}"].setdefault(kind, {}).update(
                            {uid: entry for uid, entry in items.items() if uid not in self.state[f"{self.scope}|{suffix}"][kind]})
                    continue
                if suffix == "account-id" or value is None or f"{self.scope}|{suffix}" in self.state:
                    continue
                if isinstance(value, dict):
                    value = {key: entry for key, entry in value.items() if key not in ("pulled_revision", "fingerprint")}
                self.state[f"{self.scope}|{suffix}"] = value

    # ------------------------------------------------------------- coming back

    def away(self, service: str) -> dict | None:
        return self.data["libraries"].get(service, {}).get("away")

    def pages_away(self) -> dict | None:
        """{before, after}: the mark of every page when another account signed in here, and when this one was back."""
        away = self.away("notes")
        return away and {**{name: self._marks(away.get(name)) for name in ("before", "after")},
                         "left": self.data["libraries"]["notes"].get("left"),
                         "keep": lambda value: keep_here(self.environment, "notes-arrangement", value)}

    def hold(self, service: str, reason: str) -> str:
        """A service that finds out on the way that it can't go on."""
        self.data["held"][service] = reason
        self._save()
        return sentence(service, reason, self.environment)

    def settled(self, service: str, left=()) -> None:
        """What was changed here while another account was signed in is sorted out, but for the items ``left``:
        the library syncs, and only those are still held."""
        # The address book service may have been away: Personal has not been looked at then.
        for suffix in {"contacts": ("contacts-dav",), "calendar": ("calendar", "tasks")}.get(service, ()):
            if not self.state.get(f"{self.scope}|{suffix}", {}).keys() & {"migrated", "sorted"}:
                return
        if "adopt" in (self.away(service) or {}):
            from .connect_adopt import finished
            if left or not finished(self, service):
                return
            self.data["libraries"][service]["account"] = self.account
            self.data["libraries"][service].pop("empty", None)
        if left:
            self.data["libraries"][service]["left"] = sorted(left)
            self.data["held"].pop(service, None)
            self._save()
            if service == "notes":
                self._say_whose()
            return
        self.data["libraries"].get(service, {}).pop("left", None)
        if self.data["libraries"].get(service, {}).pop("away", None) is not None:
            key = f"{self.scope}|returning"
            self.state[key] = [name for name in self.state.get(key, []) if name != service]
            self.data["held"].pop(service, None)
            self._save()
            if service == "notes":
                self._say_whose()


def returning(state: dict, scope: str, service: str) -> bool:
    """Whether this pass is the library's first with its account after another was signed in here."""
    return service in state.get(f"{scope}|returning", ())


# Contacts, events and tasks in Personal. A sign-out and a switch to another account copy the account's into
# Personal, and the next sign-in moves Personal into the account. ``dav-withheld`` {kind: {uid: [contents,
# copied]}} names what isn't sent as long as it is as it was then:
# - copied (True): the account had it, with these contents. Gone from there since: deleted on another device.
# - not copied (False): added or changed here while another account was signed in.
# - None: copied while the account couldn't be asked. Nothing is kept back: it moves as it did before this record.
# Changed again afterwards it is the person's own change, and goes the way of everything in Personal.

# Written by a store or by its sync, never by a person. Everything else counts, known here or not.
_VOLATILE = frozenset({"VERSION", "LAST-MODIFIED", "DTSTAMP", "CREATED", "SEQUENCE", "REV", "PRODID", "X-EVOLUTION-WEBDAV-ETAG",
                       "X-EVOLUTION-WEBDAV-HREF", "X-EVOLUTION-CALDAV-ETAG", "X-EVOLUTION-CALDAV-HREF"})
_VOLATILE_PARAMETERS = ("X-EVOLUTION-E164", "X-EVOLUTION-UI-SLOT", "X-EVOLUTION-ENDDATE")
# Where ";" or "," separates values, a backslash before it is part of what is said. Elsewhere a server may add or drop it.
_SEPARATORS = {"N": ";,", "ADR": ";,", "ORG": ";", "CATEGORIES": ",", "RESOURCES": ","}

_HEAD = re.compile(r'((?:[^":]|"[^"]*")*):(.*)', re.DOTALL)
_PARAMETER = re.compile(r';((?:[^";]|"[^"]*")*)')


def _picture(value: str) -> str:
    """What is in a card's picture: Personal keeps it as a file, the account as text in the card."""
    try:
        if value.startswith("file://"):
            path = Path(unquote(urlsplit(value).path))
            data = path.read_bytes() if path.is_file() else b""
        else:
            data = base64.b64decode(value.partition("base64,")[2] or value, validate=True)
    except (OSError, ValueError):
        return ""
    return hashlib.sha256(data).hexdigest() if data else ""


def _said(line: str) -> str:
    """One line, "" for a volatile one: its parameters in one order and without the quotes a server may leave out."""
    found = _HEAD.fullmatch(line)
    if not found:
        return line
    raw = found[1].split(";", 1)[0]
    if raw.upper() in _VOLATILE:
        return ""
    name = raw.upper().removeprefix("X-EVOLUTION-")     # its name in a vCard 3 for what only vCard 4 has
    parameters = sorted(key.upper() + equals + value.replace('"', "") for entry in _PARAMETER.findall(found[1][len(raw):])
                        for key, equals, value in (entry.partition("="),) if key.upper() not in _VOLATILE_PARAMETERS and entry.upper() != "VALUE=URI")
    if name in ("PHOTO", "LOGO") and (picture := _picture(found[2])):
        return f"{name}:{picture}"
    if name in ("BDAY", "ANNIVERSARY"):
        return f"{name}:{found[2].replace('-', '')}"
    keep = _SEPARATORS.get(name, "")
    value = re.sub(r"\\(.)", lambda code: code[1] if code[1] in ";," and code[1] not in keep else code[0], found[2])
    if ";" in keep:
        value = re.sub(r"(?<!\\);+$", "", value)        # parts left empty at the end
    return ";".join((name, *parameters)) + ":" + value


def contents(text: str) -> str:
    """What a card, event or task says, however and whenever it was written down: its lines in any order, each in the
    part it stands in (an alarm, an exception)."""
    parts: list[list[str]] = [[]]
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line.upper().startswith("BEGIN:"):
            parts.append([])
        elif line.upper().startswith("END:") and len(parts) > 1:
            part = sorted(parts.pop())
            parts[-1].append(json.dumps([line[4:].upper(), part]))
        elif said := _said(line):
            parts[-1].append(said)
    return _hash(json.dumps([sorted(part) for part in parts]))


def copied(state: dict, scope: str, kind: str, items: dict[str, str], theirs, behind: dict[str, str] = {},
           changed: set[str] | None = None) -> None:
    """``items`` {uid: contents} are in Personal now as copies of the account's. ``theirs``: what the account
    has, None when it can't be asked: only what an earlier copy says is known then. One it never got isn't deleted
    there: it stays the person's to send. ``behind``: what the account still says of those ``changed`` here last."""
    changed = changed or set()
    record = state.setdefault(f"{scope}|dav-withheld", {}).setdefault(kind, {})
    for uid, now in items.items():
        if theirs is None:
            # "": changed here, and what the account says isn't known.
            record[uid] = ["", True] if uid in changed else [now, True if record.get(uid) == [now, True] else None]
        elif uid in theirs:
            record[uid] = [behind.get(uid, now), True]
        else:
            record.pop(uid, None)


def to_move(state: dict, scope: str, kind: str, items: dict[str, str], first: bool) -> set[str]:
    """Which of Personal's items may move into the account: all of them on the ``first`` pass of a sign-in,
    then only those kept back so far that were changed, and copies made while the account couldn't be asked."""
    record = state.get(f"{scope}|dav-withheld", {}).get(kind, {})
    return {uid for uid, now in items.items() if first or record.get(uid, (now, True))[0] != now
            or record.get(uid, (now, True))[1] is None}


def keep_back(state: dict, scope: str, kind: str, items: dict[str, str], theirs) -> tuple[set[str], set[str]]:
    """Of ``items``, in Personal: (those that stay there and are never sent, those that aren't sent because the
    account has them already)."""
    record = state.setdefault(f"{scope}|dav-withheld", {}).setdefault(kind, {})
    back = returning(state, scope, "contacts" if kind == "contacts" else "calendar")
    stay, known = set(), set()
    for uid, now in items.items():
        then = record.get(uid)
        if then and then[0] == now and then[1] is None:
            continue
        if then and then[0] == now:
            (known if then[1] and uid in theirs else stay).add(uid)
        elif back:
            record[uid] = [now, False]
            stay.add(uid)
    return stay, known


def moved(state: dict, scope: str, kind: str, uids) -> None:
    """The account has these, and Personal no longer does."""
    for uid in uids:
        state.get(f"{scope}|dav-withheld", {}).get(kind, {}).pop(uid, None)


def changed_here(state: dict, scope: str, kind: str, items: dict[str, str]) -> set[str]:
    """Of ``items``, in Personal: those copied at a sign-out that say something else than the account did then. Their time
    doesn't tell: Evolution leaves a card's REV as it was when it is changed in the account's address book."""
    record = state.get(f"{scope}|dav-withheld", {}).get(kind, {})
    return {uid for uid, now in items.items() if uid in record and record[uid][1] and record[uid][0] != now}


def back_home(state: dict, scope: str, suffix: str) -> None:
    """Saved before its items are copied into Personal. Should this sign-in go on (the Hub refused the sign-out, or it
    was cut off), the next pass moves Personal again, as after a sign-in."""
    for done in ("migrated", "sorted"):
        state.get(f"{scope}|{suffix}", {}).pop(done, None)


def keep_here(environment, name: str, value) -> Path:
    """This device's version of a list, as a file of its own, before the account's version replaces it."""
    directory = _file(environment).parent / "kept"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False)
    path = directory / f"{name}-{_hash(text)[:12]}.json"
    if not path.exists():
        temporary = directory / f".{path.name}"
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    return path


def after_sign_out(state: dict) -> dict:
    """What stays of the sync state: what the account's next sign-in here goes on from, and the traces of a
    library whose owner isn't written down. No credential is in it."""
    suffixes = {*CARRIED, *(suffix for group in TRACES.values() for suffix in group)} - {
        "contacts-dav", "calendar", "tasks", "messages|sent", "messages|store", "calls|sent", "calls|store"}
    return {key: value for key, value in state.items()
            if key.count("|") >= 2 and key.split("|", 2)[2] in suffixes}
