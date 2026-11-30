# SPDX-License-Identifier: Apache-2.0
"""The dark floating fills in optionsSurface.css are the kit's.

St has no custom properties, so the sheet states each fill literally; this
holds it to `lumaui.shell_material.*.fill_dark` in
config/shared/design-tokens.d/shell-materials.json (Design Center
mockups/desktop/shell.css: .pop and --fl-fill).
"""

from __future__ import annotations

import json
import pathlib
import re
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
TOKENS = REPO_ROOT / "config/shared/design-tokens.d/shell-materials.json"
SHEET = REPO_ROOT / "src/luma-shell-presentation/optionsSurface.css"

RULES = {
    "pop": ".popup-menu-content.quick-settings.luma-studio-options.lumaui-shell-options",
    "island": ".lumaui-floating-material.luma-surface-dark",
}


def rule_body(css: str, selector: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for match in re.finditer(r"([^{}]+)\{([^}]*)\}", css):
        selectors = [s.strip() for s in match.group(1).split(",")]
        if selector in selectors:
            return match.group(2)
    raise AssertionError(f"no rule for {selector}")


def compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


class ShellMaterialFillTest(unittest.TestCase):
    def test_dark_fills_match_tokens(self) -> None:
        tokens = json.loads(TOKENS.read_text())["lumaui"]["shell_material"]
        css = SHEET.read_text()
        for key, selector in RULES.items():
            body = rule_body(css, selector)
            fill = re.search(r"background-color:\s*([^;]+);", body)
            self.assertIsNotNone(fill, selector)
            self.assertEqual(compact(fill.group(1)), compact(tokens[key]["fill_dark"]), selector)


if __name__ == "__main__":
    unittest.main()
