# SPDX-License-Identifier: MPL-2.0
"""A word to the session service, if it is there: the login keyring was opened."""

from __future__ import annotations

import logging

__all__ = ("tell_service_settled",)

log = logging.getLogger("luma-keyring")


def tell_service_settled() -> None:
    """The service may be holding the keyring prompter for a locked keyring; it can let go."""
    from gi.repository import Gio, GLib

    try:
        Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.projectluma.Keyring", "/org/projectluma/Keyring", "org.freedesktop.Application",
            "ActivateAction", GLib.Variant("(sava{sv})", ("settled", [], {})), None,
            Gio.DBusCallFlags.NO_AUTO_START, 5000, None)
    except GLib.Error as error:
        log.info("the session service was not told: %s", error.message)
