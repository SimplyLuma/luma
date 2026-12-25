# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Stop input on lock or loss of the active graphical session."""

import os

from gi.repository import Gio

LOGIN = "org.freedesktop.login1"


def proxy(path, kind):
    return Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SYSTEM,
        Gio.DBusProxyFlags.DO_NOT_AUTO_START,
        None,
        LOGIN,
        path,
        LOGIN + "." + kind,
        None,
    )


def unlocked(session):
    # A false GLib boolean variant is distinct from a missing property.
    def read(key):
        value = session.get_cached_property(key)
        return value.unpack() if value is not None else None

    user = read("User")
    return bool(
        session.get_name_owner()
        and user
        and user[0] == os.getuid()
        and read("Active") is True
        and read("LockedHint") is False
    )


def watch(on_lock):
    seat = proxy("/org/freedesktop/login1/seat/seat0", "Seat")
    path = seat.get_cached_property("ActiveSession").unpack()[1]
    session = proxy(path, "Session")

    def changed(*_):
        if not unlocked(session):
            on_lock()

    session.connect("g-properties-changed", changed)
    session.connect("notify::g-name-owner", changed)
    if not unlocked(session):
        raise RuntimeError("Unlock the local session first")
    return session
