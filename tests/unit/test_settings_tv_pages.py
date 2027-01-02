# SPDX-License-Identifier: Apache-2.0
"""Settings' TV pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
CONTEXTS = {"App", "TV picture"}  # C_()'s first argument, not on the screen
GNOME = {"Automatic", "Never", "Unlock"}  # GNOME's own catalog has them
PAGES = {"shell/cc-luma-view-tv.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsTvPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = [(text, marked) for _patch, _line, target, text, marked in
                     check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        cls.polish = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        cls.patch = (PATCHES / "0209-lumaui-tv-pages-translatable.patch").read_text(encoding="utf-8")

    def test_every_text_is_marked(self):
        self.assertGreater(len(self.texts), 40)
        self.assertEqual([text for text, marked in self.texts if not marked and check.looks_human(text)], [])

    def test_polish_has_every_text(self):
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', self.polish, re.M))
        added = "\n".join(line[1:] for line in self.patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        texts = {text for _first, _last, text, marked in check.c_strings(added) if marked}
        self.assertGreater(len(texts), 35)
        for text in texts - CONTEXTS - GNOME:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_times_are_marked(self):
        """check_strings.py passes over a text that starts with a digit."""
        for time in ("5 minutes", "10 minutes", "20 minutes", "1 hour", "4 hours", "8 hours"):
            with self.subTest(time=time):
                self.assertIn(f'_("{time}")', self.patch)


if __name__ == "__main__":
    unittest.main()
