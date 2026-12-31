# SPDX-License-Identifier: Apache-2.0
"""The Sync page in Settings can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"App", "Appearance", "Cancel", "Computer", "Devices", "Keyboard", "Remove", "Resume", "Settings", "today", "yesterday"}
CONTEXTS = {"Day in a sentence", "Device type", "Hop", "Saved windows", "Sync", "Sync device", "Sync storage"}
PAGES = {"shell/cc-luma-live-sync.c", "shell/cc-luma-view-sync.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsSyncPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0182-lumaui-sync-page-translatable.patch").read_text(encoding="utf-8")
        later = (PATCHES / "0183-settings-sync-says-what-is-synced.patch").read_text(encoding="utf-8")
        cls.later = "\n".join(line[1:] for line in later[:later.index("diff --git a/shell/test-")].splitlines()
                              if re.match(r"\+(?!\+\+)", line))
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line)) + "\n" + cls.later
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        self.assertGreater(len(texts), 150)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        plurals = set(re.findall(r'^msgid_plural "(.+)"$', catalog, re.M))
        # What the whole series leaves in the page: a later patch may say a thing in other words.
        texts = {text for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES and marked}
        self.assertGreater(len(texts), 200)
        self.assertEqual([text for text in sorted(texts - GNOME - CONTEXTS - plurals) if not polish.get(text)], [])

    def test_polish_errors_fit_a_phone(self):
        """An error is one line in a message at the bottom; about 43 letters fit at 360 px."""
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        errors = {text for line in self.added.splitlines() if "g_set_error" in line or "g_error_new" in line
                  for text in re.findall(r'\b_\("([^"]+)"\)', line)}
        self.assertGreater(len(errors), 1)
        for text in errors:
            with self.subTest(text=text):
                polish = re.search(rf'^msgid "{re.escape(text)}"\nmsgstr "(.+)"$', catalog, re.M)[1]
                self.assertLessEqual(len(polish), 43)

    def test_dbus_names_stay_english(self):
        self.assertIn('hop_property ("Sessions")', self.added)
        self.assertNotRegex(self.added, r'(hop_call|hop_property|sync_call) \([^;]*_\("')

    def test_the_note_follows_the_service(self):
        """Wi-Fi networks and marked passwords sync (sync.py, PHASE_ONE); browsing doesn't. Then the note has to say so."""
        service = (ROOT / "src/luma-connect-sync/luma_connect_sync/sync.py").read_text(encoding="utf-8")
        today = re.search(r"^PHASE_ONE = \{(.+?)\}", service, re.M)[1]
        self.assertIn('"wifi"', today)
        self.assertIn('"passwords"', today)
        self.assertNotIn('"browser"', today)
        self.assertIn("Wi-Fi networks and some app passwords sync too.", self.marked)

    def test_app_data_is_for_computers(self):
        service = (ROOT / "src/luma-connect-sync/luma_connect_sync/sync.py").read_text(encoding="utf-8")
        self.assertRegex(service, r'(?m)^APP_DATA_CLASSES = \{"computer"\}$')
        self.assertIn('g_str_equal (klass, "computer")', self.later)

    def test_counts_have_plural_forms(self):
        for text in ("%u app · %s", "%u window · %s", "%u device · end-to-end encrypted", "Synced %d hour ago"):
            with self.subTest(text=text):
                self.assertIn(f'ngettext ("{text}"', self.added)


if __name__ == "__main__":
    unittest.main()
