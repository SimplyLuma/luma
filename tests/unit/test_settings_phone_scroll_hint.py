#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The CSS that 0129-lumaui-phone-scroll-hint-fade.patch adds to Settings must parse under GTK 4 and
use only colours the shared appkit token sheets define. Needs no display. It cannot show the fade on screen."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

try:
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
except (ImportError, ValueError):
    Gtk = None

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
TOKENS = ROOT / "src/luma-platform/appkit"
HINT = (PATCHES / "0129-lumaui-phone-scroll-hint-fade.patch").read_text()


def added_css() -> str:
    return "\n".join(line[1:] for line in HINT.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def defined_colours() -> set[str]:
    names: set[str] = set()
    for sheet in TOKENS.glob("*.css"):
        names.update(re.findall(r"@define-color (luma_\w+)", sheet.read_text()))
    return names


@unittest.skipIf(Gtk is None, "PyGObject with GTK 4 is not installed")
class PhoneScrollHintCssTests(unittest.TestCase):
    def test_added_css_parses_without_errors(self):
        errors: list[str] = []
        provider = Gtk.CssProvider()
        provider.connect("parsing-error", lambda _p, _section, error: errors.append(error.message))

        provider.load_from_string("\n".join(f"@define-color {n} #000000;" for n in defined_colours())
                                  + "\n" + added_css())

        self.assertEqual(errors, [])

    def test_added_css_uses_only_defined_colours(self):
        used = set(re.findall(r"@(luma_\w+)", added_css()))

        self.assertTrue(used, "the rule should use a Settings colour")
        self.assertLessEqual(used, defined_colours())


if __name__ == "__main__":
    unittest.main()
