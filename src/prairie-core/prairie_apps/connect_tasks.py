# SPDX-License-Identifier: Apache-2.0

"""Luma Connect tasks, over CalDAV, beside the Luma calendar.

Tasks sync the way the calendar does (connect_calendar.py): the source of
truth serves a CalDAV collection of to-dos (VTODO, RFC 4791 and RFC 5545), and
the device's calendar service (Evolution Data Server) is its client, keeping an
offline copy and sending every change the Tasks app makes. Any CalDAV client
with an app password sees the same list.

What this module adds is the setup:

1. make sure the account has a "Luma" task list (collection ``luma-tasks``),
2. add it to the device's task lists and make it the one new tasks go to,
3. once, move the tasks kept only on this device (Personal) into it — after
   writing a backup, and only once the server lists every one of them,
4. when the source of truth says the account changed, ask the calendar
   service to fetch now.

Tasks ride the Calendar service switch: they share its CalDAV account and its
change notices, and turning Calendar off copies the Luma tasks back into
Personal like the events (connect_services.disconnect_calendar).
"""

from __future__ import annotations

import time
from pathlib import Path

from . import connect_calendar
from .connect_library import back_home, changed_here, keep_back, moved, to_move
from .connect_sources import left_over, ready
from .connect_calendar import (CalendarSyncError, _backup, _event_uids, _source_password, _source_uid, moves,
                               copy_home, item_contents, login, only_components, stamped, server_event_uids, server_event_versions)

COLLECTION = "luma-tasks"
LOCAL_TASK_LIST = "system-task-list"
LABEL = "Luma task list"
MKCALENDAR = ('<?xml version="1.0" encoding="utf-8"?>'
              '<c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
              'xmlns:i="http://apple.com/ns/ical/"><d:set><d:prop>'
              '<d:displayname>Luma</d:displayname><i:calendar-color>#527FAE</i:calendar-color>'
              '<c:supported-calendar-component-set><c:comp name="VTODO"/></c:supported-calendar-component-set>'
              '</d:prop></d:set></c:mkcalendar>').encode()
CONFIRM_SECONDS = 45

__all__ = ["CalendarSyncError", "sync_tasks", "disconnect_tasks"]


def _list_uid(device_id: str) -> str:
    return _source_uid(device_id) + "-tasks"


def sync_tasks(*, address: str, token: str, http, state: dict, scope: str,
               environment: dict[str, str] | None, remote_changed: bool, data_directory: Path) -> str:
    from .calendar_backend import (
        CalendarUnavailable, create_calendar, delete_task, export_ics, import_ics,
        set_default_task_list, task_lists,
    )
    key = f"{scope}|tasks"
    record = dict(state.get(key, {}))
    try:
        lists, default = task_lists()
    except CalendarUnavailable as error:
        return f"tasks: calendar service unavailable ({error}), skipped"
    device_id = scope.rsplit("|", 1)[-1]
    uid = record.get("source_uid") or _list_uid(device_id)
    if uid not in lists or not record.get("url"):
        from .connect_dav import credential as dav_credential
        login = dav_credential(address=address, token=token, device_id=device_id, http=http,
                               legacy_password=lambda: _source_password(uid))
        username, password = login["username"], login["password"]
        url = connect_calendar.ensure_collection(login["home"], username, password, collection=COLLECTION,
                                                 create=MKCALENDAR, label=LABEL)
        if uid not in lists:
            create_calendar("Luma", kind="luma", url=url, user=username, password=password, uid=uid,
                            tone="blue", refresh_minutes=15, tasks=True)
        record.update({"source_uid": uid, "url": url, "username": username})
        if not default or default == LOCAL_TASK_LIST or left_over(default, uid):
            set_default_task_list(uid)
        state[key] = record
        lists, _default = task_lists()
        status = "tasks: Luma task list added"
    else:
        status = "tasks: connected"

    # Move what was only on this device, once, as the calendar does: never
    # without a backup and the server listing every moved task by UID.
    first = not record.get("migrated")
    if LOCAL_TASK_LIST in lists and (first or state.get(f"{scope}|dav-withheld", {}).get("tasks")):
        from .connect_adopt import split_items
        from .connect_dav import stored_password
        split_items(state, scope, "tasks", record, stored_password(device_id, address) or _source_password(uid) or "", LOCAL_TASK_LIST)
        text = export_ics(LOCAL_TASK_LIST, tasks=True)
        items = item_contents(text, "VTODO")
        uids = to_move(state, scope, "tasks", items, first)
        if uids:
            backup = _backup(data_directory / "calendar-backups", text, "personal-tasks")
            username = record.get("username") or ""
            from .connect_dav import stored_password
            password = stored_password(device_id, address) or _source_password(uid) or ""
            # A task the account already has in a newer version is not sent (connect_calendar.moves).
            versions = lambda: server_event_versions(record["url"], username, password, component="VTODO", label=LABEL)
            held = versions()
            stay, known = keep_back(state, scope, "tasks", {item: items[item] for item in uids}, held)
            text = stamped(text, "VTODO", changed_here(state, scope, "tasks", items) & held.keys() - stay - known)
            ordered, send = moves(text, held, "VTODO")
            uids, send = [task_uid for task_uid in ordered if task_uid in uids - stay], send & uids - stay - known
            if send:
                ready(uid, tasks=True)
                import_ics(uid, only_components(text, "VTODO", send), tasks=True)
            deadline = time.monotonic() + CONFIRM_SECONDS
            while True:
                held = versions()
                waiting = moves(text, held, "VTODO")[1] & send
                missing = [task_uid for task_uid in uids if task_uid not in held or task_uid in waiting]
                if not missing or time.monotonic() > deadline:
                    break
                time.sleep(2)
            if missing:
                status += (f", {len(uids) - len(missing)} of {len(uids)} task(s) from Personal "
                           f"confirmed by the Luma task list, waiting for the rest; they stay in "
                           f"Personal for now (backup: {backup})")
                record["sorted"] = True       # what stays here is written down; the rest only waits
                state[key] = record
                return status
            for task_uid in uids:
                delete_task(LOCAL_TASK_LIST, task_uid)
            moved(state, scope, "tasks", uids)
            status += f", moved {len(uids)} task(s) from Personal (backup kept)"
        record["migrated"] = True
        state[key] = record

    if remote_changed and uid in lists:
        try:
            from .calendar_backend import _client
            client, _source, _cal, _ical = _client(uid, timeout=10, tasks=True)
            client.refresh_sync(None)
            status += ", refreshed"
        except Exception as error:  # a refresh is an optimisation; the service syncs anyway
            status += f", refresh deferred ({getattr(error, 'message', error)})"
    state[key] = record
    return status


def disconnect_tasks(state: dict, scope: str, environment=None, save=lambda: None) -> str:
    """Copy the Luma task list into Personal on this device, then remove it here."""
    from .calendar_backend import CalendarUnavailable, remove_calendar, task_lists
    record = state.get(f"{scope}|tasks", {})
    try:
        lists, _default = task_lists()
    except CalendarUnavailable:
        return "calendar service unavailable; no tasks changed on this device"
    uid = record.get("source_uid")
    if not uid or uid not in lists:
        return "no Luma task list on this device"
    back_home(state, scope, "tasks")
    save()
    copied = copy_home(state, scope, "tasks", uid, LOCAL_TASK_LIST, lambda: server_event_versions(
        *login(record, scope, uid), component="VTODO", label=LABEL), environment) if LOCAL_TASK_LIST in lists else 0
    if copied is None:
        return "Personal did not accept the tasks; the Luma task list was kept"
    save()
    remove_calendar(uid)
    return f"copied {copied} task(s) into Personal and disconnected the Luma task list"
