# SPDX-License-Identifier: Apache-2.0
"""Settings' Power page can be translated, and Polish covers it."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
GNOME = {"Charging", "Empty", "Fully charged", "General", "Never", "Power", "Unknown", "%d hour", "%d minute"}  # GNOME's own catalog has these
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsPowerPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patch = (PATCHES / "0148-lumaui-power-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in cls.patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_the_battery_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target == "shell/cc-luma-live-power.c"]
        self.assertGreater(len(texts), 10)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid(?:_plural)? "(.+)"\nmsgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 40)
        for text in self.marked - GNOME - {"%d hours", "%d minutes"}:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_minutes_get_their_label_from_the_number(self):
        self.assertIn('ngettext ("%d minute", "%d minutes", minutes)', self.added)
        self.assertNotRegex(self.added, r'"\d+ (?:minutes?|hours?)"')


if __name__ == "__main__":
    unittest.main()
