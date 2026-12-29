# SPDX-License-Identifier: Apache-2.0
"""Settings' pages for the permissions of apps can be translated, and Polish covers them."""
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"App", "Camera", "Cancel", "Devices", "Location", "Microphone", "Network", "Notifications", "Remove", "Screen",
         "Search", "Sounds", "Today", "Yesterday"}
CONTEXTS = {"App", "Folder"}
PAGES = {"shell/cc-luma-layer-shell.c", "shell/cc-luma-live-app-permissions.c", "shell/cc-luma-live-layer-shell.c",
         "shell/cc-luma-view-app-permissions.c", "shell/cc-luma-view-app-windows.c", "shell/cc-luma-view-layer-shell.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsAppPermissions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0171-lumaui-app-permissions-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        self.assertGreater(len(texts), 30)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 30)
        plurals = set(re.findall(r'ngettext \("[^"]+", "([^"]+)"', self.added))
        for text in self.marked - GNOME - CONTEXTS - plurals:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_polish_errors_fit_a_phone(self):
        """An error is one line in a message at the bottom; about 43 letters fit at 360 px."""
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        errors = {text for line in self.added.splitlines() if "g_set_error" in line or "g_error_new" in line
                  for text in re.findall(r'\b_\("([^"]+)"\)', line)}
        self.assertGreater(len(errors), 2)
        for text in errors:
            with self.subTest(text=text):
                polish = re.search(rf'^msgid "{re.escape(text)}"\nmsgstr "(.+)"$', catalog, re.M)[1]
                self.assertLessEqual(len(polish), 43)

    def test_values_of_the_service_stay_english(self):
        for value in ('g_strcmp0 (origin, "Built in")', 'g_strcmp0 (note, "refused, offered once")',
                      'g_str_equal (verb, "Asked")'):
            with self.subTest(value=value):
                self.assertIn(value, self.added)

    def test_every_permission_of_the_structure_has_words(self):
        structure = "\n".join(path.read_text(encoding="utf-8") for path in sorted(PATCHES.glob("0*.patch")))
        words = re.findall(r'"CFPERM":\s*(\{.*?\})', structure)
        self.assertTrue(words)
        for key, (title, line) in json.loads(words[-1]).items():
            with self.subTest(key=key):
                self.assertIn(f'{{ "{key}", N_("{title}"), N_("{line}") }}', self.added)


if __name__ == "__main__":
    unittest.main()
