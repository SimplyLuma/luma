# SPDX-License-Identifier: Apache-2.0

"""A library whose account can't be told, compared with the account signed in now.

Only one case is certain enough to go without asking: everything of the service on this device is in the account
already, the same in every field that is sent. Then nothing here can reach the account that it doesn't have, whoever
used the device before, and the library is the account's. What earlier sign-ins acknowledged is discarded (versions,
deletions and edits that never went out, marks) and the items compared become what both sides last agreed on: one
that goes from the account afterwards is deleted there, one changed here afterwards is this account's change.

One item the account lacks or has otherwise, or a store that can't be read: nothing is changed, and the library stays
held (``recognised`` is False). An account that can't be reached raises: the next pass tries again.

Not counted: pages in Recently Deleted that the account doesn't have (never sent, unless the person signed in now takes one out
of there), the clock this device's own city gave it, and an address book that is only a copy of this account's (connect_empty). A page in Recently Deleted that the account still has, the same, comes back from there.
Music isn't compared: its sign-ins can't be without opening every one.
"""

from __future__ import annotations

import json
import os
import re
import time

# The check comes before every service: it reads photos this long in one pass, and goes on in the next.
READING_SECONDS = 5.0
COMPARED = frozenset({"notes", "contacts", "calendar", "world-clocks", "weather-places", "leaf-books",
                      "photos", "messages", "calls"})


class _Different(Exception):
    pass


class _NotOffered(Exception):
    """The Hub has no such list, or this device's switch is off there."""


def recognised(libraries, service: str) -> bool:
    """Whether the library was found to be this account's, and everything but the owner is written down. Looked at
    once per sign-in: a difference stays one until the person answers."""
    from .connect_sync import ConnectError
    entry = libraries.data["libraries"][service]
    registration = libraries.data["signed_in"]["registration"]
    if service not in COMPARED or entry.get("different") == registration:
        return False
    compare = {"notes": _notes, "contacts": _contacts, "calendar": _calendar, "photos": _photos,
               "messages": _log, "calls": _log}.get(service, _lists)
    try:
        found = compare(libraries, service)
    except ConnectError:
        raise
    except _Different:
        entry["different"] = registration
        return False
    except Exception:  # noqa: BLE001 - not readable here, or not offered there: not known
        return False
    entry.pop("different", None)
    libraries.start_over(service, found)
    return True


def _get(libraries, path: str) -> dict:
    from .connect_sync import ConnectError, HubResponseError
    try:
        reply = libraries.http.get_json(f"{libraries.address}/api/hub/sync/{path}", token=libraries.identity.token)
    except HubResponseError as error:
        if error.status == 429 or error.status >= 500:
            raise
        raise _NotOffered(str(error)) from None
    if not isinstance(reply, dict) or not isinstance(reply.get("items"), list):
        raise ConnectError("The account's list could not be read.")
    return reply


def _need(condition) -> None:
    if not condition:
        raise _Different()


def _in_order(mine: list, theirs: list) -> bool:
    """What both lists have stands in the same order in both."""
    common = set(mine) & set(theirs)
    return [entry for entry in mine if entry in common] == [entry for entry in theirs if entry in common]


# ------------------------------------------------------------------ notes

def _notes(libraries, _service) -> dict:
    from . import connect_notes as notes
    from .connect_sync import notes_store_path
    from .notes_layout_sync import NotesLayoutSync, _known_fields
    path = notes_store_path(libraries.environment)
    if not path.stat().st_size:
        raise OSError("cut short")
    sync = notes.NotesDeltaSync(address=libraries.address, token=libraries.identity.token, device_id=libraries.identity.device_id,
                                http=libraries.http, state={}, scope=libraries.scope, store_path=path, observed_at=0)
    if not sync.supported():
        raise _NotOffered("notes")
    theirs = {item["id"]: item for item in _get(libraries, "notes")["items"] if not item.get("deleted")}
    folders = sync.state[f"{libraries.scope}|capabilities"]["notes_layout"] >= 2
    layout = _get(libraries, "collections/notes-layout")["items"] if folders else []
    layout = {key: _known_fields(item) for key, item in NotesLayoutSync.validate(layout).items()}
    store = notes.NotesStore(path)
    try:
        names = {folder.id: folder.name for folder in store.list_folders()}
        _need(folders or not names)     # a Hub without the list of folders can't say
        acknowledged, undeleted = {}, []
        for note in store.list_notes():
            item = theirs.get(note.id)
            details = notes._details(store, note)
            _need(item and notes.local_etag(note) == item.get("etag")
                  and notes._details_digest({"meta": details}) == notes._details_digest(item))
            acknowledged[note.id] = {"etag": item["etag"], "sent": sync._sent(store, note, names),
                                     **notes._meta_fields(None, item.get("meta"))}
        deleted = store.list_notes(deleted=True)
        for note in deleted:
            if item := theirs.get(note.id):
                details, meta = notes._details(store, note) or {}, item.get("meta") or {}
                # Its place among the others went when it was deleted.
                _need(notes.local_etag(note) == item.get("etag")
                      and all((meta.get(name) or None) == (details.get(name) or None) for name in ("runs", "mark")))
                undeleted.append(note.id)
        mine = NotesLayoutSync.snapshot(store) if folders else {}
        for key, item in mine.items():
            if item["kind"] == "root":
                _need(not item["order"] or key in layout and _in_order(item["order"], layout[key]["order"]))
            else:
                _need(layout.get(key) == item)
        with store.connection:
            # Of documents and folders at another sign-in. Only what is here: a folder the account has besides is new.
            store.connection.execute("DELETE FROM note_crdt")
            store.connection.execute("DELETE FROM metadata WHERE key IN ('cloud-layout','cloud-layout-apart')")
            if folders:
                store.connection.execute("INSERT INTO metadata(key,value) VALUES('cloud-layout',?)", (json.dumps(mine),))
            for note in undeleted:
                store.connection.execute("DELETE FROM notes WHERE id=?", (note,))
    finally:
        store.close()
    return {"notes-delta": {"store": str(path), "notes": acknowledged, "bootstrapped": True}}


# ------------------------------------------------------- contacts, events and tasks

def _elsewhere(libraries, *suffixes: str) -> None:
    """An earlier registration's calendar or address book that is still live here goes first (disconnect_earlier)."""
    for key, record in libraries.state.items():
        scope, _, suffix = key.rpartition("|")
        if suffix in suffixes and scope != libraries.scope and isinstance(record, dict) and record.get("source_uid"):
            raise OSError("still connected to an earlier sign-in")


def _login(libraries) -> dict:
    from .connect_dav import DavError, credential
    from .connect_sync import ConnectError
    try:
        return credential(address=libraries.address, token=libraries.identity.token, device_id=libraries.identity.device_id,
                          http=libraries.http)
    except DavError as error:
        raise ConnectError(str(error)) from None


def _all_there(libraries, login, collection: str, component: str, stores: list[dict], contents) -> dict:
    """``stores``: {uid: contents} of every place on this device, Personal first. What Personal's record starts with:
    copies of what the account has (connect_library.copied)."""
    from .connect_sync import ConnectError
    try:
        texts = server_texts(component, f"{login['home'].rstrip('/')}/{collection}/", login["username"], login["password"])
    except OSError as error:
        raise ConnectError(str(error)) from None
    theirs = {uid: contents(uid, text) for uid, text in texts.items()}
    for items in stores:
        _need(all(theirs.get(uid) == now for uid, now in items.items()))
    return {uid: [now, True] for uid, now in stores[0].items()}


def _contacts(libraries, _service) -> dict:
    from . import connect_contacts as book
    from .connect_library import contents
    _elsewhere(libraries, "contacts-dav")
    data_server, api, contacts_api, _glib = book._modules()
    registry = data_server.SourceRegistry.new_sync(None)
    own = book.source_uid(libraries.identity.device_id)
    uids = [source.get_uid() for source in registry.list_sources(data_server.SOURCE_EXTENSION_ADDRESS_BOOK)]
    from .connect_empty import own_copy
    read = lambda uid: {card.get_property("id"): contents(book._vcard(contacts_api, card))
                        for card in book._all_cards(book._client(registry, uid, api))}
    stores = [read(uid) for uid in (book.LOCAL_BOOK, *(uid for uid in uids if uid.startswith("luma-connect-") and uid != own
                                                 and not own_copy(libraries, uid)))]
    return {"dav-withheld": {"contacts": _all_there(libraries, _login(libraries), book.COLLECTION, "CARD", stores,
                                                    lambda _uid, text: contents(text))}}


def _calendar(libraries, _service) -> dict:
    from . import connect_calendar as calendar, connect_tasks as tasks
    from .calendar_backend import export_ics, list_sources, task_lists
    _elsewhere(libraries, "calendar", "tasks")
    device, login, found = libraries.identity.device_id, None, {}
    for kind, component, home, own, uids, how, collection in (
            ("calendar", "VEVENT", calendar.LOCAL_CALENDAR, calendar._source_uid(device),
             [source.uid for source in list_sources()], {}, calendar.COLLECTION),
            ("tasks", "VTODO", tasks.LOCAL_TASK_LIST, tasks._list_uid(device), list(task_lists()[0]), {"tasks": True},
             tasks.COLLECTION)):
        stores = [calendar.item_contents(export_ics(uid, **how), component) for uid in
                  (home, *(uid for uid in uids if uid.startswith("luma-connect-") and uid != own))]
        login = login or _login(libraries)
        found[kind] = _all_there(libraries, login, collection, component, stores,
                                 lambda uid, text, component=component: calendar.item_contents(text, component).get(uid))
    return {"dav-withheld": found}


def server_texts(component: str, url: str, username: str, password: str) -> dict[str, str]:
    """UID -> the whole card, event or task the server holds; none when the account has no such collection yet."""
    from xml.etree import ElementTree
    from . import connect_calendar, connect_contacts
    from .connect_dav import DavError, request
    if component == "CARD":
        query = re.sub(rb"<card:address-data>.*</card:address-data>", b"<card:address-data/>", connect_contacts.CARD_QUERY)
        tag = "{urn:ietf:params:xml:ns:carddav}address-data"
    else:
        query = connect_calendar.CALENDAR_QUERY.replace(b'name="VEVENT"', f'name="{component}"'.encode())
        tag = "{urn:ietf:params:xml:ns:caldav}calendar-data"
    try:
        status, body = request("REPORT", url, username, password, query, {"Depth": "1"})
        if status == 404:
            return {}
        if status != 207:
            raise DavError(f"HTTP {status}")
        root = ElementTree.fromstring(body)
    except (DavError, ElementTree.ParseError) as error:
        raise OSError(f"the account's items could not be read ({error})") from None
    found = {}
    for data in root.iter(tag):
        text = re.sub(r"\r?\n[ \t]", "", data.text or "")
        uid = re.search(r"^UID[^:\r\n]*:([^\r\n]*)", text, re.MULTILINE)
        if uid:
            found[uid[1].strip()] = data.text
    return found


# ------------------------------------------------------------------ lists

def _lists(libraries, service: str) -> dict:
    from .clock_backend import zone_city
    from .connect_collections import active_collections, holds_all
    from .connect_guard import file_identity
    from .connect_services import SERVICE_OF
    found = {}
    for collection in active_collections(libraries.environment):
        if SERVICE_OF.get(collection.name, collection.name) != service:
            continue
        path = collection.path(libraries.environment)
        local = collection.read(path)
        if not path.is_file() or local is None:
            raise OSError("no list here")
        reply = _get(libraries, f"collections/{collection.name}")
        theirs = {str(item["uid"]): dict(item["data"]) for item in reply["items"]}
        agreed = []
        for uid, data in local[0]:
            if uid not in theirs and len(local[0]) == 1 and collection.name == "world-clocks" and data["label"] == zone_city(data["zone"]):
                agreed.append([uid, data])      # Clock put it there by itself; the account's list replaces it
                continue
            _need(uid in theirs and holds_all([(uid, theirs[uid])], [(uid, data)]))
            agreed.append([uid, theirs[uid]])
        _need(not collection.ordered or _in_order([uid for uid, _data in local[0]], list(theirs)))
        record = {"revision": int(reply.get("revision", 0)), "items": agreed, "path": str(path)}
        if collection.stable_file:
            record["file"] = file_identity(path)
        found[f"collection|{collection.name}"] = record
    return found


# ------------------------------------------------------------------ photos

def _photos(libraries, _service) -> dict:
    """By what is in the files. An empty folder isn't compared: it looks like one whose drive isn't mounted."""
    from .connect_guard import file_identity
    from .connect_library import CHECKING
    from .connect_photos import MAX_PHOTO_BYTES, StillReading, library_directory, photos_here, scan, sniff
    from .connect_sync import ConnectError
    root = library_directory(libraries.environment)
    paths = photos_here(root)
    if not paths or not all(os.access(path, os.R_OK) for path in paths):
        raise OSError("nothing to compare")
    listing = {str(item.get("sha256")): item for item in _get(libraries, "photos")["items"]}
    kept = f"{libraries.scope}|photo-hashes"        # so that a large library is read once
    known = dict(libraries.state.get(kept, {}))
    for key, record in libraries.state.items():
        if key.endswith("|photos") and isinstance(record, dict):
            known.update(record.get("cache", {}))
    sizes = {item.get("size") for item in listing.values()}
    for path in paths:      # most differences show without reading a photo
        size = path.stat(follow_symlinks=False).st_size
        if 0 < size <= MAX_PHOTO_BYTES and size not in sizes and str(path) not in known and path.exists():
            with path.open("rb") as stream:
                _need(sniff(stream.read(64)) is None)
    try:
        items, cache = scan(root, known, whole=True, until=time.monotonic() + READING_SECONDS)
    except StillReading as still:
        libraries.state[kept] = known
        error = ConnectError(str(still))
        error.held_reason = CHECKING
        raise error from None
    if not items:
        raise OSError("nothing to compare")
    libraries.state[kept] = cache
    _need(all(item["sha256"] in listing for item in items))
    del libraries.state[kept]
    return {"photos": {"cache": cache, "library": file_identity(root),
                       "taken": {item["sha256"]: listing[item["sha256"]]["taken_at"] for item in items
                                 if listing[item["sha256"]].get("taken_at")}}}


# ------------------------------------------------------- messages and calls

def _log(libraries, service: str) -> dict:
    """Against the account's whole log, every device's: the ids are this device's own and stay through a sign-out."""
    from .connect_messages import MAX_BATCH, _store
    from .connect_sync import ConnectError
    path, load = _store(service, libraries.environment)
    if not path.is_file():
        raise OSError("no history here")
    mine, theirs, after = load(path), {}, 0
    while mine:
        reply = _get(libraries, f"{service}?after={after}&limit={MAX_BATCH}")
        theirs.update((item["id"], item) for item in reply["items"])
        if not reply.get("more"):
            break
        if int(reply.get("cursor", after)) <= after:
            raise ConnectError(f"The account's {service} could not be read to the end.")
        after = int(reply["cursor"])
    _need(all(uid in theirs and all((theirs[uid].get(name) or None) == (value or None) for name, value in item.items())
              for uid, item in mine.items()))
    return {}       # what is sent again is what the account has, now under this sign-in
