# SPDX-License-Identifier: Apache-2.0
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_strings", ROOT / "tools/i18n/check_strings.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

SOURCE = '''
"""Module docstring is not UI."""
import logging
log = logging.getLogger("x")
__all__ = ("Setup", "Zone")
HEAD = N_("Set up this Luma")

def page(ssid):
    log.info("Joined the network %s", ssid)
    if ssid == "Other network":
        raise ValueError("Bad network name")
    label(_("Time zone"))
    label("Choose a photo")
    button("Done", css_classes=["su-bt"])
    label("Luma")  # i18n: ignore
    return {"Title key": 1}, _("Password for {network}").format(network=ssid)
'''

PATCH = """--- a/js/ui/panel.js
+++ b/js/ui/panel.js
@@ -1,3 +1,5 @@
 const keep = 'Context line';
+const label = new St.Label({text: _('Quick Options')});
+button.set_label('Open Depot');
+log('Panel rebuilt');
--- a/src/shell-app.c
+++ b/src/shell-app.c
@@ -1 +1,2 @@
+g_message ("Not JavaScript");
"""


class CheckStrings(unittest.TestCase):
    def test_human_text(self):
        for text in ("Done", "Choose a photo", "Password for {network}", "Weak. Try 8 or more characters."):
            self.assertTrue(check.looks_human(text), text)
        for text in ("su-bt", "org.projectluma.Setup", "/usr/share", "LANG", "startup: style", "x", "en_US.UTF-8"):
            self.assertFalse(check.looks_human(text), text)

    def test_python_marked_and_unmarked(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.py"
            path.write_text(SOURCE, encoding="utf-8")
            found = check.python_strings(path)
        unmarked = sorted(text for _line, text, marked in found if not marked)
        marked = sorted(text for _line, text, marked in found if marked)
        self.assertEqual(unmarked, ["Choose a photo", "Done"])
        self.assertEqual(marked, ["Password for {network}", "Set up this Luma", "Time zone"])

    def test_python_fstring_is_read_whole(self):
        source = ('def page(n, account):\n'
                  '    label(f"{n} app{\'s\' if n != 1 else \'\'}")\n'
                  '    label(f"@{account}")\n'
                  '    log.info(f"{n} apps chosen")\n')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.py"
            path.write_text(source, encoding="utf-8")
            found = check.python_strings(path)
        self.assertEqual([(line, marked) for line, _text, marked in found], [(2, False)])

    def test_patch_added_js_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "0001-x.patch"
            path.write_text(PATCH, encoding="utf-8")
            found = check.patch_strings(path)
        self.assertEqual(sorted((text, marked) for _line, text, marked in found),
                         [("Open Depot", False), ("Quick Options", True)])

    def test_code_between_literals_is_not_text(self):
        for text in ("), position: 0.5, islands: [", " ? weather.value : ", ").filter(Boolean).pop() ?? "):
            self.assertFalse(check.looks_human(text), text)

    def test_listed_components_pass(self):
        self.assertEqual(check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
