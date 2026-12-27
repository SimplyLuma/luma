# SPDX-License-Identifier: Apache-2.0
"""Settings' Sharing, Remote Desktop and Secure Shell pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"Command", "Password", "Remote Desktop", "Secure Shell", "Sharing"}
CONTEXTS = {"Remote desktop", "Secure Shell"}
# 0187 says these another way: what is open, and to whom
REPLACED = {
    "Music, videos and photos, for TVs and speakers",
    "Remote control is locked",
    "Sign in to this computer when nobody is using it",
    "The password rule is locked",
}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsSharingPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        patch = (PATCHES / "0186-lumaui-sharing-remote-ssh-translatable.patch").read_text(encoding="utf-8")
        later = (PATCHES / "0187-settings-sharing-says-what-is-open.patch").read_text(encoding="utf-8")
        cls.later = "\n".join(line[1:] for line in later[:later.index("diff --git a/shell/test-")].splitlines()
                              if re.match(r"\+(?!\+\+)", line))
        cls.added = "\n".join(line[1:] for line in patch.splitlines() if re.match(r"\+(?!\+\+)", line)) + "\n" + cls.later
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked} - REPLACED
        cls.polish = (PATCHES / "po/pl.po").read_text(encoding="utf-8")

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target == "shell/cc-luma-live-sharing.c"]
        self.assertGreater(len(texts), 3)
        self.assertEqual([text for text, marked in texts if not marked], [])

    def test_polish_has_every_text(self):
        polish = dict(re.findall(r'^msgid "(.+)"\nmsgstr "(.*)"$', self.polish, re.M))
        self.assertGreater(len(self.marked), 30)
        for text in self.marked - GNOME - CONTEXTS - {"On", "Off"}:
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))

    def test_on_and_off_agree_with_what_they_describe(self):
        for context, on, off in ("Remote desktop", "Włączony", "Wyłączony"), ("Secure Shell", "Włączona", "Wyłączona"):
            for text, polish in ("On", on), ("Off", off):
                with self.subTest(context=context, text=text):
                    self.assertIn(f'C_("{context}", "{text}")', self.added)
                    self.assertIn(f'msgctxt "{context}"\nmsgid "{text}"\nmsgstr "{polish}"', self.polish)

    def test_polish_errors_fit_a_phone(self):
        """An error is one line in a message at the bottom; about 43 letters fit at 360 px."""
        errors = {text for line in self.added.splitlines() if re.search("g_set_error|g_error_new|sharing_status|couldn’t be", line)
                  for text in re.findall(r'\b_\("([^"]+)"\)', line)} - REPLACED
        self.assertGreater(len(errors), 5)
        for text in errors:
            with self.subTest(text=text):
                polish = re.search(rf'^msgid "{re.escape(text)}"\nmsgstr "(.+)"$', self.polish, re.M)[1]
                self.assertLessEqual(len(polish), 43)
                self.assertLessEqual(len(text), 43)

    def test_the_command_has_the_name_other_devices_know(self):
        self.assertIn('strchr (host, \'.\') ? "" : ".local"', self.later)


if __name__ == "__main__":
    unittest.main()
