# SPDX-License-Identifier: Apache-2.0
"""No packaged settings may name a keyboard layout: a default there hides the one chosen in setup."""
import configparser
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECTION = "org/gnome/desktop/input-sources"


def keyfiles():
    yield from sorted((ROOT / "config/mobile").glob("*.dconf"))
    yield from sorted(p for p in (ROOT / "config/desktop/dconf/db").glob("*.d/*") if p.is_file())


class HandheldKeyboardDefault(unittest.TestCase):
    def test_no_layout_is_named(self):
        files = list(keyfiles())
        self.assertIn("luma-shell-handheld.dconf", [p.name for p in files])
        for path in files:
            with self.subTest(path=path.relative_to(ROOT)):
                parser = configparser.RawConfigParser(strict=True)
                parser.read_string(path.read_text())
                self.assertNotIn(SECTION, parser.sections())


if __name__ == "__main__":
    unittest.main()
