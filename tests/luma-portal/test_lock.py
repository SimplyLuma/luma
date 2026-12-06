# SPDX-License-Identifier: Apache-2.0
"""The session lock follows org.gnome.ScreenSaver and logind's LockedHint; either one locks."""

import unittest

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib  # noqa: E402

from luma_portal import lock, logind_lock  # noqa: E402


class FakeConnection:
    """A session bus with or without org.gnome.ScreenSaver."""

    def __init__(self, active=None):
        self.active = active
        self.signals = []

    def signal_subscribe(self, *args):
        self.signals.append(args)
        return len(self.signals)

    def call(self, _name, _path, _iface, _method, _params, _type, _flags, _timeout, _cancel, callback, data):
        callback(self, self.active, data)

    def call_finish(self, active):
        if active is None:
            raise GLib.Error("org.freedesktop.DBus.Error.ServiceUnknown")
        return GLib.Variant("(b)", (active,))

    def active_changed(self, active):
        handler = self.signals[0][6]
        handler(self, ":1.1", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "ActiveChanged",
                GLib.Variant("(b)", (active,)), None)


class FakeWatch:
    def __init__(self, hint=None):
        self.hint = hint

    def locked(self):
        return self.hint


class SessionLockTests(unittest.TestCase):
    def make(self, active=None, hint=None):
        connection = FakeConnection(active)
        watch = FakeWatch(hint)
        session = lock.SessionLock(connection, logind=watch)
        return connection, session

    def test_gnome_screen_saver_alone_is_unchanged(self):
        connection, session = self.make(active=False, hint=None)
        self.assertFalse(session.locked)
        opened = []
        connection.active_changed(True)
        self.assertTrue(session.locked)
        session.when_unlocked(lambda: opened.append(1))
        self.assertEqual(opened, [])
        connection.active_changed(False)
        self.assertFalse(session.locked)
        self.assertEqual(opened, [1])

    def test_logind_locks_without_the_gnome_screen_saver(self):
        _connection, session = self.make(active=None, hint=True)
        self.assertTrue(session.locked)
        opened = []
        session.when_unlocked(lambda: opened.append(1))
        session._on_locked_hint(False)
        self.assertFalse(session.locked)
        self.assertEqual(opened, [1])

    def test_either_one_locks(self):
        connection, session = self.make(active=False, hint=False)
        session._on_locked_hint(True)
        self.assertTrue(session.locked)
        connection.active_changed(False)
        self.assertTrue(session.locked, "LockedHint still set: still locked")
        session._on_locked_hint(False)
        self.assertFalse(session.locked)

    def test_nothing_to_ask_counts_as_open(self):
        _connection, session = self.make(active=None, hint=None)
        self.assertFalse(session.locked)


class FakeSystemBus:
    """logind: user 1000 has display session c1 with LockedHint."""

    def __init__(self, display="/org/freedesktop/login1/session/c1", hint=True):
        self.display, self.hint = display, hint
        self.signals = []

    def call_sync(self, _name, path, iface, method, params, _type, _flags, _timeout, _cancel):
        if method == "GetUser":
            return GLib.Variant("(o)", ("/org/freedesktop/login1/user/_1000",))
        iface_name, prop = params.unpack()
        if prop == "Display":
            return GLib.Variant("(v)", (GLib.Variant("(so)", ("c1", self.display)),))
        if prop == "LockedHint" and path == self.display:
            return GLib.Variant("(v)", (GLib.Variant("b", self.hint),))
        raise GLib.Error("unknown")

    def signal_subscribe(self, *args):
        self.signals.append(args)
        return 1

    def changed(self, path, props):
        handler = self.signals[0][6]
        handler(self, ":1.2", path, logind_lock.PROPERTIES, "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (logind_lock.SESSION_IFACE, props, [])), None)


class LogindTests(unittest.TestCase):
    def test_locked_hint_of_the_display_session(self):
        self.assertTrue(logind_lock.locked_hint(FakeSystemBus(hint=True), 1000))
        self.assertFalse(logind_lock.locked_hint(FakeSystemBus(hint=False), 1000))

    def test_no_display_session_is_unknown(self):
        self.assertIsNone(logind_lock.locked_hint(FakeSystemBus(display="/"), 1000))

    def test_watch_reports_only_the_display_session(self):
        seen = []
        bus = FakeSystemBus()
        logind_lock.LockedHintWatch(seen.append, system=bus, uid=1000)
        bus.changed("/org/freedesktop/login1/session/c2", {"LockedHint": GLib.Variant("b", True)})
        bus.changed("/org/freedesktop/login1/session/c1", {"IdleHint": GLib.Variant("b", True)})
        bus.changed("/org/freedesktop/login1/session/c1", {"LockedHint": GLib.Variant("b", True)})
        self.assertEqual(seen, [True])


if __name__ == "__main__":
    unittest.main()
