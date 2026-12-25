# SPDX-License-Identifier: Apache-2.0
"""Settings' Notifications and Search pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"Apps", "Home", "Notifications", "Search", "Select Location"}
PAGES = {"shell/cc-luma-discovery.c", "shell/cc-luma-live-notifications.c", "shell/cc-luma-live-search.c",
         "shell/cc-luma-search-locations.c", "shell/cc-luma-view-discovery.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsNotificationsSearchPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0154-lumaui-notifications-search-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        self.assertGreater(len(texts), 30)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 30)
        for text in self.marked - GNOME - {"%u apps can notify you", "%u folders"}:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_counts_have_plural_forms(self):
        self.assertIn('ngettext ("%u app can notify you", "%u apps can notify you", count)', self.added)
        self.assertIn('ngettext ("%u folder", "%u folders", places)', self.added)


if __name__ == "__main__":
    unittest.main()
