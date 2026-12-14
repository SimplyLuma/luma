# SPDX-License-Identifier: Apache-2.0

"""Address books, calendars and task lists that an earlier sign-in left on this device.

Each sign-in has sources of its own, made from its device id. One that stayed (a release whose sign-out kept the
address book, Evolution not running at the sign-out, the same account signed in over itself) is synced by nobody any
more and looks like the one in use: both are called "Luma".

None of them stays where new items go; a place the person chose does. And what is in them, ``take_in``, in every pass of a library that passed connect_library's check, after Personal was moved: what was put
into one of the same account goes to the account, and the source is removed once the account has it all. Another
account's stays as it is.

Evolution's cache tells what never reached the account: that is sent, under its own UID. If the account says something
else under that UID by now, both stay, this device's under a new one. An old copy of what the account has newer, or
says word for word under another UID, isn't sent. What the account had and no longer has was deleted there: it goes to
Personal and isn't sent, like every copy (connect_library.copied). So does what was added here when another account was
signed in since. Nothing is taken out of a source before that; cut off anywhere, the next pass starts again.
"""

from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import time
from types import SimpleNamespace

from .connect_library import account_fingerprint, contents, keep_back

PREFIX = "luma-connect-"
RECORDS = {"contacts": "contacts-dav", "calendar": "calendar", "tasks": "tasks"}
COMPONENTS = {"contacts": "CARD", "calendar": "VEVENT", "tasks": "VTODO"}
CONFIRM_SECONDS = 45
AT_ONCE = 0xffffffff


def left_over(uid: str | None, present: str | None) -> bool:
    return bool(uid) and uid.startswith(PREFIX) and uid != present


# ---------------------------------------------------------- the three kinds of source

def store(kind: str, present: str | None = None) -> SimpleNamespace:
    """uids, default, personal, choose(uid), owner(uid) -> (address, name), read(uid) -> {id: text}, add(uid, {id: text}),
    whole(uid) -> all of it as one file, remove(uid)."""
    if kind == "contacts":
        return _books(present)
    from . import calendar_backend as backend
    from .connect_calendar import LOCAL_CALENDAR, item_texts
    from .connect_tasks import LOCAL_TASK_LIST
    tasks = {"tasks": True} if kind == "tasks" else {}
    if tasks:
        uids, default = backend.task_lists()
    else:
        sources = backend.list_sources()
        uids, default = [source.uid for source in sources], next((source.uid for source in sources if source.is_default), "")

    def add(uid, texts):
        _writable(backend._client(uid, **tasks)[0])
        for text in texts.values():
            backend.import_ics(uid, text, **tasks)
    return SimpleNamespace(
        uids=uids, default=default, personal=LOCAL_TASK_LIST if tasks else LOCAL_CALENDAR,
        choose=backend.set_default_task_list if tasks else backend.set_default_calendar,
        owner=lambda uid: _owner(backend._registry().ref_source(uid)),
        read=lambda uid: item_texts(backend.export_ics(uid, **tasks), COMPONENTS[kind]), add=add,
        whole=lambda uid: backend.export_ics(uid, **tasks), remove=backend.remove_calendar)


def _books(present) -> SimpleNamespace:
    from . import connect_contacts as contacts
    data_server, book, api, _glib = contacts._modules()
    registry = data_server.SourceRegistry.new_sync(None)
    default = registry.ref_default_address_book()

    # What a left-over book holds is in Evolution's cache: not waiting for a server that may not accept it any more.
    client = lambda uid: (book.BookClient.connect_sync(registry.ref_source(uid), AT_ONCE, None) if left_over(uid, present)
                          else contacts._client(registry, uid, book))
    read = lambda uid: {card.get_property("id"): contacts._vcard(api, card) for card in contacts._all_cards(client(uid))}
    return SimpleNamespace(
        uids=[source.get_uid() for source in registry.list_sources(data_server.SOURCE_EXTENSION_ADDRESS_BOOK)],
        default=default.get_uid() if default is not None else "", personal=contacts.LOCAL_BOOK,
        choose=lambda uid: registry.set_default_address_book(registry.ref_source(uid)),
        owner=lambda uid: _owner(registry.ref_source(uid)),
        read=read, whole=lambda uid: "".join(text.rstrip("\r\n") + "\r\n" for text in read(uid).values()),
        add=lambda uid, texts: _writable(client(uid)).add_contacts_sync(
            [api.Contact.new_from_vcard_with_uid(text, item) for item, text in texts.items()], api.BookOperationFlags.NONE, None),
        remove=lambda uid: registry.ref_source(uid).remove_sync(None))


def _writable(client):
    """One that was just made takes nothing until the server answered once."""
    deadline = time.monotonic() + 15
    while client.is_readonly() and time.monotonic() < deadline:
        time.sleep(0.2)
    return client


def ready(uid: str, **tasks) -> None:
    """Waits for a calendar or task list that was just made."""
    try:
        from .calendar_backend import _client
        _writable(_client(uid, **tasks)[0])
    except Exception:  # noqa: BLE001 - what comes next says what is wrong
        pass


def _owner(source) -> tuple[str, str]:
    """The Hub and the account's name there, from the address the source was made with (connect_dav.credential)."""
    import gi
    gi.require_version("EDataServer", "1.2")
    from gi.repository import EDataServer
    uri = source.get_extension(EDataServer.SOURCE_EXTENSION_WEBDAV_BACKEND).dup_uri().to_string()
    address, _, path = uri.partition("/dav/")
    return address, path.split("/", 1)[0]


# ---------------------------------------------------------------- where new items go

def held(service: str, state: dict, scope: str) -> None:
    """The library isn't synced now: new items go to Personal rather than to a left-over source."""
    if os.environ.get("PRAIRIE_EDS_MODE") == "disabled":
        return
    for kind in {"contacts": ("contacts",), "calendar": ("calendar", "tasks")}.get(service, ()):
        try:
            here = store(kind)
            if left_over(here.default, state.get(f"{scope}|{RECORDS[kind]}", {}).get("source_uid")):
                here.choose(here.personal)
        except Exception:  # noqa: BLE001 - another program's service: the next pass looks again
            pass


# ------------------------------------------------------------- what is in a left-over one

def count(kind: str, account: str) -> int:
    """How many items Personal and what that account's earlier sign-ins left here hold."""
    here = store(kind)
    return len({item for uid in here.uids if uid == here.personal or left_over(uid, None) and _account(here.owner(uid)) == account
                for item in here.read(uid)})


def _account(owner: tuple[str, str]) -> str:
    return account_fingerprint(owner[0], {"dav_username": owner[1]}) if all(owner) else ""


def unsent(kind: str, uid: str, environment) -> set[str] | None:
    """The ids with a change that never went out, from Evolution's cache; None when that can't be read."""
    env = os.environ if environment is None else environment
    cache = Path(env.get("XDG_CACHE_HOME") or Path(env.get("HOME") or Path.home()) / ".cache")
    path = cache / "evolution" / {"contacts": "addressbook"}.get(kind, kind) / uid / "cache.db"
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as database:
            # An exception of a series is a row of its own: "uid\nrecurrence".
            return {str(row[0]).split("\n")[0] for row in database.execute(
                "SELECT ECacheUID FROM ECacheObjects WHERE ECacheState IS NOT 0")}
    except sqlite3.Error:
        return None


def behind(kind: str, record: dict, password: str, changed: set[str] | None) -> dict[str, str]:
    """{id: what the account says} for what was ``changed`` here and may not have reached it. None: any of it."""
    from .connect_recognise import server_texts
    if changed is not None and not changed:
        return {}
    return {item: _whole(kind, item, text) for item, text in server_texts(
        COMPONENTS[kind], record["url"], record.get("username") or "", password).items() if changed is None or item in changed}


def _later(kind: str, mine: str, theirs: str) -> bool:
    if kind == "contacts":
        from .connect_contacts import _newer, _rev
        return _newer(_rev(mine), _rev(theirs))
    from .connect_calendar import component_versions
    mine, theirs = (max(component_versions(text, COMPONENTS[kind]).values(), default="") for text in (mine, theirs))
    return bool(theirs) and mine > theirs


def says(kind: str, text: str) -> str:
    """What an item says, whatever its UID."""
    from .connect_adopt import _renamed
    text = re.sub(r"\r?\n[ \t]", "", text)
    uid = re.search(r"^UID[^:\r\n]*:([^\r\n]*)", text, re.MULTILINE)
    text = _renamed(text, uid[1].strip(), "any") if uid else text
    if kind == "contacts":
        return contents(text)
    from .connect_calendar import item_contents
    return item_contents(text, COMPONENTS[kind]).get("any", "")


def take_in(kind: str, libraries, data_directory: Path, save) -> str:
    """What the line of this pass says about the left-over sources of one kind, or ""."""
    state, scope = libraries.state, libraries.scope
    record = state.get(f"{scope}|{RECORDS[kind]}", {})
    if os.environ.get("PRAIRIE_EDS_MODE") == "disabled" or not record.get("source_uid"):
        return ""
    try:
        here = store(kind, record["source_uid"])
    except Exception:  # noqa: BLE001 - said by the sync before this
        return ""
    present, said = record["source_uid"], ""
    if left_over(here.default, present):
        here.choose(present)
    if not record.get("migrated"):
        return ""       # Personal is still being moved; the same items may be in both
    # The second: how this account is written since its Hub moved (Libraries._known).
    own = {libraries.account, _account((libraries.address, record.get("username") or ""))} - {""}
    for uid in [uid for uid in here.uids if left_over(uid, present) and _account(here.owner(uid)) in own]:
        said += f", {_take(kind, uid, present, here, libraries, record, data_directory, save)}"
    return said


def _take(kind, uid, present, here, libraries, record, data_directory, save) -> str:
    from .connect_adopt import _other_id, _renamed
    from .connect_dav import stored_password
    from .connect_recognise import server_texts
    state, scope = libraries.state, libraries.scope
    address, device = scope.rsplit("|", 1)
    ask = lambda: server_texts(COMPONENTS[kind], record["url"], record.get("username") or "", stored_password(device, address) or "")
    theirs = lambda: {item: says(kind, text) for item, text in ask().items()}
    texts = here.read(uid)
    mine = {item: says(kind, text) for item, text in texts.items()}
    changed, account = unsent(kind, uid, libraries.environment), ask()
    held = {item: says(kind, text) for item, text in account.items()}
    # Evolution also gives up on a change the server refused, and says nothing.
    changed = set(mine) if changed is None else changed | {
        item for item in texts if item in account and _later(kind, texts[item], account[item])}
    # What an earlier pass sent under its own UID and may have been changed in the account since.
    sent = record.get("sent", {}).get(uid, {})
    new_ = {item for item, now in mine.items() if now not in held.values()
             and not (item in held and (item not in changed or sent.get(item) == now))}
    # Whether a change made here is this account's: the rule for Personal.
    stay, known = keep_back(state, scope, kind, {item: _whole(kind, item, texts[item]) for item in new_ & changed}, held)
    send, keep = {}, {}
    for item in new_ - known:
        now = mine[item]
        if item not in changed or item in stay:
            keep[item] = item not in changed
        elif item not in held:
            send[item] = texts[item]
        elif (new := _other_id(item, now)) not in held:
            send[new] = _renamed(re.sub(r"\r?\n[ \t]", "", texts[item]), item, new)
    if texts:
        directory = data_directory / ("contacts-backups" if kind == "contacts" else "calendar-backups")
        _backup(directory, f"{uid}.{'vcf' if kind == 'contacts' else 'ics'}", here.whole(uid))
    if keep:
        _keep(kind, here, {item: texts[item] for item in keep}, keep, state, scope, save)
    if send:
        record.setdefault("sent", {})[uid] = {item: now for item, now in mine.items() if item in send}
    save()
    if send:
        there = here.read(present)
        if new := {item: text for item, text in send.items() if item not in there}:
            here.add(present, new)
        deadline = time.monotonic() + CONFIRM_SECONDS
        while waiting := send.keys() - theirs().keys():
            if time.monotonic() > deadline:
                return f"waiting for {len(waiting)} of {len(send)} from an earlier sign-in"
            time.sleep(2)
    if {item: says(kind, text) for item, text in here.read(uid).items()} != mine:
        return "an earlier sign-in's was changed meanwhile"
    here.remove(uid)
    for key, other in state.items():        # still says which registration it synced under (connect_library.py)
        if isinstance(other, dict) and key != f"{scope}|{RECORDS[kind]}" and other.get("source_uid") == uid:
            state[key] = {"removed": True}
    record.get("sent", {}).pop(uid, None)
    return f"{len(send)} from an earlier sign-in sent" + (f", {len(keep)} kept in Personal" if keep else "")


def _keep(kind, here, texts, had, state, scope, save) -> None:
    """Into Personal, and noted as not to be sent. ``had``: {id: whether the account had it}."""
    from .connect_adopt import _other_id, _renamed
    personal = {item: says(kind, text) for item, text in here.read(here.personal).items()}
    noted = state.setdefault(f"{scope}|dav-withheld", {}).setdefault(kind, {})
    names = {}
    for item, text in texts.items():
        now = says(kind, text)
        names[item] = item if personal.get(item, now) == now else _other_id(item, now)
    new = {name: texts[item] if name == item else _renamed(re.sub(r"\r?\n[ \t]", "", texts[item]), item, name)
           for item, name in names.items() if name not in personal}
    # Noted first: cut off in between, the next pass must not take them for the person's own.
    for item, name in names.items():
        noted.setdefault(name, [_whole(kind, name, new.get(name, texts[item])), had[item]])
    save()
    if new:
        here.add(here.personal, new)
    stored = here.read(here.personal)
    if not set(names.values()) <= stored.keys():
        raise OSError("Personal did not accept what an earlier sign-in left here; it stays where it is")
    for name in new:
        noted[name][0] = _whole(kind, name, stored[name])


def _whole(kind: str, uid: str, text: str) -> str:
    """As connect_library.to_move compares it."""
    if kind == "contacts":
        return contents(text)
    from .connect_calendar import item_contents
    return item_contents(text, COMPONENTS[kind]).get(uid, "")


def _backup(directory: Path, name: str, text: str) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = directory / f".{name}"
    temporary.write_bytes(text.encode("utf-8"))
    os.chmod(temporary, 0o600)
    os.replace(temporary, directory / name)
