# SPDX-License-Identifier: Apache-2.0
"""Valet's own window: the shield follows a checked signature, never a name."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

DISPLAY = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and Gtk.init_check()

if DISPLAY:
    gi.require_version("Adw", "1")
    from gi.repository import Adw
    from luma_installer.installer import InstallerWindow
    from luma_installer.model import PackageReport
    from luma_installer.package_signature import Signature, State

CLAIMS = ("Google LLC ✓", "Test <test@example.invalid>", "\u202eCLL elgooG", "Signed by Google LLC", "G" * 5000)
PLAN = {"files": {"level": "chooser", "folders": []}, "never": True}


def widgets(root):
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from widgets(child)
        child = child.get_next_sibling()


@unittest.skipUnless(DISPLAY, "needs a display")
class SignatureView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id="org.projectluma.ValetSignatureTest")
        cls.app.register(None)

    def setUp(self):
        for patcher in (patch("luma_installer.installer.iter_records", lambda: []),
                        patch("luma_installer.installer.architecture_is_compatible", lambda _report: True),
                        patch.object(InstallerWindow, "_start_inspection")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def window(self, signature=None, publisher="", *, phone=False, access=False, removing=False, kind="deb"):
        window = InstallerWindow(self.app, path=Path("/tmp/beacon.deb"), remove_id="beacon" if removing else None)
        self.addCleanup(window.destroy)
        more = {"signature": signature} if signature else {}
        report = PackageReport(Path("/tmp/beacon.deb"), kind, "Beacon", "A synthetic program", 1000, "a" * 64,
                               requires_system_change=kind == "rpm",
                               version="1", publisher=publisher, access=PLAN if access else {}, **more)
        window.card.set_phone(phone)
        window.inspected(report, {"application_id": "beacon", "format": kind, "publisher": publisher} if removing else None)
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        return window

    def shown(self, window):
        """(shields, warnings, words) in the visible layout, Advanced left out."""
        root = window.card.layouts.get_visible_child()
        names, words = [], []
        for widget in widgets(root):
            if not widget.is_visible() and not widget.get_visible():
                continue
            if isinstance(widget, Gtk.Image) and widget.get_visible() and not widget.get_ancestor(Gtk.Button):
                names.append(str(widget.get_icon_name()))
            if isinstance(widget, Gtk.Label) and widget.get_visible():
                words.append(widget.get_text())
        home = window.card.home_detail
        shields = [name for name in names if "shield" in name or "badge-check" in name]
        if root is window.card.ticket_room and home is not None:
            shields = shields[:-1]  # the empty card's own picture, hidden here
        return len(shields), sum("triangle" in name for name in names), " ".join(words).replace("\u2068", "").replace("\u2069", "")

    def layouts(self):
        for phone in (False, True):
            for access in (False, True):
                yield {"phone": phone, "access": access}

    def test_a_claim_has_no_shield_and_no_warning(self):
        for layout in self.layouts():
            for claim in CLAIMS:
                for state in (State.UNCHECKED, State.UNSIGNED, State.UNKNOWN_KEY):
                    with self.subTest(claim=claim[:20], state=state, **layout):
                        shields, warnings, words = self.shown(self.window(Signature(state), claim, **layout))
                        self.assertEqual((shields, warnings), (0, 0))
                        self.assertIn("Says it’s from", words)
                        self.assertNotIn("Signed by", words.replace("Says it’s from Signed by Google LLC", ""))
                        self.assertNotRegex(words, "[✓\u202e]|G{65}|example.invalid")

    def test_nobody_named_says_nothing(self):
        for layout in self.layouts():
            for claim in ("", "Not declared"):
                shields, warnings, words = self.shown(self.window(None, claim, **layout))
                self.assertEqual((shields, warnings), (0, 0))
                self.assertNotRegex(words, "Signed|Says|Not signed|Not declared")

    def test_a_checked_signature_has_the_shield_and_the_name_on_the_key(self):
        for layout in self.layouts():
            with self.subTest(**layout):
                shields, warnings, words = self.shown(
                    self.window(Signature(State.SIGNED, "Example Trust <a@example.invalid>"), "Google LLC", **layout))
                self.assertGreaterEqual(shields, 1)
                self.assertEqual(warnings, 0)
                self.assertIn("Signed by Example Trust", words)
                self.assertNotIn("Google", words)

    def test_removing_shows_the_record_as_a_claim(self):
        for phone in (False, True):
            shields, _warnings, words = self.shown(self.window(None, "Google LLC", phone=phone, removing=True))
            self.assertEqual(shields, 0)
            self.assertIn("Says it’s from Google LLC", words)

    def test_a_broken_file_is_not_offered(self):
        for state, said in ((State.BROKEN, "Not valid|not valid"), (State.DAMAGED, "[Cc]hanged or damaged")):
            for layout in self.layouts():
                with self.subTest(state=state, **layout):
                    window = self.window(Signature(state), "Google LLC", kind="rpm", **layout)
                    shields, warnings, words = self.shown(window)
                    self.assertEqual(shields, 0)
                    self.assertGreaterEqual(warnings, 1)
                    self.assertRegex(words, said)
                    self.assertIn("Download it again", words)
                    self.assertFalse(window.card.primary.get_sensitive())
                    self.assertFalse(window.eligible)
                    self.assertIsNone(window.trust)


if __name__ == "__main__":
    unittest.main()
