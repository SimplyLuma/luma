# SPDX-License-Identifier: Apache-2.0

"""One notification when something stops syncing because of whose it is, from the pass that stops it.

It names the things the row under Needs a look in Luma Connect names (luma_continuity/connect_view.py, held_rows),
shorter, and clicking it opens Luma Connect. Each signed-in account is told once per reason:
``told`` in libraries.json, {account: [reason]}, is kept through restarts and sign-outs, and is only
written when the notification was taken by whoever shows notifications here.
"""

from __future__ import annotations

from .connect_library import OTHER, OWNER_UNKNOWN, held_row

CONNECT = "org.projectluma.Connect"
KINDS = {
    "notes": ("note", "notes"), "contacts": ("contact", "contacts"), "calendar": ("calendar", "calendars"),
    "photos": ("photo", "photos"), "world-clocks": ("clock", "clocks"),
    "weather-places": ("weather place", "weather places"), "leaf-books": ("book", "books"),
    "tide-sources": ("music server", "music servers"), "messages": ("message", "messages"), "calls": ("call", "calls"),
}
TITLE = 42      # characters: one line of the banner, on a phone as well


def words(rows: list[dict], reason: str, device: str) -> tuple[str, str] | None:
    """(title, text) for the services in ``rows`` held for ``reason``, or None when nothing of theirs is here."""
    held = [row for row in rows if row.get("held_reason") == reason and row.get("id") in KINDS
            and row.get("local_count") != 0]
    if not held:
        return None
    one = len(held) == 1 and held[0].get("local_count") == 1
    names = [KINDS[row["id"]][0 if one else 1] for row in held]
    things = " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]
    title = f"One {things} is paused" if one else f"{things[0].upper()}{things[1:]} are paused"
    if reason == OTHER:
        text = (f"It belongs to another Luma account, so it stays on this {device} and doesn’t sync" if one else
                f"They belong to another Luma account, so they stay on this {device} and don’t sync")
    else:
        text = f"Luma can’t tell which account {'it belongs' if one else 'they belong'} to"
    if len(title) > TITLE:      # why comes first: a banner may not show all of the text
        return "Some things are paused", f"{text}: {things}."
    return title, f"{text}."


def show(title: str, text: str) -> bool:
    """Whether the notification was handed over. Without a ``default`` action, a click opens the app it names."""
    try:
        from gi.repository import Gio, GLib
        reply = Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "Notify",
            GLib.Variant("(susssasa{sv}i)", ("Luma Connect", 0, CONNECT, title, text, [],
                                             {"desktop-entry": GLib.Variant("s", CONNECT)}, -1)),
            GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
        return bool(reply.unpack()[0])
    except Exception:  # noqa: BLE001 - no bus, no session, nobody to show it: the next pass tries again
        return False


def tell(libraries, stopped: dict[str, str], environment=None) -> None:
    """After the check, with the services that are on and were ``stopped``: {service: reason}."""
    if not libraries.account:
        return
    told = libraries.data.setdefault("told", {}).setdefault(libraries.account, [])
    for reason in (OWNER_UNKNOWN, OTHER):
        services = [service for service in KINDS if stopped.get(service) == reason]
        if reason in told or not services:
            continue
        from .connect_device import device_word
        rows = [{"id": service, **held_row(service, environment)} for service in services]
        said = words(rows, reason, device_word(environment))
        if said and show(*said):
            told.append(reason)
            libraries._save()
