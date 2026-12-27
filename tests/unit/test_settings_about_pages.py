# SPDX-License-Identifier: Apache-2.0
"""Settings' About and System details pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"About", "Graphics", "Memory", "Model", "Processor", "Storage", "System"}
PAGES = {"shell/cc-luma-live-system.c", "shell/cc-luma-view-system.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsAboutPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = "".join((PATCHES / name).read_text(encoding="utf-8") for name in (
            "0189-lumaui-about-translatable.patch", "0190-settings-about-shows-all-of-it.patch"))
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}
        cls.polish = (PATCHES / "po/pl.po").read_text(encoding="utf-8")

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        self.assertGreater(len(texts), 100)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        polish = dict(re.findall(r'^msgid "(.+)"\nmsgstr "(.*)"$', self.polish, re.M))
        self.assertGreater(len(self.marked), 20)
        for text in self.marked - GNOME:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_facts_are_translated_on_the_page_and_copied_in_english(self):
        self.assertIn("live_vl (v, g, _(live_facts[i].label), live_facts[i].key, TRUE);", self.added)
        self.assertNotIn('"%s: %s\\n", _(', self.added)
        # Sizes follow the language too: "31,1 GiB" is "31.1 GiB" in the report.
        for key in ("sys.en.mem", "sys.en.disk"):
            self.assertEqual(self.added.count(f'"{key}"'), 3)  # the adapter, the page, its test


if __name__ == "__main__":
    unittest.main()
