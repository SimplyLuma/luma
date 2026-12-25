# SPDX-License-Identifier: Apache-2.0
"""Settings' Mouse & Touchpad page can be translated, and Polish covers it."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
GNOME = {"Clicking", "Fast", "Mouse", "Mouse & Touchpad", "Scrolling", "Slow"}  # GNOME's own catalog has these
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsPointerPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patch = (PATCHES / "0150-lumaui-pointer-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in cls.patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_is_marked(self):
        texts = [text for _first, _last, text, marked in check.c_strings(self.added) if not marked and check.looks_human(text)]
        self.assertEqual(texts, [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid(?:_plural)? "(.+)"\nmsgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 30)
        for text in self.marked - GNOME - {"Mouse button"}:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_words_with_another_meaning_elsewhere_have_a_context(self):
        for text in ('C_("Mouse button", "Left")', 'C_("Mouse button", "Right")', 'C_("Scroll speed", "Normal")'):
            with self.subTest(text=text):
                self.assertIn(text, self.added)


if __name__ == "__main__":
    unittest.main()
