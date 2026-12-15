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

    def test_listed_components_pass(self):
        self.assertEqual(check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
