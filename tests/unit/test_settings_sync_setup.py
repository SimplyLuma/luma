# SPDX-License-Identifier: Apache-2.0
"""The windows that set up Sync in Settings can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has it
GNOME = {"Cancel"}
CONTEXTS = {"Sync", "Sync device"}
TARGET = "shell/cc-luma-view-sync.c"
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsSyncSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patch = (PATCHES / "0180-lumaui-sync-setup-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in cls.patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_the_windows_have_no_unmarked_words(self):
        added = [(target, line) for path in sorted(PATCHES.glob("0*.patch"))
                 for target, line in self.added_lines(path)]
        old = {line for target, line in added if target == TARGET and re.search(r'(sheet_button|heading) \(.*"[A-Z]', line)}
        removed = {line[1:] for line in self.patch.splitlines() if line.startswith("-") and not line.startswith("---")}
        unmarked = [line for line in old - removed
                    if any(not marked and re.search(r"[A-Z][a-z]", text)
                           for _first, _last, text, marked in check.c_strings(line))]
        self.assertGreater(len(old), 20)
        self.assertEqual(unmarked, [])

    @staticmethod
    def added_lines(path):
        target = None
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("+++ "):
                target = line[4:].split("\t")[0].removeprefix("b/")
            elif line.startswith("+"):
                yield target, line[1:]

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 45)
        for text in self.marked - GNOME - CONTEXTS:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_the_error_fits_a_phone(self):
        """An error is one line in a message at the bottom; about 43 letters fit at 360 px."""
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        polish = re.search(r'^msgid "Luma Connect Sync isn’t running as itself."\nmsgstr "(.+)"$', catalog, re.M)[1]
        self.assertLessEqual(len(polish), 43)


if __name__ == "__main__":
    unittest.main()
