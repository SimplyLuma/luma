# SPDX-License-Identifier: Apache-2.0
"""Settings' Appearance page can be translated, and Polish covers it."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
PAGE = {"shell/cc-luma-view-appearance.c", "shell/cc-luma-live-appearance.c"}
GNOME = {"Appearance", "Background"}  # GNOME's own catalog has these
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsAppearancePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patches = sorted(PATCHES.glob("0*.patch"))
        cls.texts = [(text, marked) for _patch, _line, target, text, marked in check.series_c_strings(cls.patches)
                     if target in PAGE]

    def test_every_text_is_marked(self):
        self.assertEqual([text for text, marked in self.texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\nmsgstr "(.*)"$', catalog, re.M))
        marked = {text for text, marked in self.texts if marked} - GNOME
        self.assertGreater(len(marked), 10)
        for text in marked:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_accent_names_are_translated_where_they_show(self):
        added = "\n".join(line[1:] for patch in self.patches
                          for line in patch.read_text(encoding="utf-8", errors="replace").splitlines()
                          if line.startswith("+"))
        self.assertIn("caption = _(json_array_get_string_element (pair, 1))", added)
        self.assertIn("accent = _(json_array_get_string_element (p, 1))", added)


if __name__ == "__main__":
    unittest.main()
