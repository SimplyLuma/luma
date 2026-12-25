# SPDX-License-Identifier: Apache-2.0
"""Settings' Printers page can be translated, and Polish covers it."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"Printers", "Test page", "Remove", "Paper", "Two-sided", "Stopped", "Processing", "Does not accept jobs", "Ready"}
CONTEXTS = {"printer state", "Printer", "Paper size", "Color profile"}
PAGE = {"shell/cc-luma-live-printers.c", "shell/cc-luma-view-hardware.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsPrintersPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0159-lumaui-printers-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGE]
        self.assertGreater(len(texts), 30)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 30)
        for text in self.marked - GNOME - CONTEXTS - {"%u printers"}:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_polish_errors_fit_a_phone(self):
        """An error is one line in a message at the bottom; about 43 letters fit at 360 px."""
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        errors = {text for line in self.added.splitlines() if "g_set_error" in line or "g_error_new" in line
                  for text in re.findall(r'\b_\("([^"]+)"\)', line)}
        self.assertGreater(len(errors), 7)
        for text in errors:
            with self.subTest(text=text):
                polish = re.search(rf'^msgid "{re.escape(text)}"\nmsgstr "(.+)"$', catalog, re.M)[1]
                self.assertLessEqual(len(polish), 43)

    def test_the_number_of_printers_has_plural_forms(self):
        self.assertIn('ngettext ("%u printer", "%u printers", count)', self.added)

    def test_a_printer_state_stays_english_in_the_model(self):
        self.assertIn('return NC_("printer state", "Stopped");', self.added)
        self.assertEqual(self.added.count("state_label (p)"), 2)


if __name__ == "__main__":
    unittest.main()
