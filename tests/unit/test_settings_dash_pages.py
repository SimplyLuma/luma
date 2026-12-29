# SPDX-License-Identifier: Apache-2.0
"""Settings' Dash and Home Screen pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
CONTEXTS = {"Battery percentage", "Dash layout", "Home Screen", "Icon size"}  # C_()'s first argument, not on the screen
GNOME = {"Automatic", "Reset"}  # GNOME's own catalog has them
PAGES = {"shell/cc-luma-live-dock-sync.c", "shell/cc-luma-live-shelf.c", "shell/cc-luma-view-shelf.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsDashPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = [(text, marked) for _patch, _line, target, text, marked in
                     check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        cls.polish = (PATCHES / "po/pl.po").read_text(encoding="utf-8")

    def test_every_text_is_marked(self):
        self.assertGreater(len(self.texts), 80)
        self.assertEqual([text for text, marked in self.texts if not marked and check.looks_human(text)], [])

    def test_polish_has_every_text(self):
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', self.polish, re.M))
        patch = (PATCHES / "0198-lumaui-dash-home-translatable.patch").read_text(encoding="utf-8")
        added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        texts = {text for _first, _last, text, marked in check.c_strings(added) if marked}
        self.assertGreater(len(texts), 80)
        for text in texts - CONTEXTS - GNOME:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_the_layout_names_of_the_structure_are_translated(self):
        structure = (PATCHES / "0198-lumaui-dash-home-translatable.patch").read_text(encoding="utf-8")
        for layout in ("Luma", "One bar", "Grown", "Tabs", "Taskbar", "Side", "Free"):
            with self.subTest(layout=layout):
                self.assertIn(f'C_("Dash layout", "{layout}")', structure)
                self.assertIn(f'msgctxt "Dash layout"\nmsgid "{layout}"\n', self.polish)


if __name__ == "__main__":
    unittest.main()
