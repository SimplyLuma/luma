#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Phone's window never dials an emergency number by itself: only the call key does. The real window
against the simulated phone of phone_emergency_unit; that module refuses to run beside a modem."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from phone_emergency_unit import phone  # noqa: E402  (first: private bus, no modem)

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib  # noqa: E402
from prairie_apps.phone import PhoneApplication, PhoneWindow  # noqa: E402


def pump(seconds, check=lambda: False):
    limit = time.monotonic() + seconds
    while not check() and time.monotonic() < limit:
        GLib.MainContext.default().iteration(False)
        time.sleep(.005)
    return check()


def find(widget, name):
    if widget.get_name() == name:
        return widget
    child = widget.get_first_child()
    while child:
        result = find(child, name)
        if result:
            return result
        child = child.get_next_sibling()
    return None


class Window(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = PhoneApplication()
        cls.app.set_application_id("org.projectluma.Phone.EmergencyTest")
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        phone.reset(state=7, registration=3)
        self.window = PhoneWindow(self.app)
        self.window.set_default_size(402, 874)
        self.window.present()

    def tearDown(self):
        if self.window.voice:
            self.window.voice.control("hangup")
        pump(1)
        self.window.close()
        pump(.5)

    def ready(self):
        self.assertTrue(pump(10, lambda: self.window.capability_ready))

    def quiet(self):
        pump(3)
        self.assertEqual(phone.dialled, [])
        self.assertIsNone(self.window.call)

    def test_typing_dials_nothing_and_the_key_does(self):
        self.ready()
        self.window.set_dial_address("")
        for digit in "9112":
            find(self.window, "pn-key-" + digit).emit("clicked")
            pump(.6)
        self.quiet()
        self.window._delete_digit()
        pump(.3)
        self.assertEqual(self.window.number, "911")
        self.assertTrue(find(self.window, "pn-call-voice").get_sensitive())
        self.quiet()
        find(self.window, "pn-call-voice").emit("clicked")
        self.assertTrue(pump(5, lambda: phone.dialled))
        self.assertEqual(phone.dialled, [("modem", "911")])

    def test_a_link_or_another_app_only_fills_the_pad(self):
        for early in (True, False):
            with self.subTest(before_the_line_was_read=early):
                if not early:
                    self.ready()
                self.window.start_dial_address("tel:911")
                self.ready()
                self.quiet()
                self.assertEqual((self.window.tab, self.window.number), ("pad", "911"))

    def test_a_new_line_state_dials_nothing(self):
        self.ready()
        self.window.set_dial_address("112")
        for _ in range(3):
            self.window._capability(self.window.capability)
        phone.state, phone.registration = 8, 1
        self.quiet()


if __name__ == "__main__":
    unittest.main()
