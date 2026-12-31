# SPDX-License-Identifier: Apache-2.0
"""Settings' shared text, Wi-Fi and Network can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
PAGES = {"shell/cc-luma-view.c", "shell/cc-luma-rows.c", "shell/cc-luma-live-network.c"}
GNOME = {"About", "Accessibility", "Addresses", "Appearance", "Apps", "Automatic", "Bluetooth",
         "Cable unplugged", "Cancel", "Connected", "Copy", "Details", "Enhanced Open", "Enterprise", "Manual",
         "Network", "Not connected", "Off", "Password", "Privacy & Security", "Proxy", "Search", "Security",
         "Settings", "Sound", "Speed", "Wired"}  # GNOME's own catalog has these
CONTEXTS = {"Wi-Fi networks", "Wi-Fi security", "Wi-Fi signal"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsSharedText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patches = sorted(PATCHES.glob("0*.patch"))
        cls.texts = [(text, marked) for _patch, _line, target, text, marked in check.series_c_strings(cls.patches)
                     if target in PAGES]

    def test_every_text_is_marked(self):
        self.assertEqual([text for text, marked in self.texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        plurals = set(re.findall(r'^msgid_plural "(.+)"$', catalog, re.M))
        marked = {text for text, marked in self.texts if marked} - GNOME - CONTEXTS - plurals
        self.assertGreater(len(marked), 110)
        for text in marked:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_page_names_are_translated_where_they_show(self):
        added = "\n".join(line[1:] for patch in self.patches
                          for line in patch.read_text(encoding="utf-8", errors="replace").splitlines()
                          if line.startswith("+"))
        self.assertIn("cf_text (_(parent_title), NULL)", added)
        self.assertIn('_("Back to %s"), parent ? _(parent_title) : _("Settings")', added)

    def test_nearby_networks_are_not_the_nearby_feature(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        self.assertIn('msgctxt "Wi-Fi networks"\nmsgid "Nearby"\nmsgstr "W pobliżu"', catalog)

    def test_a_joined_network_s_state_is_translated_where_it_shows(self):
        added = "\n".join(line[1:] for patch in self.patches
                          for line in patch.read_text(encoding="utf-8", errors="replace").splitlines()
                          if line.startswith("+"))
        self.assertIn('"security", security_text (active_ap)', added)
        self.assertIn('_("Connected · %s · %s"), security_text (active_ap)', added)


if __name__ == "__main__":
    unittest.main()
