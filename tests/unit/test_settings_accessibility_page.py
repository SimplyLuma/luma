# SPDX-License-Identifier: Apache-2.0
"""Settings' Accessibility pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"Accessibility", "Crosshairs", "Default", "Delay", "Hearing", "Large", "Larger", "Largest", "Long", "Medium",
         "Off", "On", "Seeing", "Short", "Speed", "Typing", "Zoom"}
CONTEXTS = {"Button", "cursor size"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsAccessibilityPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0151-lumaui-accessibility-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_of_the_file_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target == "shell/cc-luma-view-devices.c"]
        self.assertGreater(len(texts), 100)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 60)
        for text in self.marked - GNOME - CONTEXTS:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_words_with_another_meaning_elsewhere_have_a_context(self):
        for text in ('C_("Speed", "Slow")', 'C_("Speed", "Fast")', 'C_("Visual alerts", "Flash")', 'C_("Button", "Flash")',
                     'C_("cursor size", "Default")'):
            with self.subTest(text=text):
                self.assertIn(text, self.added)


if __name__ == "__main__":
    unittest.main()
