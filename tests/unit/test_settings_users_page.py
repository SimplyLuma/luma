# SPDX-License-Identifier: Apache-2.0
"""Settings' Users and Luma account pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"Add", "Password", "Remove", "Remove %s?", "Username", "Users"}
CONTEXTS = {"Account type", "Fingerprint", "Password", "Person", "User"}
PAGES = {"shell/cc-luma-live-users.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsUsersPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shell = lambda name: (PATCHES / name).read_text(encoding="utf-8").split("diff --git a/shell/test-luma-view.c")[0]
        text = lambda name, sign: [line[1:] for line in shell(name).splitlines()
                                   if line.startswith(sign) and not line.startswith(sign * 3)]
        # 0177 words some of the texts again
        later = "0177-settings-remove-person-keeps-files.patch"
        gone = set(text(later, "-"))
        kept = [line for line in text("0176-lumaui-users-translatable.patch", "+") if line not in gone]
        # 0179 asks before a reset
        cls.asks = "\n".join(text("0179-settings-reset-asks-wellbeing-week.patch", "+"))
        cls.added = "\n".join(kept + text(later, "+") + [cls.asks])
        cls.marked = {text for _first, _last, text, marked in check.c_strings(cls.added) if marked}

    def test_every_text_is_marked(self):
        texts = [(text, marked) for _patch, _line, target, text, marked in
                 check.series_c_strings(sorted(PATCHES.glob("0*.patch"))) if target in PAGES]
        self.assertGreater(len(texts), 5)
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
        """An error is one line in a message at the bottom; about 43 letters fit at 360 px, in English too."""
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8")
        errors = {text for line in self.added.splitlines() if "g_set_error" in line or "g_error_new" in line
                  for text in re.findall(r'\b_\("([^"]+)"\)', line)}
        self.assertGreater(len(errors), 6)
        for text in errors:
            with self.subTest(text=text):
                polish = re.search(rf'^msgid "{re.escape(text)}"\nmsgstr "(.+)"$', catalog, re.M)[1]
                self.assertLessEqual(len(polish), 43)
                self.assertLessEqual(len(text), 43)

    def test_every_text_of_the_live_pages_is_marked(self):
        """The rest of cc-luma-view-system.c is not converted yet, so only this patch's own lines are checked."""
        left = [line for line in self.added.splitlines()
                if "i18n: ignore" not in line and re.search(r'"[A-Z][a-z]+ [a-z][^"]*"', re.sub(r'(?:_|C_|ngettext) ?\([^)]*\)', "", line))]
        self.assertEqual(left, [])

    def test_removing_a_person_keeps_their_files(self):
        """The question's option deletes the files, and it starts switched off (GtkCheckButton's default)."""
        self.assertIn('_("Delete their files too"));', self.added)
        self.assertIn("json_node_init_boolean (json_node_alloc (), !checked);", self.added)

    def test_a_password_reset_is_asked_first(self):
        """The button only asks; the reset itself hangs on the question's answer."""
        clicked = self.asks.split("static void live_reset_clicked")[1]
        self.assertIn("luma_destructive_dialog_ask", clicked)
        self.assertNotIn("users.reset", clicked)

    def test_the_number_of_others_has_plural_forms(self):
        self.assertIn('ngettext ("You and %u other", "You and %u others", n)', self.added)


if __name__ == "__main__":
    unittest.main()
