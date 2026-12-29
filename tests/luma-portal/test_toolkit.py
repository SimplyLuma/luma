# SPDX-License-Identifier: Apache-2.0
"""The chooser's toolkit must not ask the Settings portal, which asks this process."""
import os
import pathlib
import unittest
from unittest import mock

from luma_portal import service


class Toolkit(unittest.TestCase):
    def test_no_portal_while_the_toolkit_starts_and_nothing_left_behind(self):
        with mock.patch.dict(os.environ, {"GDK_DEBUG": "misc"}):
            os.environ.pop("ADW_DISABLE_PORTAL", None)
            with service.without_portals():
                self.assertEqual(("misc,no-portals", "1"), (os.environ["GDK_DEBUG"], os.environ["ADW_DISABLE_PORTAL"]))
            self.assertEqual("misc", os.environ["GDK_DEBUG"])
            self.assertNotIn("ADW_DISABLE_PORTAL", os.environ)

    def test_gtk_is_imported_inside(self):
        """Importing Gtk opens the display, and that is when it asks."""
        text = pathlib.Path(service.__file__).read_text(encoding="utf-8")
        inside = text[text.index("    with without_portals():"):text.index("    from luma_appkit import install_appkit")]
        self.assertIn("import Adw as adw, Gtk as gtk", inside)
        self.assertIn("adw.init()", inside)
        self.assertEqual(1, text.count("Gtk as gtk"))

    def test_wayland_is_known_before_the_display_opens(self):
        """Otherwise a window has no set_transient_for_exported and opens behind its caller."""
        text = pathlib.Path(service.__file__).read_text(encoding="utf-8")
        setup = text[text.index("def ensure_toolkit"):]
        self.assertLess(setup.index("import GdkWayland"), setup.index("with without_portals():"))
        self.assertEqual(2, text.count('.connect("realize", lambda *_a: parent_to_caller('))

    def test_every_way_out_answers_the_caller(self):
        text = (pathlib.Path(service.__file__).parent / "chooser.py").read_text(encoding="utf-8")
        for signal in ('self.search.connect("stop-search"', 'self.connect("close-request"'):
            self.assertIn(signal + ", lambda *_a: self._finish(RESPONSE_CANCEL))", text)


if __name__ == "__main__":
    unittest.main()
