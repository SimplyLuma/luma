# SPDX-License-Identifier: Apache-2.0
"""A round menu toggle's name has room for one long word, and the toggle keeps its column.

Names wrap between words only, so a word wider than the label is cut on both
sides. Polish "przeszkadzać" (Do Not Disturb) is 66px at the label's 11px
Figtree.
"""
import math
import re
import unittest
from pathlib import Path

SHEET = Path(__file__).resolve().parents[2] / "src/luma-shell-presentation/optionsSurface.css"
PANEL = ".popup-menu-content.quick-settings.luma-studio-options.lumaui-shell-options"
LONG_WORD = 66
COLUMNS = 4


def lengths(selector, name):
    css = re.sub(r"/\*.*?\*/", "", SHEET.read_text(encoding="utf-8"), flags=re.S)
    found = None
    for selectors, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
        if f"{PANEL}{selector}" in (s.strip() for s in selectors.split(",")):
            value = re.search(rf"(?:^|[;\s]){name}:\s*([^;]+)", body)
            found = value.group(1) if value else found
    return [int(n) for n in re.findall(r"(\d+)(?:px)?", found)]


class QuickOptionNameWidth(unittest.TestCase):
    def test_a_long_word_fits_and_the_toggle_keeps_its_column(self):
        label, = lengths(" .lumaui-round-disclosure .quick-toggle-title", "max-width")
        gap, = lengths(" .lumaui-round-disclosure-row", "spacing")
        chevron, = lengths(" .lumaui-round-disclosure-icon", "icon-size")
        side = lengths(" .lumaui-round-disclosure", "padding")[1]
        panel, = lengths("", "width")
        between, = lengths(" .lumaui-toggle-row", "spacing")
        column = math.ceil((panel - (COLUMNS - 1) * between) / COLUMNS)
        self.assertGreaterEqual(label, LONG_WORD)
        self.assertLessEqual(label + gap + chevron + 2 * side, column)


if __name__ == "__main__":
    unittest.main()
