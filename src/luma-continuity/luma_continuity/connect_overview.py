# SPDX-License-Identifier: Apache-2.0
"""What Luma Connect's Overview, device and account pages say, from org.projectluma.ConnectSync1(.Overview).

Pure functions from the service's JSON to the words and marks the pages show (Design Center
mockups/apps/connect, 27 Nov 2026), so every page is built from real answers only: device names and models
exactly as the account reports them, counts only when an engine counted them, nothing invented when a field is
missing. The GTK pages (application.py) render these; tests run them without a display.
"""
from __future__ import annotations

import time

from .i18n import _

KIND = {"desktop": "Computer", "laptop": "Computer", "tablet": "Tablet", "phone": "Phone", "tv": "TV", "handheld": "Handheld"}
CLASS_KIND = {"computer": "Computer", "handheld": "Handheld", "tv": "TV"}
NOUN = {"desktop": "computer", "laptop": "computer", "tablet": "tablet", "phone": "phone", "tv": "TV", "handheld": "device"}
ICON = {"desktop": "monitor", "laptop": "laptop", "tablet": "tablet", "phone": "smartphone", "tv": "tv", "handheld": "gamepad-2"}
ARCH = {"x86_64": "x86-64", "aarch64": "ARM", "arm64": "ARM", "armv7l": "ARM", "riscv64": "RISC-V"}
MARK = {"ok": "Synced", "wait": "Waiting", "bad": "Needs a look", "own": "Keeps its own", "soon": "Not syncing yet",
        "na": "Doesn’t apply", "paused": "Paused", "held": "Paused", "new": "Not synced yet", None: "Hasn’t said yet"}
LEGEND = (("ok", "Synced"), ("wait", "Waiting"), ("bad", "Needs a look"), ("own", "Keeps its own"), ("soon", "Not yet"))
ITEMS = {"notes": "notes", "photos": "photos", "contacts": "contacts", "calendar": "events", "clocks": "cities",
         "weather": "places", "books": "books", "music": "sources", "apps": "apps", "app_data": "apps"}
CATEGORY_ICON = {"clipboard": "clipboard", "apps": "package", "app_data": "app-window", "settings": "sliders-horizontal", "appearance": "palette",
                 "wallpaper": "image", "keyboard": "keyboard", "wifi": "wifi", "passwords": "key-round", "continue": "square-stack",
                 "tasks": "list-checks", "dock": "panel-bottom"}
ONLINE_SECONDS = 15 * 60
# What Connect Sync carries is end-to-end encrypted; what Luma's own apps send to the Hub another way isn't yet
# (prairie_apps/connect_services.py). Both are listed in this app, so both are said.
OPEN_LINE = ("Photos, notes, contacts, calendars and the other lists of Luma’s apps aren’t end-to-end encrypted yet: "
             "they are on Luma’s server, and Luma could read them.")


def open_line(photos_locked: bool = False) -> str:
    return OPEN_LINE.replace("Photos, notes,", "Notes,") if photos_locked else OPEN_LINE


def lock_line(count: int, photos_locked: bool = False) -> str:
    return (f"{count} {'device' if count == 1 else 'devices'} · only they can read your synced "
            f"{'photos, ' if photos_locked else ''}settings, app data and passwords")


def ago(at: int | float | None, now: float | None = None) -> str:
    if not at:
        return ""
    minutes = round(((now or time.time()) - at) / 60)
    if minutes < 2:
        return "now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 1440:
        return f"{round(minutes / 60)} h ago"
    return "yesterday" if minutes < 2880 else f"{round(minutes / 1440)} days ago"


def size(n: int | None) -> str:
    """1.5 GB, 520 MB: the mockup's units (binary, as Settings shows storage)."""
    n = n or 0
    if n >= 2 ** 30:
        return f"{n / 2 ** 30:.1f}".removesuffix(".0") + " GB"
    return f"{max(1, round(n / 2 ** 20))} MB" if n else "0 MB"


def kind(device: dict) -> str:
    return KIND.get(device.get("form") or "", CLASS_KIND.get(device.get("class", ""), "Computer"))


def icon(device: dict) -> str:
    form = device.get("form") or {"tv": "tv", "handheld": "phone"}.get(device.get("class", ""), "laptop")
    return ICON.get(form, "laptop")


def noun(device: dict) -> str:
    return NOUN.get(device.get("form") or "", {"tv": "TV", "handheld": "device"}.get(device.get("class", ""), "computer"))


def arch(device: dict) -> str | None:
    value = device.get("arch")
    return ARCH.get(value, value) if value else None


def online(device: dict, now: float | None = None) -> bool:
    if device.get("this_device") or device.get("online"):
        return True
    seen = device.get("last_seen")
    return bool(seen) and (now or time.time()) - seen < ONLINE_SECONDS


def seen(device: dict, now: float | None = None) -> str:
    if device.get("this_device"):
        return "This device"
    when = ago(device.get("last_seen"), now)
    return f"Seen {when}" if when else ""


def card(device: dict, now: float | None = None) -> dict:
    """A device card: name as reported, kind · arch, CPU, seen. Missing facts are left out, never guessed."""
    line = " · ".join(x for x in (kind(device), arch(device)) if x)
    return {"device": device["device"], "name": device["name"], "icon": icon(device), "kind": line,
            "model": device.get("model") or None, "cpu": device.get("cpu") or device.get("model") or None,
            "seen": seen(device, now), "online": online(device, now), "me": bool(device.get("this_device"))}


def device_header(device: dict, now: float | None = None) -> dict:
    os_info = device.get("os") or {}
    os_line = " ".join(x for x in (os_info.get("name"), os_info.get("version")) if x)
    first = " · ".join(x for x in (kind(device), device.get("model"), device.get("cpu"), arch(device)) if x)
    second = " · ".join(x for x in (os_line, "online" if device.get("this_device") else seen(device, now).lower()) if x)
    return {"name": device["name"], "icon": icon(device), "me": bool(device.get("this_device")), "lines": [first, second]}


def tv_device_line(device: dict, here: str = "this TV", now: float | None = None) -> str:
    """A device page's one line on a TV: kind · CPU · arch · seen (or "this TV" for the TV itself)."""
    when = here if device.get("this_device") else seen(device, now).lower()
    return " · ".join(x for x in (kind(device), device.get("cpu") or device.get("model"), arch(device), when) if x)


def issues(state: dict, categories: list[dict], devices: list[dict]) -> list[dict]:
    """Needs a look, most important first: plain words and one action each (k: bad | warn | wait)."""
    names = {d["device"]: d["name"] for d in devices}
    me = next((d for d in devices if d.get("this_device")), {})
    out = []
    attention = state.get("attention") or {}
    reason = attention.get("reason")
    if reason == "conflict":
        other = names.get(attention.get("from"), attention.get("from") or "another device")
        out.append({"k": "bad", "icon": "cloud-alert", "title": attention.get("detail") or "An app changed on two devices",
                    "detail": f"Changed on {other} and {me.get('name', 'this device')} before they synced. Both copies are kept.",
                    "action": "Show versions", "do": ("versions", attention.get("app"))})
    elif reason == "quota":
        out.append({"k": "bad", "icon": "cloud-alert", "title": "Your Luma storage is full",
                    "detail": attention.get("detail") or "New changes stay on this device until there’s room.",
                    "action": "Storage", "do": ("go", "account")})
    elif reason == "revoked":
        out.append({"k": "bad", "icon": "cloud-off", "title": "This device no longer syncs",
                    "detail": attention.get("detail") or "Everything on it stays.", "action": "Settings", "do": ("settings", None)})
    elif reason == "new_recovery_key":
        out.append({"k": "warn", "icon": "key-round", "title": "Write down your new recovery key",
                    "detail": attention.get("detail", ""), "action": "Show key…", "do": ("recovery", None)})
    elif reason:
        out.append({"k": "bad", "icon": "cloud-alert", "title": "Sync needs a look", "detail": attention.get("detail", ""),
                    "action": "Settings", "do": ("settings", None)})
    if (state.get("recovery") or {}).get("owed"):
        out.append({"k": "warn", "icon": "key-round", "title": _("Keep your recovery key"),
                    "detail": _("If you lose all your devices, it’s the only way back."), "action": _("Show Key…"), "do": ("key", None)})
    for row in categories:
        waiting = row.get("waiting_count")
        if waiting and row.get("enabled"):
            out.append({"k": "wait", "icon": "cloud-upload", "title": f"{row['name']}: {waiting} waiting",
                        "detail": "They sync when this device can reach Luma.", "action": "Sync now", "do": ("sync", None)})
    return out


def sync_on(state: dict | None) -> bool:
    """This device has the account's Sync (on or paused). False from signing in until Sync is turned on in Settings."""
    return bool((state or {}).get("member", True))


def hero(state: dict, progress: dict, issue_count: int, now: float | None = None, here: str = "this computer",
         services: list | None = None) -> dict:
    """What Sync does here. ``action``: (button, Settings page) when only the person can go on. ``services``: the account's
    own (notes, contacts, calendar, lists), which can be on without Sync: things that go out aren't "only on this device"."""
    synced = ago(state.get("last_sync"), now)
    if not sync_on(state) and (state.get("attention") or {}).get("reason") != "revoked":
        if state.get("join") == "compare":
            return {"icon": "key-round", "tone": "warn", "title": _("One step left"),
                    "line": _("Your other device approved. Compare the code here, then Sync starts."), "action": (_("Compare…"), "welcome")}
        if state.get("state") == "joining":
            return {"icon": "refresh-cw", "tone": "", "title": _("Waiting for approval"),
                    "line": _("Choose Approve on one of your other devices."), "action": (_("Show Code…"), "welcome")}
        return {"icon": "cloud-off", "tone": "", "title": _("Sync is off"),
                "line": _("Turn it on and your apps, settings and passwords follow you too.")
                if any(row.get("enabled") for row in services or [] if isinstance(row, dict))
                else _("Your things are only on this device."),
                "action": (_("Turn On"), "welcome")}
    if state.get("state") == "syncing" or progress.get("items"):
        left = (progress.get("bytes_total") or 0) - (progress.get("bytes_done") or 0)
        return {"icon": "refresh-cw", "tone": "spin", "title": "Syncing", "line": f"{size(left)} left" if left > 0 else "Bringing everything up to date"}
    if state.get("state") == "paused":
        return {"icon": "cloud-off", "tone": "", "title": "Paused", "line": state.get("detail") or "Sync is off on this device."}
    if issue_count:
        title = "1 thing needs a look" if issue_count == 1 else f"{issue_count} things need a look"
        return {"icon": "cloud-alert", "tone": "warn", "title": title,
                "line": "Everything else is up to date" + (f" · synced {synced}" if synced else "")}
    return {"icon": "cloud", "tone": "", "title": "Up to date", "line": f"Synced {synced}" if synced else ""}


KIND_NAMES = {"things": "Your things", "app_data": "App data", "app_sync": "Apps", "apps": "App list", "settings": "Settings",
              "continue": "Continue", "devices": "Devices"}


def storage_line(storage: dict) -> dict:
    """``apart``: photos have room of their own, so they aren't in the bar."""
    used, quota = storage.get("used") or 0, storage.get("quota") or 0
    return {"used": size(used), "quota": size(quota), "fraction": min(1.0, used / quota) if quota else 0.0,
            "kinds": [(KIND_NAMES.get(k["kind"], k["kind"]), size(k["bytes"]), k["bytes"] / quota if quota else 0)
                      for k in storage.get("kinds", [])],
            "apart": f"Photos {size(storage['photos'])}, counted separately" if storage.get("photos") else ""}


def category_line(row: dict, devices: list[dict], now: float | None = None) -> tuple[str, str]:
    """(words, tone) under a category on the Overview: its problem, else its last sync and count, and who keeps
    their own. tone: '' | wait | bad."""
    if row.get("problem"):
        held = row["problem"].get("reason") in {"owner-unknown", "other-account", "checking"}      # paused, nothing went wrong
        return row["problem"].get("detail") or "Needs a look", "wait" if held else "bad"
    if row["state"] == "soon":
        return "Not syncing yet", ""
    parts = []
    me = next((d for d in devices if d.get("this_device")), {})
    if row["state"] == "own":
        parts.append(f"This {noun(me)} keeps its own")
    elif row["state"] == "paused":
        parts.append("Paused on this device")
    elif row.get("last_success_at"):
        parts.append(f"Synced {ago(row['last_success_at'], now)}")
    elif row["state"] == "new":
        parts.append("Not synced yet")
    count, noun_ = row.get("item_count"), ITEMS.get(row["id"])
    if count and noun_:
        parts.append(f"{count:,} {noun_ if count != 1 else noun_.rstrip('s')}")
    if row.get("waiting_count"):
        parts.append(f"{row['waiting_count']} waiting")
    others = [d["name"] for d in devices if not d.get("this_device") and row["devices"].get(d["device"]) == "own"]
    parts += [f"{name} keeps its own" for name in others]
    tone = "wait" if row.get("waiting_count") else ""
    return " · ".join(parts), tone


def last_device_note(state: dict | None) -> str:
    """What signing out means for synced data when no other device has it; "" when one does, or Sync is off."""
    state = state or {}
    if not state.get("member") or state.get("devices") != 1:
        return ""
    recovery = state.get("recovery") or {}
    if "due" in recovery:           # luma-connect-sync that comes back by itself on the same computer
        return ("This is the only device that can open your synced data. Sign in here with the same account and Sync goes on. "
                "On any other device, you’ll need your recovery key.")
    return "This is the only device that can open your synced data. To open it again after you sign in, you’ll need your recovery key."


def groups(categories: list[dict]) -> list[tuple[str, list[dict]]]:
    out: list[tuple[str, list[dict]]] = []
    for row in categories:
        if not out or out[-1][0] != row["group_name"]:
            out.append((row["group_name"], []))
        out[-1][1].append(row)
    return out


def marks(row: dict, devices: list[dict]) -> list[str | None]:
    """One mark per device, in the device list's order."""
    return ["wait" if (mark := row["devices"].get(d["device"])) == "held" else mark for d in devices]


def device_rows(row: dict, device: dict, now: float | None = None) -> tuple[str | None, str] | None:
    """(mark, words) for a category on a device's page; None when it doesn't apply there."""
    mark = row["devices"].get(device["device"])
    if mark == "na":
        return None
    if mark == "ok":
        when = ago(row.get("last_success_at"), now) if device.get("this_device") else ago(device.get("last_seen"), now)
        return mark, f"Synced {when}" if when else "Synced"
    problem = row.get("problem") if device.get("this_device") else None        # it is this device's
    if mark in {"bad", "held", "wait"} and problem:
        return "wait" if mark == "held" else mark, problem.get("detail") or MARK[mark]
    if mark == "held":
        return "wait", MARK[mark]
    return mark, MARK.get(mark, MARK[None])


GROUP_PLURAL = {"computer": "computers", "phone": "phones", "tablet": "tablets", "tv": "TVs"}


def dock_switch(row: dict, devices: list[dict]) -> tuple[str, str]:
    """(title, words) for this device's dock switch: "Use the same dock as your other computers", and with whom."""
    title = row.get("label") or "Use the same dock as your other devices"
    me = next((d for d in devices if d.get("this_device")), {})
    if row["state"] == "own":
        return title, f"This {noun(me)} keeps its own dock"
    same = [d["name"] for d in devices if not d.get("this_device") and row["devices"].get(d["device"]) not in {"na", None}]
    if not same:
        return title, "Its apps, position and look follow your other devices of this kind"
    return title, "Same apps, position and look as " + (" and ".join([", ".join(same[:-1]), same[-1]]) if len(same) > 1 else same[0])


def dock_question(ask: dict) -> str:
    """The line over the bar while turning the dock switch back on: the docks differ, which one stays."""
    many = GROUP_PLURAL.get(ask.get("group", ""), "devices")
    return f"Your other {many} have a different dock"


def keep_own_label(device: dict) -> str:
    return f"Keep this {noun(device)}’s own"


def switchable(row: dict) -> bool:
    """This device's switch works for this row (prairie services through luma-connect-sync, the rest through
    ConnectSync1.SetCategory); not-yet rows show a switch that can't be moved."""
    return row["engine"] in {"prairie", "connect-sync", "connect1"} and row["state"] != "soon" and row["id"] != "continue"
