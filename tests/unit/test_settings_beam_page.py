# SPDX-License-Identifier: Apache-2.0
"""Settings' Beam page can be translated, and Polish covers it."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
CONTEXTS = {"Beam mode", "Screen"}  # C_()'s first argument, not on the screen
PAGES = {"shell/cc-luma-live-beam.c", "shell/cc-luma-view-beam.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsBeamPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = [(text, marked) for _patch, _line, target, text, marked in
                     check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        cls.polish = (PATCHES / "po/pl.po").read_text(encoding="utf-8")

    def test_every_text_is_marked(self):
        self.assertGreater(len(self.texts), 30)
        self.assertEqual([text for text, marked in self.texts if not marked and check.looks_human(text)], [])

    def test_polish_has_every_text(self):
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', self.polish, re.M))
        texts = {text for text, marked in self.texts if marked}
        self.assertGreater(len(texts), 30)
        for text in texts - CONTEXTS:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_the_device_is_named_in_whole_sentences(self):
        texts = {text for text, _marked in self.texts}
        for heading in ("This phone as a screen", "This computer as a screen", "%s as a screen"):
            with self.subTest(heading=heading):
                self.assertIn(heading, texts)


if __name__ == "__main__":
    unittest.main()
