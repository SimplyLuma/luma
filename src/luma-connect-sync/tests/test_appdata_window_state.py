# SPDX-License-Identifier: Apache-2.0
"""An app's own settings follow; its window sizes and states stay with each device's screen (REVIEW row 14)."""
from __future__ import annotations

import os
import time
import unittest

from test_sync import Base

from luma_connect_sync import appdata

KEYFILE = "config/glib-2.0/settings/keyfile"


class HelperTests(unittest.TestCase):
    def test_strip_and_carry(self) -> None:
        big = "[org/example/app]\ntheme='dark'\nwindow-width=1800\nwindow-height=1100\nis-maximized=true\n[org/example/app/view]\nsidebar-width=300\nzoom=2\n"
        small = "[org/example/app]\ntheme='light'\nwindow-width=800\nis-maximized=false\n[org/example/other]\nwindow-height=500\n"
        stripped = appdata.strip_window_state(big)
        self.assertEqual(stripped, "[org/example/app]\ntheme='dark'\n[org/example/app/view]\nzoom=2\n")
        merged = appdata.carry_window_state(stripped, small)
        self.assertEqual(merged, "[org/example/app]\ntheme='dark'\nwindow-width=800\nis-maximized=false\n"
                                 "[org/example/app/view]\nzoom=2\n[org/example/other]\nwindow-height=500\n")
        self.assertEqual(appdata.strip_window_state(merged), stripped, "carrying back changes nothing synced")
        self.assertEqual(appdata.carry_window_state(stripped, ""), stripped)


class RoundTripTests(Base):
    def test_window_state_stays_and_nothing_echoes(self) -> None:
        a, b = self.device("Dell"), self.device("Surface")
        pending = a.account.begin_setup()
        a.account.setup(pending.entropy)
        self.joined(a, b)
        ta, tb = a.target("org.example.Notes"), b.target("org.example.Notes")
        (ta.folder / "config/glib-2.0/settings").mkdir(parents=True)
        (tb.folder / "config/glib-2.0/settings").mkdir(parents=True)
        (ta.folder / KEYFILE).write_text("[org/example/notes]\nfont='Serif 12'\nwindow-width=2400\nwindow-height=1500\n")
        (tb.folder / KEYFILE).write_text("[org/example/notes]\nfont='Sans 10'\nwindow-width=900\nwindow-height=700\n")
        os.utime(tb.folder / KEYFILE, (time.time() - 3600, time.time() - 3600))     # older: the Dell's settings win
        self.assertEqual(a.appdata.sync_app(ta, quiet=True), "synced")
        head = a.engine.get(ta.zone, "head")[1]
        sent = b.appdata.remote_manifest(tb, head)
        self.assertEqual(b.appdata.sync_app(tb, quiet=True), "synced")
        text = (tb.folder / KEYFILE).read_text()
        self.assertIn("font='Serif 12'", text)
        self.assertIn("window-width=900", text)
        self.assertNotIn("2400", text)
        for device, target in ((a, ta), (b, tb)):
            self.assertFalse(device.appdata.local_changed(target, device.appdata.base_manifest(target)), device.name)
        # A change of the font on b goes back; a's window size stays a's.
        time.sleep(0.01)
        (tb.folder / KEYFILE).write_text(text.replace("Serif 12", "Mono 11").replace("window-width=900", "window-width=950"))
        self.assertEqual(b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertEqual(a.appdata.sync_app(ta, quiet=True), "synced")
        mine = (ta.folder / KEYFILE).read_text()
        self.assertIn("font='Mono 11'", mine)
        self.assertIn("window-width=2400", mine)
        self.assertTrue(sent["files"][KEYFILE]["s"] < len("[org/example/notes]\nfont='Serif 12'\nwindow-width=2400\nwindow-height=1500\n"))


if __name__ == "__main__":
    unittest.main()
