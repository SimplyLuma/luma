# SPDX-License-Identifier: Apache-2.0
"""Settings' Privacy & Security pages can be translated, and Polish covers them."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
# GNOME's own catalog has these
GNOME = {"15 minutes", "Camera", "Forever", "Location", "Microphone", "Never", "Off", "On", "Privacy & Security", "Thunderbolt"}
CONTEXTS = {"Recent files", "Trash"}
PAGES = {"panels/privacy/camera/cc-camera-page.c", "panels/privacy/cc-privacy-panel.c",
         "panels/privacy/location/cc-location-page.c", "panels/privacy/screen/cc-screen-page.c",
         "shell/cc-luma-live-privacy.c", "shell/cc-luma-live-security.c", "shell/cc-luma-permissions.c",
         "shell/cc-luma-privacy.c", "shell/cc-luma-view-live-lock.c", "shell/cc-luma-view-live-permission.c",
         "shell/cc-luma-view-privacy.c"}
SPEC = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


class SettingsPrivacyPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = lambda name, sign: "\n".join(line[1:] for line in (PATCHES / name).read_text(encoding="utf-8").splitlines()
                                            if line.startswith(sign) and not line.startswith(sign * 3))
        # 0175 words some of the errors again and adds the times with a unit
        later = "0175-settings-privacy-refused-switch-units-errors.patch"
        gone = set(text(later, "-").splitlines())
        kept = [line for line in text("0173-lumaui-privacy-translatable.patch", "+").splitlines() if line not in gone]
        cls.added = "\n".join(kept) + "\n" + text(later, "+")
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

    def test_security_values_stay_english_in_the_model(self):
        self.assertIn('sb = flags & FLAG_SUCCESS ? N_("On") : N_("Off");', self.added)
        self.assertIn('tpm = N_("Version 2.0");', self.added)
        self.assertIn('_("Secure Boot"), _(sb)', self.added)
        self.assertIn('"TPM", _(tpm)', self.added)


if __name__ == "__main__":
    unittest.main()
