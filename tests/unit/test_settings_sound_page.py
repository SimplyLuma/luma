# SPDX-License-Identifier: Apache-2.0
"""Settings' Sound pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
PAGES = {"shell/cc-luma-view-sound.c", "shell/cc-luma-view-mixer.c", "shell/cc-luma-live-sound.c", "shell/cc-luma-sound.c"}
GNOME = {"Balance", "Click", "Default", "Hum", "Input", "Microphone", "None", "Output", "Sound", "String", "Swing",
         "Volume"}  # GNOME's own catalog has these
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsSoundPage(unittest.TestCase):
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
        marked = {text for text, marked in self.texts if marked} - GNOME - {"%u app playing"}  # its plural is checked
        self.assertGreater(len(marked), 50)
        for text in marked:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_alert_sound_is_translated_where_it_shows(self):
        added = "\n".join(line[1:] for patch in self.patches
                          for line in patch.read_text(encoding="utf-8", errors="replace").splitlines()
                          if line.startswith("+"))
        self.assertIn('"alert", alerts[i], _(alerts[i])', added)
        self.assertIn('return *alert ? _(alert) : "";', added)


if __name__ == "__main__":
    unittest.main()
