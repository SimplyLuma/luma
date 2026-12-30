# SPDX-License-Identifier: Apache-2.0
"""The apps that asked the session not to end now, by name: they have work that isn't saved.

Runs in the person's own session (the Mods bridge asks); the session manager knows them."""
from __future__ import annotations

SERVICE, OBJECT = "org.gnome.SessionManager", "/org/gnome/SessionManager"
SIGN_OUT = 1  # the flag of an app that is against signing out
MOST = 12


def app_name(identifier: str) -> str:
    """What the app is called, or "" for one that nobody knows."""
    import gi
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
    if not identifier or "/" in identifier:
        return ""
    try:
        return GioUnix.DesktopAppInfo.new(identifier.removesuffix(".desktop") + ".desktop").get_display_name() or ""
    except TypeError:  # there is none
        return ""


def words(identifier: str, reason: str, name=app_name) -> str:
    found = name(identifier)
    if found:
        return found
    reason = " ".join(reason.split())
    return f"an app (“{reason[:60]}”)" if reason else "an app"


def unsaved(bus=None, name=app_name) -> list[str]:
    from gi.repository import Gio, GLib
    bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def ask(path: str, interface: str, method: str):
        return bus.call_sync(SERVICE, path, interface, method, None, None, Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()[0]

    found: list[str] = []
    try:
        for path in ask(OBJECT, SERVICE, "GetInhibitors")[:MOST]:
            try:
                if ask(path, SERVICE + ".Inhibitor", "GetFlags") & SIGN_OUT:
                    one = words(ask(path, SERVICE + ".Inhibitor", "GetAppId"), ask(path, SERVICE + ".Inhibitor", "GetReason"), name)
                    if one not in found:
                        found.append(one)
            except GLib.Error:
                pass  # it is saved by now
    except GLib.Error:
        pass  # a session of another kind: nothing is known
    return found
