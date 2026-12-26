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


class ShortKeypad(unittest.TestCase):
    def test_edit_and_resize(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "empty.json"
            path.write_text(json.dumps({
                "people": [], "calls": [], "voicemails": [], "favourites": [],
                "initial": {"tab": "pad", "selected": "", "person": "", "number": ""},
            }), encoding="utf-8")
            app = PhoneApplication()
            app.set_application_id("org.projectluma.Phone.ShortTest")
            app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
            app.register(None)
            self.addCleanup(app.run_dispose)
            with patch.dict(os.environ, LUMA_PHONE_FIXTURE=str(path)), \
                    patch.object(PhoneWindow, "_start_live", side_effect=AssertionError("live service")):
                window = PhoneWindow(app)
                self.addCleanup(window.close)
                for width, height in ((432, 480), (360, 480), (402, 874), (1024, 874)):
                    with self.subTest(width=width, height=height):
                        window.number = ""
                        window.set_default_size(width, height)
                        window.present()
                        settle()
                        key = find(window, "pn-key-2")
                        delete = find(window, "pn-delete")
                        if height == 480:
                            for name in ["pn-key-" + k for k in "123456789*0#"] + ["pn-call-voice", "pn-delete"]:
                                ok, rect = find(window, name).compute_bounds(window)
                                self.assertTrue(ok)
                                self.assertGreaterEqual(rect.get_y(), 0)
                                self.assertGreaterEqual(rect.get_x(), 0)
                                self.assertLessEqual(rect.get_x() + rect.get_width(), window.get_width())
                                self.assertGreaterEqual(rect.get_height(), 48)
                                self.assertLessEqual(rect.get_y() + rect.get_height(), window.get_height() - 94)
                        for _ in range(3):
                            key.emit("clicked")
                            self.assertEqual(window.number, "2")
                            self.assertIs(find(window, "pn-key-2"), key)
                            self.assertTrue(delete.get_sensitive())
                            delete.emit("clicked")
                            self.assertEqual(window.number, "")
                            self.assertIs(find(window, "pn-delete"), delete)
                            self.assertFalse(delete.get_sensitive())
                        settle()


if __name__ == "__main__":
    unittest.main()
