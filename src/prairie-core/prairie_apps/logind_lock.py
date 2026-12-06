# SPDX-License-Identifier: Apache-2.0
"""The session lock as logind records it (LockedHint), for any desktop.

GNOME Shell, KDE's kscreenlocker and Phosh all set LockedHint on the
person's logind session while their lock screen is up, so it is the one
session-neutral lock state. org.gnome.ScreenSaver stays the fast path in the
GNOME session; callers count the session as locked when either says so.

The session is the user's display session (logind User.Display): Luma's
services run in the user manager, outside any session of their own.
"""

from __future__ import annotations

import os

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

LOGIN1 = "org.freedesktop.login1"
SESSION_IFACE = "org.freedesktop.login1.Session"
PROPERTIES = "org.freedesktop.DBus.Properties"


def _get(system, path: str, interface: str, name: str, timeout: int):
    reply = system.call_sync(LOGIN1, path, PROPERTIES, "Get", GLib.Variant("(ss)", (interface, name)),
                             GLib.VariantType("(v)"), Gio.DBusCallFlags.NO_AUTO_START, timeout, None)
    return reply.unpack()[0]


def display_session(system, uid: int | None = None, timeout: int = 1000) -> str | None:
    """The object path of the user's display session, or None when there is none."""
    uid = os.getuid() if uid is None else uid
    try:
        user = system.call_sync(LOGIN1, "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "GetUser",
                                GLib.Variant("(u)", (uid,)), GLib.VariantType("(o)"),
                                Gio.DBusCallFlags.NO_AUTO_START, timeout, None).unpack()[0]
        _sid, path = _get(system, user, "org.freedesktop.login1.User", "Display", timeout)
    except (GLib.Error, TypeError, ValueError):
        return None
    return path if path and path != "/" else None


def locked_hint(system, uid: int | None = None, timeout: int = 1000) -> bool | None:
    """LockedHint of the user's display session; None when logind can't say."""
    path = display_session(system, uid, timeout)
    if path is None:
        return None
    try:
        return bool(_get(system, path, SESSION_IFACE, "LockedHint", timeout))
    except GLib.Error:
        return None


class LockedHintWatch:
    """Calls callback(locked) whenever LockedHint of the user's display session changes."""

    def __init__(self, callback, system=None, uid: int | None = None) -> None:
        self._callback = callback
        self._uid = uid
        self._system = system
        self._subscription = 0
        if self._system is None:
            try:
                self._system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            except GLib.Error:
                return
        self._subscription = self._system.signal_subscribe(
            LOGIN1, PROPERTIES, "PropertiesChanged", None, SESSION_IFACE,
            Gio.DBusSignalFlags.NONE, self._changed)

    def locked(self) -> bool | None:
        return None if self._system is None else locked_hint(self._system, self._uid)

    def _changed(self, _connection, _sender, path, _interface, _signal, parameters, *_user) -> None:
        _iface, changed, _invalidated = parameters.unpack()
        if "LockedHint" not in changed:
            return
        if path != display_session(self._system, self._uid):
            return
        self._callback(bool(changed["LockedHint"]))

    def close(self) -> None:
        if self._system is not None and self._subscription:
            self._system.signal_unsubscribe(self._subscription)
            self._subscription = 0


class UnlockEdges:
    """One "unlocked" per unlock, from org.gnome.ScreenSaver and LockedHint together.

    The screen saver's ActiveChanged(false) fires as it always has, unless
    logind still says locked; LockedHint going false fires only when it was
    seen locked and the screen saver is not active. In the GNOME session,
    where both report, an unlock therefore fires exactly once; elsewhere
    LockedHint alone drives it.
    """

    def __init__(self, unlocked) -> None:
        self._unlocked = unlocked
        self.screensaver = False
        self.logind = False

    def screensaver_changed(self, active: bool) -> None:
        self.screensaver = bool(active)
        if not active and not self.logind:
            self._unlocked()

    def logind_changed(self, locked: bool) -> None:
        was, self.logind = self.logind, bool(locked)
        if was and not locked and not self.screensaver:
            self._unlocked()
