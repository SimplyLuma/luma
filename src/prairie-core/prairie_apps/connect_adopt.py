# SPDX-License-Identifier: Apache-2.0

"""The answer to "Sync what's on this computer?", asked for a library whose account nobody can tell.

``answer`` takes it for exactly what was shown: the account and the set of services. ``keep`` is written
down for that account. ``adopt`` writes an ``away`` of its own, {"adopt": account}, at each library; until
``finished``, the library stays held ("checking", live editing too) and has no owner.

The passes that follow are the services' ordinary first pass. Before it, what would lose something in one
is set apart here, under an id made from the old one and the contents, so that a pass that was cut off and
runs again makes no second copy:
- the same on both sides: one; only on one side: sent or fetched;
- different in anything that is sent: the account's keeps the id, this device's becomes an item of its own.
  A book is one entry: its marks are joined and the later position is taken (connect_leaf). A list that differs is
  also kept as it was here, order included, as a file (connect_library.keep_here);
- in Recently Deleted here: never deleted in the account. The account's page comes back, and a deleted version
  with other contents stays in Recently Deleted.
What is withheld as another, known account's (``withheld``, ``dav-withheld``) stays withheld.

Photos (``merge_photos``) go by what is in the file, and no file here is touched: it keeps its name, folder, album and
time, and the account keeps the name and time it has. Two files that differ, edited or described differently, are two photos.
Until the merge is finished this device also lists every photo of the account it doesn't have yet, so none is hidden
there, and fetches it, also one deleted here before or meanwhile. It goes in rounds of ROUND_SECONDS, after the
other services. What was added while another known account was signed in is kept back (``photos-withheld``).
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid

from .connect_library import CHECKING, OWNER_UNKNOWN, TRACES, contents, keep_here
from .connect_recognise import server_texts

COPY = " (other copy)"
TAKING = "connect-taking:"
# What can be merged here. The others stay paused and the question doesn't name them.
READY = frozenset({"notes", "contacts", "calendar", "world-clocks", "weather-places", "leaf-books", "photos"})
ROUND_SECONDS = 30.0


def _other_id(*parts: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "|".join(("luma-other-copy", *parts))))


def adopting(state: dict, scope: str, service: str) -> bool:
    """Whether this pass merges this library into the account."""
    return service in state.get(f"{scope}|adopting", ())


# ------------------------------------------------------------------ the answer

def question(environment, identity) -> dict:
    """What an answer has to name, for ``status``: {} while the account isn't known here."""
    from .connect_library import _load, _registration
    signed = _load(environment).get("signed_in", {})
    if identity is None or signed.get("registration") != _registration(identity) or not signed.get("account"):
        return {}
    return {"account": signed["account"], "device": identity.device_id}


def taken_on(service: str, count: int | None) -> bool:
    """Whether the question can be about this library. ``count``: what of it is here. Not about photos while their
    folder is empty, away or unreadable, or holds more than sync takes."""
    from .connect_photos import MAX_MANIFEST_ITEMS
    return service in READY and (service != "photos" or 0 < (count or 0) <= MAX_MANIFEST_ITEMS)


def kept(service: str, environment) -> bool:
    from .connect_library import _load
    data = _load(environment)
    return service in data.get("kept", {}).get(data.get("signed_in", {}).get("account", ""), ())


def answer(choice: str, *, account: str, device: str, services, environment=None, http=None) -> bool:
    """Writes the answer down. False, and nothing is changed, when it isn't what would be asked now."""
    from . import connect_sync as sync
    from .connect_library import Libraries
    from .connect_services import enabled_services
    if choice not in ("adopt", "keep"):
        raise ValueError(choice)
    services = set(services)
    with sync._sync_lock(environment):
        identity = sync.load_identity(environment)
        if identity is None or not account or not services or identity.device_id != device:
            return False
        address, state = sync.hub_url(identity.hub), sync._load_state(environment)
        libraries = Libraries(environment=environment, identity=identity, address=address,
                              http=http or sync.HubClient(), state=state, scope=f"{address}|{identity.device_id}")
        enabled = enabled_services(sync.connect_data_directory(environment))
        shown = {name for name, on in enabled.items() if on}
        other = "notes" in services and libraries.notes_replaced()
        libraries.gate(enabled)
        sync._save_state(state, environment)
        if libraries.account != account or other:
            return False
        entries = libraries.data["libraries"]
        if choice == "adopt" and not any(libraries.data["held"].get(name) == OWNER_UNKNOWN for name in services) and all(
                _merging(entries.get(name, {}), account) for name in services):
            return True     # pressed twice
        from .connect_library import _local_count, look
        if services != {name for name, reason in libraries.data["held"].items() if reason == OWNER_UNKNOWN and name in shown
                        and taken_on(name, _local_count(name, environment) if name == "photos" else None)}:
            return False
        for_account = libraries.data.setdefault("kept", {})
        if choice == "keep":
            for_account[account] = sorted({*for_account.get(account, ()), *services})
        else:
            for_account[account] = sorted(set(for_account.get(account, ())) - services)
            if "photos" in services:
                look(libraries.data, environment, all_here=True)
            for name in services:
                entries[name]["away"] = {"adopt": account, "start": True}
                libraries.data["held"][name] = CHECKING
        libraries._save()
    return True


def _merging(entry: dict, account: str) -> bool:
    return entry.get("away", {}).get("adopt") == account or entry.get("account") == account


# ----------------------------------------------------------------- hooks of Libraries

def pending(libraries, service: str) -> bool:
    """Whether this library is being taken into the account signed in now. What earlier sign-ins acknowledged
    goes once, before the first pass; what is withheld stays."""
    away = libraries.data["libraries"].get(service, {}).get("away") or {}
    if not libraries.account or away.get("adopt") != libraries.account or away.get("ended"):
        return False
    if away.get("start"):
        _forget(libraries, service)
        del away["start"]
        libraries._save()
    return True


def _forget(libraries, service: str) -> None:
    from .connect_sync import _save_state, notes_store_path
    state, scope = libraries.state, libraries.scope
    withheld: dict = {}
    if service == "photos":
        _forget_photos(libraries)
    for key in [key for key in state if key.count("|") >= 2 and key.split("|", 2)[2] in
                {*TRACES[service], *({"tide-secrets"} if service == "tide-sources" else ())}]:
        record = state.pop(key)
        if key.endswith("|notes-delta") and isinstance(record, dict):
            withheld.update(record.get("withheld") or {})
    if service == "notes":
        path = notes_store_path(libraries.environment)
        state[f"{scope}|notes-delta"] = {"store": str(path), "notes": {}, "bootstrapped": False, "withheld": withheld}
        if path.exists():
            from . import notes_versions
            from .notes_backend import NotesStore
            store = NotesStore(path)
            try:
                with store.connection:
                    store.connection.execute("DELETE FROM note_crdt")       # of documents at the other account
                    store.connection.execute("DELETE FROM metadata WHERE key IN ('cloud-layout','cloud-layout-apart')")
                withheld.update({**notes_versions.apart(store), **withheld})
                store.forget_versions()
            finally:
                store.close()
    for kind in {"contacts": ("contacts",), "calendar": ("calendar", "tasks")}.get(service, ()):
        for key in [key for key in state if key.endswith("|dav-withheld") and key != f"{scope}|dav-withheld"]:
            for uid, entry in state[key].get(kind, {}).items():
                state.setdefault(f"{scope}|dav-withheld", {}).setdefault(kind, {}).setdefault(uid, entry)
    if service in ("messages", "calls"):
        from .connect_messages import forget_cloud_history
        forget_cloud_history(service, libraries.environment)    # another account's, as it was last seen here
    _save_state(state, libraries.environment)


def _forget_photos(libraries) -> None:
    """What was read of the files stays, so that no photo is read twice, and what another account's photos are."""
    state, scope = libraries.state, libraries.scope
    read, withheld = {}, set()
    for key in [key for key in state if key.endswith(("|photos", "|photo-hashes", "|photos-withheld", "|photos-more"))]:
        record = state[key]
        if key.endswith("|photos-withheld"):
            withheld.update(state.pop(key))
        elif not key.endswith("|photos-more"):
            read.update(record.get("cache", {}) if key.endswith("|photos") else record)
        if not key.endswith("|photos"):
            state.pop(key, None)
    state[f"{scope}|photo-hashes"] = read
    state[f"{scope}|photos-withheld"] = sorted(withheld)


def finished(libraries, service: str) -> bool:
    """Whether every part of the service has been through its first pass: one that was skipped left no record."""
    state, scope = libraries.state, libraries.scope
    if service == "notes":
        return "pulled_revision" in state.get(f"{scope}|notes-delta", {})
    if service in ("contacts", "calendar"):
        return all(state.get(f"{scope}|{suffix}", {}).get("migrated") for suffix in
                   {"contacts": ("contacts-dav",), "calendar": ("calendar", "tasks")}[service])
    from .connect_collections import active_collections
    from .connect_services import SERVICE_OF
    names = [f"collection|{entry.name}" for entry in active_collections(libraries.environment)
             if SERVICE_OF.get(entry.name, entry.name) == service]
    return (all if names else any)(f"{scope}|{suffix}" in state for suffix in names or TRACES[service])


# ------------------------------------------------------------------ notes

def notes_sync(libraries):
    """The notes exchange for this pass."""
    from .connect_notes import NotesDeltaSync
    away = libraries.away("notes")
    return _notes_class(NotesDeltaSync) if away and "adopt" in away else NotesDeltaSync


def _notes_class(base):
    from . import connect_notes as notes

    class Adopting(base):
        def _bootstrap(self) -> None:
            """What the account holds is never taken as seen here, not even as sent from here: a pass that was cut off
            may have sent a page that was edited since, and _set_aside compares every page."""
            self.record["bootstrapped"] = True

        def _set_aside(self) -> int:
            from .connect_sync import ConnectError
            if int(self.state.get(f"{self.scope}|capabilities", {}).get("notes_layout", 0) or 0) >= 2:
                self._folders()
            reply = self.http.get_json(f"{self.address}/api/hub/sync/notes", token=self.token)
            items = reply.get("items") if isinstance(reply, dict) else None
            if not isinstance(items, list):
                raise ConnectError("The sync host's list of notes could not be read.")
            acked, copies = self.record["notes"], 0
            store = notes.NotesStore(self.store_path)
            try:
                names = {folder.id: folder.name for folder in store.list_folders()}
                here = {note.id: note for deleted in (False, True) for note in store.list_notes(deleted=deleted)}
                for item in items:
                    mine = here.get(item.get("id")) if isinstance(item, dict) else None
                    if mine is None or item["id"] in acked or self.record["withheld"].get(mine.id) == mine.modified_at:
                        continue
                    # Taking the account's page is several writes: noted once this device's version is safe,
                    # so that a half-taken page isn't kept as another version of it.
                    half = store.connection.execute("SELECT value FROM metadata WHERE key=?", (TAKING + mine.id,)).fetchone()
                    if half and (half[0] == mine.modified_at or notes.local_etag(mine) == item.get("etag")):
                        pass
                    elif self._same(store, mine, item, names):
                        if not mine.deleted_at:
                            acked[mine.id] = {"etag": item["etag"], "sent": self._sent(store, mine, names),
                                              **notes._meta_fields(None, item.get("meta"))}
                            continue
                    else:
                        self._copy(store, mine, names)
                        copies += not mine.deleted_at
                    with store.connection:
                        store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                                                 (TAKING + mine.id, mine.modified_at))
                    store.drop_page_state(mine.id)
                    if self._take(store, item, mine, ink=False):
                        with store.connection:
                            store.connection.execute("DELETE FROM metadata WHERE key=?", (TAKING + mine.id,))
                    else:
                        self._waiting.add(mine.id)
            finally:
                store.close()
            return copies

        def _same(self, store, mine, item, names) -> bool:
            theirs = notes._details_digest(item)
            if mine.deleted_at and theirs is not None:      # its place among the others went when it was deleted
                ours = notes._details(store, mine) or {}
                return notes.local_etag(mine) == item.get("etag") and all(
                    (item["meta"].get(name) or None) == (ours.get(name) or None) for name in ("runs", "mark"))
            return notes.local_etag(mine) == item.get("etag") and (
                theirs is None or theirs == notes._details_digest(self._describe(store, mine, names)))

        def _copy(self, store, mine, names) -> None:
            """This device's version as a page of its own, with its icon and place; a deleted one stays deleted."""
            details = notes._details(store, mine)
            copy = _other_id(mine.id, notes._sent_hash(notes._item(mine, names, details)))
            made = next((note for deleted in (False, True) for note in store.list_notes(deleted=deleted) if note.id == copy), None)
            if made is not None and made.modified_at != mine.modified_at:
                return      # made by a pass that was cut off, and changed by the person since
            store.put_synced_note(copy, title=f"{mine.title or 'Untitled page'}{COPY}", body=mine.body, runs=mine.runs,
                                  folder_id=mine.folder_id, folder_name=names.get(mine.folder_id or "", ""),
                                  favorite=mine.favorite, created_at=mine.created_at, modified_at=mine.modified_at)
            if details is not None:
                self._apply_details(store, copy, details)
            if mine.deleted_at:
                store.soft_delete_note(copy)

        def _folders(self) -> None:
            from .notes_layout_sync import NotesLayoutSync, _known_fields
            reply = self.http.get_json(f"{self.address}/api/hub/sync/collections/notes-layout", token=self.token)
            layout = NotesLayoutSync(None)
            theirs = {key: _known_fields(item) for key, item in layout.validate(reply.get("items")).items()}
            store = notes.NotesStore(self.store_path)
            try:
                if store.connection.execute("SELECT 1 FROM metadata WHERE key='cloud-layout'").fetchone():
                    return
                mine = layout.snapshot(store)
                rows = dict(mine)
                for key, item in theirs.items():
                    if item["kind"] == "folder":
                        if key in mine and mine[key] != item:
                            copy = _other_id(key, json.dumps(mine[key], sort_keys=True))
                            rows[copy] = {**mine[key], "id": copy, "name": mine[key]["name"][:227] + COPY}
                        rows[key] = item
                order = theirs.get("root", {}).get("order", [])
                if order and mine["root"]["order"] and mine["root"]["order"] != order:
                    self.away["keep"]({"sidebar": mine["root"]["order"]})
                order = [*order, *(entry for entry in mine["root"]["order"] if entry not in order)]
                store._backup_before_v70_write()
                with store.connection:      # all of it or nothing
                    put = lambda key, value: store.connection.execute(
                        "INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)", (key, value))
                    for key, item in rows.items():
                        if item["kind"] != "folder" or mine.get(key) == item:
                            continue
                        store.connection.execute(
                            "INSERT INTO folders(id,name,favorite,sort_order,expanded) VALUES(?,?,?,?,1) ON CONFLICT(id) "
                            "DO UPDATE SET name=excluded.name,favorite=excluded.favorite,sort_order=excluded.sort_order",
                            (key, item["name"], int(item["favorite"]), item["order"]))
                        for prefix, value in (("folder-parent:", item["parent"]),
                                              ("mark:folder:", item["mark"] and json.dumps(item["mark"]))):
                            if value is None:
                                store.connection.execute("DELETE FROM metadata WHERE key=?", (prefix + key,))
                            else:
                                put(prefix + key, value)
                    put("sidebar-root-order", json.dumps(order))
                    put("cloud-layout", json.dumps(theirs))
            finally:
                store.close()

    return Adopting


# ------------------------------------------------------------------ lists

def first_list(collection, path, local, raw, *, reply, environment):
    """The list to go on from: (what the account has, what is here now). An entry that differs is the account's,
    followed by this device's under an id of its own."""
    from .connect_collections import holds_all
    theirs = [(str(item["uid"]), dict(item["data"])) for item in reply.get("items", [])]
    account, mine = dict(theirs), dict(local)
    common = [uid for uid, _data in theirs if uid in mine]
    differs = [uid for uid in common if not holds_all([(uid, account[uid])], [(uid, mine[uid])])]
    if differs or (collection.ordered and common != [uid for uid, _data in local if uid in account]):
        keep_here(environment, collection.name, [[uid, data] for uid, data in local])
    merged = theirs + [(uid, data) for uid, data in local if uid not in account]
    if collection.name != "leaf-books":
        merged += [(other, mine[uid]) for uid in differs
                   if (other := _other_id(uid, json.dumps(mine[uid], sort_keys=True))) not in {*account, *mine}]
    if not holds_all(merged, local, ordered=collection.ordered) and not collection.write(path, merged, raw):
        raise OSError("changed during sync, will retry")
    now = collection.read(path)
    return theirs, now or (merged, raw)


# ------------------------------------------------------------------ photos

def merge_photos(*, address: str, token: str, device_id: str, http, state: dict, scope: str, environment) -> str:
    """One round. ``photos`` is written by the last one: every photo here is in the account, and the account's are here."""
    from . import connect_photos as photos
    from .connect_library import _load, look
    root = photos.library_directory(environment)
    until = time.monotonic() + ROUND_SECONDS
    more = state.setdefault(f"{scope}|photos-more", {"sent": ""})
    cache = state.setdefault(f"{scope}|photo-hashes", {})
    listing = http.get_json(f"{address}/api/hub/sync/photos", token=token)["items"]
    theirs = {str(item["sha256"]): item for item in listing}
    taken = {sha: str(item["taken_at"]) for sha, item in theirs.items() if item.get("taken_at")}
    try:
        items, fresh = photos.scan(root, cache, taken, whole=True, until=until)
    except photos.StillReading:
        return f"photos: {len(cache)} read, more next round"
    if not items:
        raise photos.PhotoSyncError(f"No photo is in {root} now; its drive may not be connected. Nothing was sent.")
    cache = state[f"{scope}|photo-hashes"] = fresh
    withheld, unknown = withhold(state, scope, environment, fresh, theirs)      # what nobody knows came after the answer
    mine = {item["sha256"]: item for item in items if item["sha256"] not in withheld | unknown}
    local = {item["sha256"] for item in items}
    rest = [item for sha, item in theirs.items() if sha not in local]
    more["many"] = len(mine) + len(rest) > photos.MAX_MANIFEST_ITEMS
    if more["many"]:
        raise photos.PhotoSyncError(f"This device and the account have {len(mine) + len(rest)} photos together; "
                                    f"sync handles {photos.MAX_MANIFEST_ITEMS} for now. Nothing was sent.")
    sent, uploaded, downloaded = photos.manifest_mark([*mine, *(item["sha256"] for item in rest)]), 0, 0
    if more["sent"] != sent:
        more["sent"] = ""
        reply = http.post_json(f"{address}/api/hub/sync/photos/manifest", {"device_id": device_id, "items": [
            *mine.values(), *({name: item[name] for name in ("sha256", "name", "size", "mime", "taken_at")} for item in rest)]},
            token=token)
        paths = {entry[2]: path for path, entry in fresh.items()}
        for sha in reply.get("missing", []):
            if sha not in mine:
                continue
            if uploaded and time.monotonic() > until:
                return f"photos: {len(items)} in library, uploaded {uploaded}, more next round"
            http.put_file(f"{address}/api/hub/sync/photos/blob/{sha}", os.fspath(paths[sha]), mine[sha]["size"], token=token)
            uploaded += 1
        more["sent"] = sent
    size = 0
    for item in rest:
        if downloaded and (time.monotonic() > until or downloaded >= photos.MAX_DOWNLOADS_PER_ROUND
                           or size + int(item["size"]) > photos.MAX_DOWNLOAD_BYTES_PER_ROUND):
            break
        path = photos.fetch(item, root / photos.LIBRARY_FOLDER, address=address, token=token, http=http)
        stat = path.stat()
        cache[str(path)] = [stat.st_size, stat.st_mtime_ns, item["sha256"], item["mime"], str(item["taken_at"])]
        downloaded, size = downloaded + 1, size + stat.st_size
    if downloaded:
        look(_load(environment), environment)       # this account's, also when their drive goes before the next round
    if rest:        # looked at once more before it is finished
        return f"photos: {len(items)} in library, uploaded {uploaded}, downloaded {downloaded}, more next round"
    state[f"{scope}|photos"] = {
        "manifest": sent, "count": len(mine), "cache": cache, "library": photos.file_identity(root), "downloaded": sorted(local),
        "taken": {sha: when for sha, when in taken.items() if sha in mine}, "carry": [], "more": False}
    for name in ("photos-more", "photo-hashes", *(() if withheld else ("photos-withheld",))):
        state.pop(f"{scope}|{name}", None)
    return f"photos: {len(items)} in library, uploaded {uploaded}, all in the account" + (
        f" but {len(withheld)} added under another account" if withheld else "")


def withhold(state, scope, environment, files: dict[str, list], theirs=()) -> tuple[set[str], set[str]]:
    """Of ``files`` (a scan): the contents that aren't sent because another sign-in made them, and those nobody knows. The
    first are kept by what is in them, so that renaming one doesn't send it; editing one makes it this person's.
    What the account has by now (``theirs``) is its own."""
    from .connect_library import _load, look, photos_not_own
    key = f"{scope}|photos-withheld"
    others, unknown = photos_not_own(environment, files)
    others |= set(state.get(key, ()))
    if known := {path: entry for path, entry in files.items() if entry[2] in (others | unknown) and entry[2] in theirs}:
        look(_load(environment), environment, synced={"|photos": {"cache": known}})
    state[key] = sorted(others - set(theirs))
    return others - set(theirs), unknown - others - set(theirs)


def too_many(environment) -> bool:
    """Whether the merge of the photos stopped because both sides together are more than sync takes."""
    from .connect_sync import _load_state
    return any(record.get("many") for key, record in _load_state(environment).items() if key.endswith("|photos-more"))


def withheld_photos(environment) -> int:
    """How many photos are only here, kept back from the account this library syncs with."""
    from .connect_sync import _load_state, hub_url, load_identity
    identity = load_identity(environment)
    state = _load_state(environment) if identity else {}
    scope = f"{hub_url(identity.hub)}|{identity.device_id}" if identity else ""
    back = set(state.get(f"{scope}|photos-withheld", ()))
    return len(back & {entry[2] for entry in state.get(f"{scope}|photos", {}).get("cache", {}).values()}) if back else 0


# ------------------------------------------------------- contacts, events and tasks in Personal

def _differing(state, scope, kind, mine: dict[str, str], theirs: dict[str, str]) -> list[str]:
    record = state.get(f"{scope}|dav-withheld", {}).get(kind, {})
    # One kept back stays as it is; None: copied while the account couldn't be asked, it moves like the rest.
    return [uid for uid, now in mine.items() if uid in theirs and theirs[uid] != now
            and (record.get(uid, (None, None))[0] != now or record[uid][1] is None)]


def _nothing_to_split(state, scope, service: str, kind: str) -> bool:
    from .connect_library import returning
    return not (adopting(state, scope, service) or returning(state, scope, service)
                or state.get(f"{scope}|dav-withheld", {}).get(kind))


def _both_changed(state, scope, kind, mine: dict[str, str], read, first: bool) -> list[str]:
    """Those copied at a sign-out and changed since, here and in the account. ``read``: the account's contents.
    After another account was signed in here this device's isn't sent; what the account says word for word is its own."""
    from .connect_library import changed_here, returning
    record = state.get(f"{scope}|dav-withheld", {}).get(kind, {})
    if returning(state, scope, "contacts" if kind == "contacts" else "calendar"):
        new = [uid for uid, now in mine.items() if uid not in record or record[uid][0] != now]
        theirs = read() if new else {}
        for uid in new:
            if theirs.get(uid) == mine[uid]:
                state.setdefault(f"{scope}|dav-withheld", {}).setdefault(kind, {})[uid] = [mine[uid], True]
        return []
    here = {uid: record[uid][0] for uid in changed_here(state, scope, kind, mine)}
    theirs = read() if here else {}
    for uid in here if first else ():
        if theirs.get(uid) == mine[uid]:        # it got there after all
            state[f"{scope}|dav-withheld"][kind][uid] = [mine[uid], True]
    return [uid for uid, then in here.items() if theirs.get(uid) not in (None, then, mine[uid])]


def _of_its_own(state, scope, kind, uid: str, new: str) -> None:
    """The renamed one goes on as one changed here (connect_library.to_move)."""
    record = state.get(f"{scope}|dav-withheld", {}).get(kind, {})
    if uid in record:
        record[new] = record.pop(uid)


def _renamed(text: str, uid: str, new: str) -> str:
    return re.sub(rf"^UID([^:\r\n]*):{re.escape(uid)}[ \t]*(?=\r?$)", lambda found: f"UID{found[1]}:{new}", text, flags=re.MULTILINE)


def split_contacts(state, scope, record, password, client, contacts_api, book_flags) -> None:
    """A card in Personal that says something else than the account's card of the same id gets an id of its own: in a
    merge, and when it was changed on both sides while signed out."""
    if _nothing_to_split(state, scope, "contacts", "contacts"):
        return
    from .connect_contacts import _all_cards, _vcard
    texts = {card.get_property("id"): _vcard(contacts_api, card) for card in _all_cards(client)}
    mine = {uid: contents(text) for uid, text in texts.items()}
    read = lambda: {uid: contents(text) for uid, text in server_texts(
        "CARD", record["url"], record.get("username") or "", password).items()}
    for uid in (_differing(state, scope, "contacts", mine, read()) if adopting(state, scope, "contacts")
                else _both_changed(state, scope, "contacts", mine, read, not record.get("migrated"))):
        new = _other_id(uid, contents(texts[uid]))
        if new not in texts:
            client.add_contacts_sync([contacts_api.Contact.new_from_vcard_with_uid(_renamed(texts[uid], uid, new), new)],
                                     book_flags, None)
        client.remove_contacts_sync([uid], book_flags, None)
        _of_its_own(state, scope, "contacts", uid, new)


def split_items(state, scope, kind, record, password, local: str) -> None:
    """The same for events ("calendar") and tasks, a series with its exceptions."""
    if _nothing_to_split(state, scope, "calendar", kind):
        return
    from . import calendar_backend as backend
    from .connect_calendar import item_contents, only_components
    tasks = kind == "tasks"
    component = "VTODO" if tasks else "VEVENT"
    text = backend.export_ics(local, tasks=tasks)
    mine = item_contents(text, component)
    read = lambda: {uid: item_contents(found, component).get(uid) for uid, found in server_texts(
        component, record["url"], record.get("username") or "", password).items()}
    for uid in (_differing(state, scope, kind, mine, read()) if adopting(state, scope, "calendar")
                else _both_changed(state, scope, kind, mine, read, not record.get("migrated"))):
        new = _other_id(uid, mine[uid])
        if new not in mine:
            unfolded = re.sub(r"\r?\n[ \t]", "", only_components(text, component, {uid}))
            backend.import_ics(local, _renamed(unfolded, uid, new), tasks=tasks)
        (backend.delete_task if tasks else backend.delete_event)(local, uid)
        _of_its_own(state, scope, kind, uid, new)


# ------------------------------------------------------------------ music sign-ins

def keep_secret(auth: str, name: str, secret: str, code) -> None:
    """This device's sign-in of a music server, next to the account's in the keyring, never in a file."""
    from .connect_tide import keyring_lookup, keyring_store
    if keyring_lookup(f"{auth}:kept", code) != secret:
        keyring_store(f"{auth}:kept", f"Tide: {name} (from before syncing)", secret, code)
