# SPDX-License-Identifier: Apache-2.0
"""Settings' Region & Language and Date & Time pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"Date & Time", "Formats", "Minute", "Paper", "Region & Language"}
CONTEXTS = {"Format", "Region"}
# 0185 says these another way: too long for a message on a phone
REPLACED = {
    "%s isn’t a language this computer has",
    "Choose a valid date and time from 1970 onwards",
    "Turn off automatic date and time before setting it manually",
}
PAGES = {"shell/cc-luma-live-datetime.c", "shell/cc-luma-live-region.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsRegionAndTimePages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0184-lumaui-region-datetime-translatable.patch").read_text(encoding="utf-8")
        later = (PATCHES / "0185-settings-region-time-say-what-happens.patch").read_text(encoding="utf-8")
        cls.later = "\n".join(line[1:] for line in later[:later.index("diff --git a/shell/test-")].splitlines()
                              if re.match(r"\+(?!\+\+)", line))
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line)) + "\n" + cls.later
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked} - REPLACED

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        self.assertGreater(len(texts), 6)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 50)
        plurals = set(re.findall(r'ngettext \("[^"]+", "([^"]+)"', self.added))
        for text in self.marked - GNOME - CONTEXTS - plurals:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_polish_errors_fit_a_phone(self):
        """An error is one line in a message at the bottom; about 43 letters fit at 360 px."""
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        errors = {text for line in self.added.splitlines() if "g_set_error" in line or "g_error_new" in line
                  for text in re.findall(r'\b_\("([^"]+)"\)', line)} - REPLACED
        self.assertGreater(len(errors), 3)
        for text in errors:
            with self.subTest(text=text):
                polish = re.search(rf'^msgid "{re.escape(text)}"\nmsgstr "(.+)"$', catalog, re.M)[1]
                self.assertLessEqual(len(polish), 43)
                self.assertLessEqual(len(text), 43)

    def test_every_text_of_the_two_pages_is_marked(self):
        """The rest of cc-luma-view-system.c is not converted yet, so only this patch's own lines are checked."""
        left = [line for line in self.added.splitlines()
                if "i18n: ignore" not in line and re.search(r'"[A-Z][a-z]+ [a-z][^"]*"', re.sub(r'(?:N?_|N?C_) ?\([^)]*\)', "", line))]
        self.assertEqual(left, [])

    def test_the_date_on_the_clock_can_be_reordered(self):
        self.assertIn('g_date_time_format (t, _("%A, %B %-d, %Y"))', self.added)

    def test_the_names_in_a_date_follow_the_words(self):
        """g_date_time_format() takes them from the formats: English words with Polish formats were half Polish."""
        self.assertIn("newlocale (LC_TIME_MASK, words == pattern", self.later)
        self.assertIn('dated (t, N_("%A, %B %-d, %Y"))', self.later)

    def test_money_is_made_with_the_locales_characters(self):
        self.assertIn("newlocale (mask | LC_CTYPE_MASK, id", self.later)

    def test_cities_come_from_the_time_zone_catalog(self):
        self.assertIn('dgettext (GETTEXT_PACKAGE "-timezones", zone)', self.added)

    def test_samples_are_translated_outside_their_own_locale(self):
        self.assertIn('g_dpgettext2 (NULL, "Format", value)', self.added)


if __name__ == "__main__":
    unittest.main()
