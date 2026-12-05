# SPDX-License-Identifier: Apache-2.0
"""libadwaita draws ordinary buttons as a LumaUI window draws them (patch 0047)."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/libadwaita"
BUTTONS = "0047-luma-lumaui-buttons.patch"
TOKENS = json.loads((ROOT / "config/shared/design-tokens.json").read_text(encoding="utf-8"))
APPKIT = ROOT / "src/luma-platform/appkit"


def added(name: str) -> str:
    text = (PATCHES / name).read_text(encoding="utf-8")
    return "\n".join(line[1:] for line in text.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def block(css: str, opener: str) -> str:
    start = css.index(opener)
    depth, i = 0, css.index("{", start)
    for j in range(i, len(css)):
        depth += {"{": 1, "}": -1}.get(css[j], 0)
        if depth == 0:
            return css[start:j + 1]
    raise ValueError(opener)


def kit_colour(sheet: str, name: str) -> str:
    text = (APPKIT / sheet).read_text(encoding="utf-8")
    return re.search(rf"@define-color luma_{name} ([^;]+);", text).group(1)


class LumaUIButtonsTest(unittest.TestCase):
    def setUp(self):
        self.patch = added(BUTTONS)

    def test_series_carries_the_patch(self):
        spec = (PATCHES / "0000-luma-fedora-spec.patch").read_text(encoding="utf-8")
        listed = re.findall(r"^\+Patch\d+:\s+(\S+)$", spec, re.M)
        self.assertEqual(listed[-1], BUTTONS)
        self.assertIn(f"patches/libadwaita/{BUTTONS}",
                      (ROOT / "scripts/packages/build-libadwaita.sh").read_text(encoding="utf-8"))
        self.assertIn(BUTTONS, (PATCHES / "README.md").read_text(encoding="utf-8"))

    def test_state_values_are_the_tokens(self):
        root = block(self.patch, ":root {")
        dark = block(root, "@media (prefers-color-scheme: dark)")
        light = root[:root.index("@media")]
        for appearance, css in (("light", light), ("dark", dark)):
            for token in ("muted", "line", "hover", "selected"):
                value = TOKENS[appearance][token]
                self.assertIn(f"--luma-{token}: {value};", css, (appearance, token))
                self.assertEqual(kit_colour("luma-appkit-tokens.css" if appearance == "light"
                                            else "luma-appkit-dark-tokens.css", token), value)
            ring = TOKENS["lumaui"]["colors"][appearance]["focus_ring"]
            self.assertIn(f"--luma-focus-ring: {ring};", css, appearance)

    def test_high_contrast_follows_the_kit_sheet(self):
        hc = block(block(self.patch, ":root {"), "@media (prefers-contrast: more)")
        sheet = "luma-appkit-high-contrast-tokens.css"
        self.assertEqual(TOKENS["lumaui"]["colors"]["high_contrast"]["focus_ring"], "@accent_color")
        self.assertIn("--luma-focus-ring: var(--accent-color);", hc)
        self.assertEqual(kit_colour(sheet, "muted"), "@window_fg_color")
        self.assertIn("--luma-muted: var(--window-fg-color);", hc)
        self.assertEqual(kit_colour(sheet, "line"), "@window_fg_color")
        self.assertIn("--luma-line: var(--window-fg-color);", hc)
        self.assertEqual(kit_colour(sheet, "hover"), "alpha(@window_fg_color, 0.12)")
        self.assertIn("--luma-hover: color-mix(in srgb, var(--window-fg-color) 12%, transparent);", hc)
        self.assertEqual(kit_colour(sheet, "selected"), "@accent_bg_color")
        self.assertIn("--luma-selected: var(--accent-bg-color);", hc)

    def test_buttons_use_the_foundations(self):
        css = self.patch
        self.assertIn("font-size: 13px;\n    letter-spacing: 0;", css)
        self.assertIn("&:hover {\n    background-color: var(--luma-hover);", css)
        self.assertIn("&:active {\n    background-color: var(--luma-selected);", css)
        self.assertIn("outline-color: var(--luma-focus-ring);\n    outline-offset: 2px;", css)
        self.assertIn("filter: opacity(0.4);", css)
        self.assertIn("filter: opacity(0.35);", css)
        icon = block(css, "&.image-button {")
        for line in ("min-width: 28px;", "min-height: 28px;", "padding: 0;", "border-radius: 10px;",
                     "background-color: transparent;", "color: var(--luma-muted);",
                     "box-shadow: inset 0 0 0 1px var(--luma-line);"):
            self.assertIn(line, icon)

    def test_no_public_name_is_removed(self):
        text = (PATCHES / BUTTONS).read_text(encoding="utf-8")
        removed = [line for line in text.splitlines() if line.startswith("-") and not line.startswith("---")]
        self.assertEqual(removed, [])


if __name__ == "__main__":
    unittest.main()
