# SPDX-License-Identifier: Apache-2.0
"""Settings' Nearby pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
GNOME = {"None"}  # GNOME's own catalog has it
PAGES = {"shell/cc-luma-live-nearby.c", "shell/cc-luma-view-nearby.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsNearbyPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = [(text, marked) for _patch, _line, target, text, marked in
                     check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        cls.polish = (PATCHES / "po/pl.po").read_text(encoding="utf-8")

    def test_every_text_is_marked(self):
        self.assertGreater(len(self.texts), 40)
        self.assertEqual([text for text, marked in self.texts if not marked and check.looks_human(text)], [])

    def test_polish_has_every_text(self):
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".+"\n)?msgstr(?:\[0\])? "(.*)"$', self.polish, re.M))
        template = (PATCHES / "po/luma-gnome-control-center.pot").read_text(encoding="utf-8")
        texts = set()
        for name in ("0191-lumaui-nearby-translatable.patch", "0192-settings-nearby-says-who-can-send.patch"):
            patch = (PATCHES / name).read_text(encoding="utf-8")
            added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line))
            texts |= {text for _first, _last, text, marked in check.c_strings(added) if marked}
        # What 0192 says in other words is gone from the template.
        texts = {text for text in texts if f'msgid "{text}"' in template or text in GNOME}
        self.assertGreater(len(texts), 40)
        for text in texts - GNOME - {"%u devices"}:  # the plural of "%u device"
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_the_device_is_named_in_whole_sentences(self):
        texts = {text for text, _marked in self.texts}
        for sentence in ("Who can see {}", "{} can’t be seen", "They can find {} when it’s set to Everyone"):
            for device in ("this phone", "this computer", "%s"):
                with self.subTest(sentence=sentence, device=device):
                    text = sentence.format(device)
                    self.assertIn(text[0].upper() + text[1:], texts)


if __name__ == "__main__":
    unittest.main()
