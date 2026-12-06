# SPDX-License-Identifier: Apache-2.0
"""Fail-closed session-lock state used by semantic authorization."""

from __future__ import annotations

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from .logind_lock import locked_hint  # noqa: E402


class SessionLockMonitor:
    def __init__(self, connection: Gio.DBusConnection, system=None) -> None:
        self._connection = connection
        self._system = system

    def locked(self) -> bool:
        """Unknown lock state is treated as locked, never as implicit consent.

        org.gnome.ScreenSaver (GNOME Shell) and logind's LockedHint (every
        desktop's lock screen) are both asked: either one saying locked locks,
        and the session counts as open only when one of them answers and
        neither says locked.
        """

        screensaver = self._screensaver()
        hint = self._locked_hint()
        if screensaver is True or hint is True:
            return True
        return screensaver is None and hint is None

    def _locked_hint(self) -> bool | None:
        if self._system is None:
            try:
                self._system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            except GLib.Error:
                return None
        return locked_hint(self._system, timeout=2_000)

    def _screensaver(self) -> bool | None:
        try:
            result = self._connection.call_sync(
                "org.gnome.ScreenSaver",
                "/org/gnome/ScreenSaver",
                "org.gnome.ScreenSaver",
                "GetActive",
                None,
                GLib.VariantType.new("(b)"),
                Gio.DBusCallFlags.NONE,
                2_000,
                None,
            )
            active = result.unpack()[0]
            return active if isinstance(active, bool) else True
        except GLib.Error:
            return None
