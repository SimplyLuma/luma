# SPDX-License-Identifier: Apache-2.0
"""Settings' Bluetooth page can be translated, and Polish covers it."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"Bluetooth", "Cancel", "Connected", "Not connected"}
CONTEXTS = {"Bluetooth device", "Device type"}
PAGES = {"shell/cc-luma-bluetooth.c", "shell/cc-luma-live-bluetooth.c", "shell/cc-luma-view-bluetooth.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsBluetoothPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0152-lumaui-bluetooth-translatable.patch").read_text(encoding="utf-8")
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        self.assertGreater(len(texts), 50)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        self.assertGreater(len(self.marked), 45)
        for text in self.marked - GNOME - CONTEXTS:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_errors_are_whole_sentences(self):
        self.assertIn('_("Could not connect")', self.added)
        self.assertNotIn("Could not %s", self.added)

    def test_words_with_another_meaning_elsewhere_have_a_context(self):
        for text in ('C_("Bluetooth device", "Forget %s?")', 'NC_("Device type", "Watch")', 'NC_("Device type", "Display")'):
            with self.subTest(text=text):
                self.assertIn(text, self.added)

    def test_a_device_kind_stays_english_in_the_model(self):
        # The TV's Remotes page looks for some of them; the Bluetooth page translates what it shows.
        patch = (PATCHES / "0153-lumaui-bluetooth-kind-in-the-model.patch").read_text(encoding="utf-8")
        self.assertIn("+    if (g_str_has_prefix (icon, faces[i].prefix)) { *lucide = faces[i].lucide; *kind = faces[i].kind; return; }", patch)
        self.assertIn('*kind = NC_("Device type", "Device");', patch)
        self.assertEqual(patch.count("kind_text (d)"), 2)
        remotes = (PATCHES / "0091-lumaui-tv-pages.patch").read_text(encoding="utf-8")
        kinds = re.search(r"const kinds\[\] = \{ (.+), NULL \}", remotes)[1]
        for kind in re.findall(r'"([^"]+)"', kinds):
            with self.subTest(kind=kind):
                self.assertIn(f'NC_("Device type", "{kind}")', self.added + patch)


if __name__ == "__main__":
    unittest.main()
