# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Luma contributors
"""Check Phone keypad geometry and widget lifetime without a live phone service."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from phone_dial_runtime import find, settle
from gi.repository import Gio
from prairie_apps.phone import PhoneApplication, PhoneWindow


DIGITS = ["pn-key-" + key for key in "123456789*0#"]
ACTIONS = ["pn-call-voice", "pn-call-video", "pn-delete"]
SIZES = ((432, 480), (463, 480), (360, 480), (360, 640), (402, 874), (1024, 480), (1024, 874))


class ShortKeypad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = PhoneApplication()
        cls.app.set_application_id("org.projectluma.Phone.ShortTest")
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls.addClassCleanup(cls.app.run_dispose)

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = Path(root.name) / "one.json"
        path.write_text(json.dumps({
            "people": [{"uid": "A", "name": "Ada Example", "phone": "+1 555 010 0100", "handle": "", "email": "",
                        "hue": 200, "online": False, "photo": "", "face": []}],
            "calls": [], "voicemails": [], "favourites": [],
            "initial": {"tab": "pad", "selected": "", "person": "", "number": ""},
        }), encoding="utf-8")
        with patch.dict(os.environ, LUMA_PHONE_FIXTURE=str(path)), \
                patch.object(PhoneWindow, "_start_live", side_effect=AssertionError("live service")):
            self.window = PhoneWindow(self.app)
        self.addCleanup(self.window.close)

    def show(self, width, height, number=""):
        self.window.number = number
        self.window.set_default_size(width, height)
        self.window.present()
        self.window._pad()
        settle()
        size = None
        while size != (size := (self.window.get_width(), self.window.get_height())):
            settle()

    def bounds(self, name):
        ok, rect = find(self.window, name).compute_bounds(self.window)
        self.assertTrue(ok, name)
        return rect.get_x(), rect.get_y(), rect.get_x() + rect.get_width(), rect.get_y() + rect.get_height()

    def test_everything_shows_above_the_bar(self):
        for width, height in SIZES:
            for number in ("", "5550", "15550100100", "4" * 26):
                with self.subTest(width=width, height=height, number=number):
                    self.show(width, height, number)
                    bar = self.window.center._row_top(self.window)
                    for name in (*DIGITS, *ACTIONS):
                        left, top, right, bottom = self.bounds(name)
                        self.assertGreaterEqual(min(left, top), 0, name)
                        self.assertLessEqual(right, self.window.get_width(), name)
                        self.assertLessEqual(bottom, bar, name)
                        self.assertGreaterEqual(min(right - left, bottom - top), 48, name)

    def test_a_tap_beside_a_digit_is_no_call(self):
        """The call key keeps its distance from every digit, however low the screen."""
        for width, height in SIZES:
            self.show(width, height, "5550")
            call = self.bounds("pn-call-voice")
            for name in DIGITS:
                with self.subTest(width=width, height=height, key=name):
                    key = self.bounds(name)
                    apart = max(call[0] - key[2], key[0] - call[2], call[1] - key[3], key[1] - call[3])
                    self.assertGreaterEqual(apart, 20)

    def test_the_keys_stay_where_they_are_while_typing(self):
        for width, height in SIZES:
            with self.subTest(width=width, height=height):
                self.show(width, height, "5")
                names = (*DIGITS, *ACTIONS)
                keys = [find(self.window, name) for name in names]
                places = [self.bounds(name) for name in names]
                # A contact comes and goes, the number outgrows the screen, the line's state arrives.
                for number in ("15550100100", "155501001001", "4" * 26, "5"):
                    self.window.number = number
                    self.window._capability(self.window.capability)
                    settle()
                    self.assertEqual([find(self.window, name) for name in names], keys)
                    for name, was in zip(names, places):
                        for now, then in zip(self.bounds(name), was):
                            self.assertAlmostEqual(now, then, delta=1.5, msg=f"{name} {number}")

    def test_edit(self):
        for width, height in SIZES:
            with self.subTest(width=width, height=height):
                self.show(width, height)
                key, delete = find(self.window, "pn-key-2"), find(self.window, "pn-delete")
                for _ in range(3):
                    key.emit("clicked")
                    self.assertEqual(self.window.number, "2")
                    self.assertIs(find(self.window, "pn-key-2"), key)
                    self.assertTrue(delete.get_sensitive())
                    self.assertTrue(find(self.window, "pn-call-voice").get_sensitive())
                    delete.emit("clicked")
                    self.assertEqual(self.window.number, "")
                    self.assertIs(find(self.window, "pn-delete"), delete)
                    self.assertFalse(delete.get_sensitive())
                    self.assertFalse(find(self.window, "pn-call-voice").get_sensitive())

    def test_what_to_do_after_a_failed_emergency_call_is_read_without_scrolling(self):
        for width, height in ((432, 480), (360, 480), (402, 874)):
            with self.subTest(width=width, height=height):
                self.show(width, height)
                self.window.failed_emergency = ("112", "The emergency call could not be placed. "
                                                "Use another phone or ask someone nearby to call.")
                self.window.number = "112"
                self.window._pad()
                settle()
                bar = self.window.center._row_top(self.window)
                self.assertLessEqual(self.bounds("pn-emergency-failed")[3], bar)
                self.assertGreaterEqual(self.bounds("pn-call-voice")[1], 0)
                self.window._digit("3")
                settle()
                self.assertFalse(find(self.window, "pn-emergency-failed").get_visible())


if __name__ == "__main__":
    unittest.main()
