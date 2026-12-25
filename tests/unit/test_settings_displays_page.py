# SPDX-License-Identifier: Apache-2.0
"""Settings' Displays and Night Light pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
PAGES = {"shell/cc-luma-view-displays.c", "shell/cc-luma-view-nightlight.c", "shell/cc-luma-live-displays.c",
         "shell/cc-luma-displays.c"}
GNOME = {"Apply", "Cancel", "Displays", "Hour", "Minute", "Night Light", "Off", "Orientation"}  # GNOME's own catalog has these
CONTEXTS = {"Display"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsDisplaysPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patches = sorted(PATCHES.glob("0*.patch"))
        cls.texts = [(text, marked) for _patch, _line, target, text, marked in check.series_c_strings(cls.patches)
                     if target in PAGES]

    def test_every_text_is_marked(self):
        self.assertEqual([text for text, marked in self.texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid(?:_plural)? "(.+)"\nmsgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        marked = {text for text, marked in self.texts if marked} - GNOME - CONTEXTS
        self.assertGreater(len(marked), 50)
        for text in marked:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_values_the_code_compares_stay_in_english(self):
        added = "\n".join(line[1:] for patch in self.patches
                          for line in patch.read_text(encoding="utf-8", errors="replace").splitlines()
                          if line.startswith("+"))
        self.assertIn('"Landscape", C_("Display rotation", "Landscape"), "Portrait right", _("Portrait right")', added)
        self.assertIn('"join", C_("Displays", "Join"), "mirror", C_("Displays", "Mirror")', added)

    def test_the_countdown_fits_a_phone(self):
        # A chip is ellipsized at its end, and 360 px leave about 16 characters beside Revert and Keep.
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        polish = re.search(r'^msgid "Reverts in %d s"\nmsgstr "(.+)"$', catalog, re.M).group(1)
        self.assertIn(("Reverts in %d s", True), self.texts)
        self.assertLessEqual(len(polish % 15), 16)


if __name__ == "__main__":
    unittest.main()
