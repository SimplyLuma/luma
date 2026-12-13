# SPDX-License-Identifier: Apache-2.0

"""Luma Connect calendars, over CalDAV.

Calendar sync is not a Luma protocol. The source of truth serves CalDAV
(RFC 4791), and the device's own calendar service (Evolution Data Server) is
an ordinary CalDAV client of it: it keeps an offline copy, syncs with
sync-tokens and ETags, and sends every change the Calendar app makes. Phones,
Thunderbird, iOS and DAVx5 connect the same way with an app password.

What this module adds is only the setup a person should not have to do:

1. ask the source of truth for this device's calendar password,
2. make sure the account has a "Luma" calendar,
3. add it to the device's calendars and make it the one new events go to,
4. once, move the events kept only on this device into it — after writing a
   backup, and only once the server confirms it holds every one of them,
5. when the source of truth says the account changed, ask the calendar
   service to fetch now rather than at its next refresh.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .connect_library import changed_here, contents, copied, keep_back, keep_here, moved, to_move
from .connect_sources import left_over

COLLECTION = "luma"
LOCAL_CALENDAR = "system-calendar"
PROPFIND_DEPTH1 = (b'<?xml version="1.0" encoding="utf-8"?>'
                   b'<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>')
MKCALENDAR = ('<?xml version="1.0" encoding="utf-8"?>'
              '<c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
              'xmlns:i="http://apple.com/ns/ical/"><d:set><d:prop>'
              '<d:displayname>Luma</d:displayname><i:calendar-color>#527FAE</i:calendar-color>'
              '<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>'
              '</d:prop></d:set></c:mkcalendar>').encode()
CALENDAR_QUERY = (b'<?xml version="1.0" encoding="utf-8"?>'
                  b'<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                  b'<d:prop><d:getetag/><c:calendar-data/></d:prop>'
                  b'<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"/>'
                  b'</c:comp-filter></c:filter></c:calendar-query>')
# How long one pass waits for the server to list moved events.
CONFIRM_SECONDS = 45


class CalendarSyncError(RuntimeError):
    pass


def _dav(method: str, url: str, username: str, password: str, body: bytes | None = None,
         headers: dict[str, str] | None = None, timeout: float = 20.0) -> tuple[int, bytes]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    request = Request(url, data=body, method=method, headers={
        "Authorization": f"Basic {token}", "User-Agent": "ProjectLuma-Connect/1",
        "Content-Type": "application/xml; charset=utf-8", **(headers or {})})
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read() if error.fp else b""
    except (URLError, TimeoutError, OSError) as error:
        raise CalendarSyncError(f"The calendar server could not be reached ({getattr(error, 'reason', error)}).") from None


def ensure_collection(home: str, username: str, password: str, *, collection: str = COLLECTION,
                      create: bytes = MKCALENDAR, label: str = "Luma calendar") -> str:
    url = home.rstrip("/") + f"/{collection}/"
    status, _body = _dav("PROPFIND", url, username, password, PROPFIND_DEPTH1, {"Depth": "0"})
    if status == 207:
        return url
    if status == 404:
        status, _body = _dav("MKCALENDAR", url, username, password, create)
        if status in (201, 405):
            return url
    if status == 401:
        raise CalendarSyncError("The calendar server did not accept this device's password.")
    raise CalendarSyncError(f"The {label} could not be prepared (HTTP {status}).")


def component_versions(text: str, component: str = "VEVENT") -> dict[str, str]:
    """UID -> when it last changed (LAST-MODIFIED, else DTSTAMP, digits only), newest across a series."""
    versions: dict[str, str] = {}
    uid, stamp, inside = None, "", False
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == f"BEGIN:{component}":
            uid, stamp, inside = None, "", True
        elif line == f"END:{component}" and inside:
            if uid:
                versions[uid] = max(versions.get(uid, ""), stamp)
            inside = False
        elif inside and line.startswith("UID:"):
            uid = line[4:].strip()
        elif inside and line.split(":", 1)[0].split(";", 1)[0] in ("LAST-MODIFIED", "DTSTAMP"):
            value = re.sub(r"\D", "", line.split(":", 1)[-1])[:14]
            if line.startswith("LAST-MODIFIED") or not stamp:
                stamp = max(stamp, value) if line.startswith("DTSTAMP") else value
    return versions


def stamped(text: str, component: str, uids: set[str]) -> str:
    """The calendar text with these UIDs' components as changed now: they replace the account's (connect_library.changed_here)."""
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def put(found):
        block = re.sub(r"\r?\n[ \t]", "", found[0])
        uid = re.search(r"^UID:(.*?)\r?$", block, re.MULTILINE)
        if not uid or uid[1].strip() not in uids:
            return found[0]
        return re.sub(rf"^END:{component}", f"LAST-MODIFIED:{now}\r\nEND:{component}",
                      re.sub(r"^LAST-MODIFIED[^\r\n]*\r?\n", "", block, flags=re.MULTILINE), flags=re.MULTILINE)
    return re.sub(rf"^BEGIN:{component}\r?$.*?^END:{component}\r?$", put, text, flags=re.MULTILINE | re.DOTALL) if uids else text


def only_components(text: str, component: str, keep: set[str]) -> str:
    """The calendar text with only the given UIDs' components (time zones and the rest kept)."""
    out, block = [], None
    for line in text.splitlines():
        if line == f"BEGIN:{component}":
            block = [line]
            continue
        if block is not None:
            block.append(line)
            if line == f"END:{component}":
                found = re.search(r"^UID:(.*)$", re.sub(r"\n[ \t]", "", "\n".join(block)), re.MULTILINE)
                if found and found.group(1).strip() in keep:
                    out.extend(block)
                block = None
            continue
        out.append(line)
    return "\r\n".join(out) + "\r\n"


def item_contents(text: str, component: str = "VEVENT") -> dict[str, str]:
    """UID -> what the event or task says (connect_library.contents), a series with its exceptions."""
    blocks: dict[str, list[str]] = {}
    block = None
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == f"BEGIN:{component}":
            block = []
        elif block is not None and line == f"END:{component}":
            uid = next((entry[4:].strip() for entry in block if entry.startswith("UID:")), "")
            if uid:
                blocks.setdefault(uid, []).append(contents("\n".join(block)))
            block = None
        elif block is not None:
            block.append(line)
    return {uid: contents("\n".join(found)) for uid, found in blocks.items()}


def item_texts(text: str, component: str = "VEVENT") -> dict[str, str]:
    """UID -> a calendar of its own with that event or task, a series with its exceptions, and every time zone."""
    around, blocks, block = [], {}, None
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == f"BEGIN:{component}":
            block = []
        if block is None:
            around.append(line)
            continue
        block.append(line)
        if line == f"END:{component}":
            uid = next((entry[4:].strip() for entry in block if entry.startswith("UID:")), "")
            if uid:
                blocks.setdefault(uid, []).extend(block)
            block = None
    return {uid: "\r\n".join((*around[:-1], *found, *around[-1:])) + "\r\n" for uid, found in blocks.items()}


def copy_home(state: dict, scope: str, kind: str, uid: str, home: str, versions, environment=None) -> int | None:
    """Copy a Luma calendar or task list into Personal and note what each copy says. The number, or None when
    Personal doesn't hold every one of them: the source must stay then. Can be repeated."""
    from .calendar_backend import export_ics, import_ics
    component, tasks = ("VTODO", {"tasks": True}) if kind == "tasks" else ("VEVENT", {})
    text = export_ics(uid, **tasks)
    items = item_contents(text, component)
    if not items:
        return 0
    personal = export_ics(home, **tasks)
    here = item_contents(personal, component)
    if replaced := {item for item in items if here.get(item, items[item]) != items[item]}:
        keep_here(environment, f"personal-{kind}", only_components(personal, component, replaced))
    import_ics(home, text, **tasks)
    here = item_contents(export_ics(home, **tasks), component)
    if not items.keys() <= here.keys():
        return None
    from .connect_sources import behind, unsent
    late, changed = {}, unsent(kind, uid, environment)
    try:
        theirs = versions()
        if changed is not None:     # Evolution also gives up on a change the server refused, and says nothing
            changed |= moves(text, {item: version for item, version in theirs.items() if item in items}, component)[1] & theirs.keys()
        record = state[f"{scope}|{kind}"]
        late = behind(kind, record, login(record, scope, uid)[2], changed)
    except Exception:  # noqa: BLE001 - not reachable, or this registration isn't accepted any more
        theirs = None
    copied(state, scope, kind, {item: here[item] for item in items}, theirs, late, changed)
    return len(items)


def login(record: dict, scope: str, uid: str) -> tuple[str, str, str]:
    from .connect_dav import stored_password
    address, device_id = scope.rsplit("|", 1)
    return (record["url"], record.get("username") or "",
            stored_password(device_id, address) or _source_password(uid) or "")


def moves(text: str, held: dict[str, str], component: str = "VEVENT") -> tuple[list[str], set[str]]:
    """What a move from Personal sends: every UID the server lacks, and one it
    holds only when Personal's copy is newer. A copy the account already has
    (turning the service off copied the account's items into Personal) never
    replaces an edit made on another device. Returns (all UIDs, UIDs to send)."""
    local = component_versions(text, component)
    uids = _event_uids(text, component)
    return uids, {uid for uid in uids if uid not in held or (local.get(uid, "") > held[uid] and held[uid])}


def server_event_versions(url: str, username: str, password: str, *, component: str = "VEVENT",
                          label: str = "Luma calendar") -> dict[str, str]:
    """UID -> version of every event (or task) the server holds in the collection (RFC 4791 calendar-query)."""
    query = CALENDAR_QUERY.replace(b'name="VEVENT"', f'name="{component}"'.encode())
    status, body = _dav("REPORT", url, username, password, query, {"Depth": "1"})
    if status != 207:
        raise CalendarSyncError(f"The calendar server could not list the {label} (HTTP {status}).")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise CalendarSyncError(f"The calendar server sent an unreadable list of the {label}.") from None
    held: dict[str, str] = {}
    for data in root.iter("{urn:ietf:params:xml:ns:caldav}calendar-data"):
        for uid, version in component_versions(data.text or "", component).items():
            held[uid] = max(held.get(uid, ""), version)
        for uid in _event_uids(data.text or "", component):
            held.setdefault(uid, "")
    return held


def server_event_uids(url: str, username: str, password: str, *, component: str = "VEVENT",
                      label: str = "Luma calendar") -> set[str]:
    """The UID of every event (or task) the server holds in the collection (RFC 4791 calendar-query)."""
    query = CALENDAR_QUERY.replace(b'name="VEVENT"', f'name="{component}"'.encode())
    status, body = _dav("REPORT", url, username, password, query, {"Depth": "1"})
    if status != 207:
        raise CalendarSyncError(f"The calendar server could not list the {label} (HTTP {status}).")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise CalendarSyncError(f"The calendar server sent an unreadable list of the {label}.") from None
    held: set[str] = set()
    for data in root.iter("{urn:ietf:params:xml:ns:caldav}calendar-data"):
        held.update(_event_uids(data.text or "", component))
    return held


def _backup(directory: Path, text: str, prefix: str = "personal") -> Path:
    """Write Personal's events aside before moving them; reuse the last copy if unchanged."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    previous = sorted(directory.glob(f"{prefix}-*.ics"))
    if previous and previous[-1].read_bytes() == text.encode("utf-8"):
        return previous[-1]
    backup = directory / f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.ics"
    backup.write_bytes(text.encode("utf-8"))
    os.chmod(backup, 0o600)
    return backup


def _source_uid(device_id: str) -> str:
    return "luma-connect-" + re.sub(r"[^a-z0-9]", "", device_id.lower())[:12]


def _event_uids(text: str, component: str = "VEVENT") -> list[str]:
    uids, inside = [], False
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == f"BEGIN:{component}":
            inside = True
        elif line == f"END:{component}":
            inside = False
        elif inside and line.startswith("UID:"):
            uids.append(line[4:].strip())
    return list(dict.fromkeys(uids))


def _source_password(uid: str) -> str | None:
    from .calendar_backend import _registry
    try:
        stored = _registry().ref_source(uid)
        found = stored.lookup_password_sync(None) if stored is not None else None
    except Exception:
        return None
    return (found[1] if isinstance(found, tuple) else found) or None


def sync_calendar(*, address: str, token: str, http, state: dict, scope: str,
                  environment: dict[str, str] | None, remote_changed: bool, data_directory: Path) -> str:
    from .calendar_backend import (
        CalendarUnavailable, create_calendar, delete_event, export_ics, import_ics,
        list_sources, set_default_calendar,
    )
    key = f"{scope}|calendar"
    record = dict(state.get(key, {}))
    try:
        sources = {source.uid: source for source in list_sources()}
    except CalendarUnavailable as error:
        return f"calendar: calendar service unavailable ({error}), skipped"
    device_id = scope.rsplit("|", 1)[-1]
    uid = record.get("source_uid") or _source_uid(device_id)
    if uid not in sources or not record.get("url"):     # also added by a pass that ended before it could note it
        from .connect_dav import credential as dav_credential
        login = dav_credential(address=address, token=token, device_id=device_id, http=http,
                               legacy_password=lambda: _source_password(uid))
        username, password = login["username"], login["password"]
        url = ensure_collection(login["home"], username, password)
        if uid not in sources:
            create_calendar("Luma", kind="luma", url=url, user=username, password=password, uid=uid,
                            tone="blue", refresh_minutes=15)
        record.update({"source_uid": uid, "url": url, "username": username})
        default = next((source for source in sources.values() if source.is_default), None)
        if default is None or default.uid == LOCAL_CALENDAR or left_over(default.uid, uid):
            set_default_calendar(uid)
        state[key] = record
        sources = {source.uid: source for source in list_sources()}
        status = "calendar: Luma calendar added"
    else:
        status = "calendar: connected"

    # Move what was only on this device, once, and never without a backup and
    # the server's confirmation. Confirmation is by UID: the server must list
    # every moved event. Counting resources before and after cannot work once
    # an earlier pass got the events there after it had stopped waiting: the
    # count never grows again and the move would wait forever.
    # What stays in Personal, and what is only sent once it is changed again: connect_library.keep_back.
    first = not record.get("migrated")
    if LOCAL_CALENDAR in sources and (first or state.get(f"{scope}|dav-withheld", {}).get("calendar")):
        from .connect_adopt import split_items
        from .connect_dav import stored_password
        split_items(state, scope, "calendar", record, stored_password(device_id, address) or _source_password(uid) or "", LOCAL_CALENDAR)
        text = export_ics(LOCAL_CALENDAR)
        items = item_contents(text)
        uids = to_move(state, scope, "calendar", items, first)
        if uids:
            backup = _backup(data_directory / "calendar-backups", text)
            username = record.get("username") or ""
            from .connect_dav import stored_password
            password = stored_password(device_id, address) or _source_password(uid) or ""
            # Sent again on every pass until confirmed: an event already in the
            # Luma calendar is updated, not duplicated, so it holds Personal's
            # current version before Personal's copy is removed. One the
            # account already has in a newer version is not sent at all.
            held = server_event_versions(record["url"], username, password)
            stay, known = keep_back(state, scope, "calendar", {item: items[item] for item in uids}, held)
            text = stamped(text, "VEVENT", changed_here(state, scope, "calendar", items) & held.keys() - stay - known)
            ordered, send = moves(text, held)
            uids, send = [event_uid for event_uid in ordered if event_uid in uids - stay], send & uids - stay - known
            if send:
                from .connect_sources import ready
                ready(uid)
                import_ics(uid, only_components(text, "VEVENT", send))
            deadline = time.monotonic() + CONFIRM_SECONDS
            while True:
                held = server_event_versions(record["url"], username, password)
                missing = [event_uid for event_uid in uids if event_uid not in held
                           or (event_uid in send and moves(text, held)[1] & {event_uid})]
                if not missing or time.monotonic() > deadline:
                    break
                time.sleep(2)
            if missing:
                # Not a failure: nothing was lost, and the next pass tries
                # again. Failing here failed the whole sync on every pass.
                status += (f", {len(uids) - len(missing)} of {len(uids)} event(s) from Personal "
                           f"confirmed by the Luma calendar, waiting for the rest; they stay in "
                           f"Personal for now (backup: {backup})")
                record["sorted"] = True       # what stays here is written down; the rest only waits
                state[key] = record
                return status
            for event_uid in uids:
                delete_event(LOCAL_CALENDAR, event_uid)
            moved(state, scope, "calendar", uids)
            status += f", moved {len(uids)} event(s) from Personal (backup kept)"
        record["migrated"] = True
        state[key] = record

    if remote_changed and uid in sources:
        try:
            from .calendar_backend import _client
            client, _source, _cal, _ical = _client(uid, timeout=10)
            client.refresh_sync(None)
            status += ", refreshed"
        except Exception as error:  # a refresh is an optimisation; the service syncs anyway
            status += f", refresh deferred ({getattr(error, 'message', error)})"
    state[key] = record
    return status
