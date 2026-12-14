# SPDX-License-Identifier: Apache-2.0
"""What Luma Connect says about each app's data, from org.projectluma.ConnectSync1.AppData.

Pure functions like connect_overview.py: every sentence comes from the service's status, reason and detail. A
detail that is missing makes the sentence shorter, never vaguer than what is known or more than it.
"""
from __future__ import annotations

import time

from .connect_overview import ago, size

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
STATUS = {"synced": "Synced", "syncing": "Syncing", "waiting": "Waiting",
          "held": "Keeps the data it has here", "problem": "Not syncing"}
DAY = 86400


def _days(at: float, now: float) -> int:
    """Calendar days between two moments, here."""
    a, b = (time.localtime(t) for t in (at, now))
    return round((time.mktime((*b[:3], 12, 0, 0, 0, 0, -1)) - time.mktime((*a[:3], 12, 0, 0, 0, 0, -1))) / DAY)


def date(at: float, now: float | None = None) -> str:
    """28 November; with its year when that isn't this one."""
    at_, now_ = time.localtime(at), time.localtime(now or time.time())
    return f"{at_.tm_mday} {MONTHS[at_.tm_mon - 1]}" + (f" {at_.tm_year}" if at_.tm_year != now_.tm_year else "")


def clock(at: float, hours24: bool = True) -> str:
    at_ = time.localtime(at)
    return f"{at_.tm_hour:02}:{at_.tm_min:02}" if hours24 else f"{at_.tm_hour % 12 or 12}:{at_.tm_min:02} {'PM' if at_.tm_hour >= 12 else 'AM'}"


def moment(at: float | None, now: float | None = None, hours24: bool = True) -> str:
    """Today, 14:05 · Yesterday, 14:05 · 10 December, 14:05."""
    if not at:
        return ""
    now = now or time.time()
    days = _days(at, now)
    return f"{'Today' if days == 0 else 'Yesterday' if days == 1 else date(at, now)}, {clock(at, hours24)}"


def last(at: float | None, now: float | None = None) -> str:
    """When, inside a sentence: 4 min ago, yesterday, 28 November. Never in the future (clocks differ)."""
    if not at:
        return ""
    now = now or time.time()
    days = _days(at, now)
    return "now" if at > now else ago(at, now) if days <= 0 else "yesterday" if days == 1 else date(at, now)


def both(names: list[str]) -> str:
    names = [n for n in names if n]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}" if names else ""


def wanted(row: dict) -> list[dict]:
    """The files the app waits for until a device that has them syncs: [{path, device, line}]."""
    found = (row.get("detail") or {}).get("wanted") or [] if row.get("reason") == "large-files" else []
    return [{"path": one["path"], "device": one.get("device") or "",
             "line": f"Waiting for {one['path'].rsplit('/', 1)[-1]}" + (f" from {one['device']}" if one.get("device") else "")} for one in found]


def give_up_body(one: dict) -> str:
    return f"{one['path'].rsplit('/', 1)[-1]} is taken out of this app’s data on every device. If {one['device'] or 'a device'} still has it, it isn’t put back."


def why(row: dict, here: str = "this device") -> str:
    """The reason alone, "" for one this Connect doesn't know. here: "this TV" on a TV."""
    reason, detail, name = row.get("reason") or "", row.get("detail") or {}, row.get("name") or "this app"
    device = detail.get("device") or ""
    if reason == "off":
        return f"Off on {here}"
    if reason == "app-open":
        return f"Waits until {name} is closed here"
    if reason == "other-source":
        return f"Comes from another source than on {device or 'your other devices'}, so it isn’t synced"
    if reason == "app-update":
        return f"Waits until {name} is updated here"
    if reason == "device-update":
        names = both(detail.get("devices") or [device])
        return f"Waits until Luma is updated on {names}" if names else "Waits until Luma is updated on another device"
    if reason in ("no-room", "no-room-here"):
        needed, free = detail.get("needed"), detail.get("free")
        return ("No room in your account" if reason == "no-room" else f"No room on {here}") + (f": {size(needed)} needed, {size(free)} free" if needed and free is not None else "")
    if reason == "unreadable":
        return "A folder of this app can’t be read"
    if reason == "older-device":
        names = detail.get("devices") or []
        if len(names) > 1:
            return f"{both(names)} have older versions of Luma. Their changes arrive here, but they get new ones only after their update."
        return f"{device or 'Another device'} has an older version of Luma. Its changes arrive here, but it gets new ones only after its update."
    if reason == "large-files":
        if found := wanted(row):
            return found[0]["line"] if len(found) == 1 else f"Waiting for {len(found)} files" + (f" from {both(devices)}" if (devices := sorted({one['device'] for one in found if one['device']})) else "")
        count = detail.get("count")
        files = "1 large file is" if count == 1 else f"{count} large files are" if count else "Large files are"
        return f"{files} only on {device}" if device else f"{files} not synced"
    if reason == "large-database":
        return f"Keeps its own data because a large database is {f'only on {device}' if device else 'not synced'}"
    if reason == "offline":
        return f"Waits until {here} is online"
    if reason == "failed":
        return "Couldn’t sync, trying again"
    if reason == "missing-folder":
        return "This app’s folder is missing here, nothing was changed"
    if reason == "clock":
        return f"{here[:1].upper()}{here[1:]}’s clock is wrong"
    return ""


def line(row: dict, now: float | None = None, here: str = "this device") -> tuple[str, str]:
    """(sentence, tone) under an app's name: how it is, or the reason alone. tone: '' | wait (it goes on by itself) |
    bad (it needs the person)."""
    status, since = row.get("status"), last(row.get("since"), now)
    if status == "synced":
        return f"Synced {since}" if since else "Synced", ""
    if status == "syncing":
        return "Syncing", ""
    return why(row, here) or (f"Off on {here}" if status == "off" else STATUS.get(status, "Not syncing")), {"problem": "bad", "waiting": "wait"}.get(status, "")


def before(row: dict, now: float | None = None) -> str:
    """On an app's own page, under the reason: when it last synced."""
    since = last(row.get("since"), now)
    return f"Last synced {since}" if since and row.get("status") not in ("synced", "syncing") else ""


def under(row: dict, now: float | None = None) -> str:
    """The second line of an app's own page: when it last synced, and the folder that can't be read."""
    path = (row.get("detail") or {}).get("path", "") if row.get("reason") == "unreadable" else ""
    return " · ".join(part for part in (path, before(row, now)) if part)


def notice(row: dict, now: float | None = None) -> dict | None:
    """The notice an app has for this device: {id, kind, title, body}. The service says the same when the app opens
    (luma_connect_sync/app_notices.py)."""
    found, name = row.get("notice"), row.get("name") or ""
    if not found:
        return None
    if found.get("kind") == "both-open":
        names = found.get("devices") or []
        where = f"both {both(names)}" if len(names) == 2 else both(names) or "two devices"
        return {"id": found["id"], "kind": "both-open", "title": f"{name} is open on {where}.", "body": ""}
    if found.get("kind") != "replaced":
        return None
    at = found.get("time")
    days = _days(at, now or time.time()) if at else None
    when = "" if at is None else " from earlier today" if days <= 0 else " from yesterday" if days == 1 else f" from {date(at, now)}"
    return {"id": found["id"], "kind": "replaced", "title": f"{name} now matches {found.get('device') or 'your other device'}",
            "body": f"This device’s version{when} is kept."}


def version(row: dict, me: str = "", now: float | None = None, hours24: bool = True) -> dict:
    parts = [moment(row.get("time"), now, hours24), size(row["size"]) if row.get("size") else "",
             {"settings": "Settings only", "emptied": "No files"}.get(row.get("part") or "", ""), "On this device only" if row.get("here") else "",
             f"Kept until {date(row['until'], row['until'])}" if row.get("until") else ""]
    return {"id": row["id"], "title": row.get("device") or "Unknown device", "line": " · ".join(p for p in parts if p),
            "me": bool(me) and row.get("device") == me}


def empty_body(name: str) -> str:
    return f"This version has no files. {name} will be empty on every device. What it has now is kept as another version."


def delete_body(row: dict, now: float | None = None) -> str:
    device, at = row.get("device"), row.get("time")
    which = "This version" if not device else f"The version from {device}" + (f", {date(at, now)}," if at else "")
    only = row.get("only") or 0
    lost = f" This is the only copy of {only} large file{'s' if only > 1 else ''}." if only else ""
    return f"{which} is deleted{'' if row.get('here') else ' on every device'}.{lost} This can’t be undone."


def only_on(device: dict, now: float | None = None) -> str:
    seen = device.get("last_seen")
    name = f"Only on {device['name']}"
    if not seen:
        return name
    days = _days(seen, now or time.time())
    return f"{name}, last seen {'today' if days <= 0 else 'yesterday' if days == 1 else date(seen, now)}"


def names(device: dict) -> str:
    found = [a.get("name") or a.get("app") for a in device.get("apps") or []]
    return both(found if len(found) <= 4 else [*found[:3], f"{len(found) - 3} more"])


def ordered(apps: list[dict]) -> list[dict]:
    """By name, whatever their state: a change never moves a row."""
    return sorted(apps, key=lambda r: ((r.get("name") or r["app"]).casefold(), r["app"]))


def problems(apps: list[dict]) -> list[dict]:
    return [r for r in ordered(apps) if r.get("status") == "problem"]


def issue(apps: list[dict], now: float | None = None, here: str = "this device") -> dict | None:
    """One line for the Overview's Needs a look, however many apps it is about."""
    found = problems(apps)
    if not found:
        return None
    if len(found) == 1:
        return {"k": "bad", "icon": "cloud-alert", "title": f"{found[0]['name']} isn’t syncing", "detail": line(found[0], now, here)[0],
                "action": "Show", "do": ("go", f"app:{found[0]['app']}")}
    return {"k": "bad", "icon": "cloud-alert", "title": f"{len(found)} apps aren’t syncing", "detail": both([r["name"] for r in found]) if len(found) < 5 else "",
            "action": "Show", "do": ("go", "apps")}


ERRORS = {"AppRunning": "Close {name} first.", "NoVersion": "That version isn’t kept any more.", "UnknownApp": "{name} isn’t on this device.",
          "SignedOut": "Sign in to Luma Connect first.", "Offline": "This device is offline."}


def problem(remote: str | None, text: str, name: str) -> str:
    """A refusal in words: the service's error name, its own sentence for NoRoom, else that it didn't work."""
    code = (remote or "").rsplit(".", 1)[-1]
    if code in ERRORS:
        return ERRORS[code].format(name=name)
    if code == "NoRoom":
        return text or "There’s no room in your account."
    return "That didn’t work. Try again in a moment."
