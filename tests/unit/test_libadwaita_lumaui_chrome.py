# SPDX-License-Identifier: Apache-2.0
"""libadwaita draws the LumaUI window (lumaui-toolkit.css, v70)."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/libadwaita"
FRAME = "0044-luma-lumaui-window-frame.patch"
ROW = "0045-luma-lumaui-title-row.patch"
IDENTITY = "0046-luma-lumaui-window-identity.patch"

TOKENS = json.loads((ROOT / "config/shared/design-tokens.json").read_text(encoding="utf-8"))["lumaui"]
WINDOW = TOKENS["window"]
COLORS = TOKENS["colors"]


def added(name: str) -> str:
    """The lines a patch adds, joined as the resulting source reads."""
    text = (PATCHES / name).read_text(encoding="utf-8")
    return "\n".join(line[1:] for line in text.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def flat(css: str) -> str:
    return " ".join(css.split())


def kit_stacks() -> dict[str, str]:
    """The kit's --sh-win + --rim per appearance, with its colour tokens filled in."""
    toolkit = (ROOT / "src/luma-platform/appkit/lumaui-toolkit.css").read_text(encoding="utf-8")
    frame = toolkit[toolkit.index("/* The frame: 20 round"):toolkit.index("/* Frost:")]
    stacks = {}
    for appearance, css in zip(("light", "dark"), re.findall(r"box-shadow: (.*?);", frame, re.S)):
        css = flat(css).replace(", inset 0 0 0 1px @luma_window_rim_ring", "")
        stacks[appearance] = re.sub(r"@luma_(\w+)", lambda m: COLORS[appearance][m.group(1)], css)
    return stacks


class LibadwaitaLumaUIChromeTests(unittest.TestCase):
    def test_series_carries_the_three_patches(self):
        spec = (PATCHES / "0000-luma-fedora-spec.patch").read_text(encoding="utf-8")
        build = (ROOT / "scripts/packages/build-libadwaita.sh").read_text(encoding="utf-8")
        readme = (PATCHES / "README.md").read_text(encoding="utf-8")
        listed = re.findall(r"^\+Patch\d+:\s+(\S+)$", spec, re.M)
        start = listed.index(FRAME)
        self.assertEqual(listed[start:start + 3], [FRAME, ROW, IDENTITY])
        self.assertEqual(listed, sorted(listed))
        for name in (FRAME, ROW, IDENTITY):
            self.assertTrue((PATCHES / name).is_file(), name)
            self.assertIn(f"patches/libadwaita/{name}", build)
            self.assertIn(name, readme)

    def test_frame_is_the_kit_frame(self):
        frame = flat(added(FRAME))
        self.assertIn(f"border-radius: {WINDOW['radius']}px;", frame)
        for appearance, stack in kit_stacks().items():
            self.assertIn(f"box-shadow: {stack};", frame, appearance)
        # One elevation for active and inactive; only full screen drops it.
        self.assertIn("&, &:backdrop { box-shadow:", frame)
        self.assertIn("&.fullscreen:backdrop { box-shadow: none;", frame)
        self.assertNotIn(".maximized", frame)
        self.assertNotIn(".tiled", frame)

    def test_title_row_is_the_kit_row(self):
        row = added(ROW)
        height, control = WINDOW["title_height"], WINDOW["control_size"]
        # The row box leaves libadwaita's 34px of room (a 34px entry or view
        # switcher fits); the 30px buttons and controls take the rest as
        # margin, so they sit centred, 8px from the top and the bottom.
        inset, margin = 6, 2
        self.assertEqual(inset + margin, (height - control) // 2)
        start, end = WINDOW["title_padding_start"], WINDOW["title_padding_end"]
        self.assertIn(f"min-height: {height}px;", row)
        self.assertIn(f"padding: {inset}px {end}px {inset}px {start}px;", row)
        self.assertIn(f"padding: {inset}px {start}px {inset}px {end}px;", row)
        self.assertIn(f"min-height: {control}px;\n        min-width: {control}px;\n"
                      f"        margin-top: {margin}px;\n        margin-bottom: {margin}px;", row)
        self.assertIn(f"margin: {margin}px 0;", row)
        self.assertIn(f"border-spacing: {WINDOW['identity_gap']}px;", row)
        self.assertNotIn("box-shadow: inset 0 -1px var(--headerbar-shade-color)", row)

    def test_row_inks_are_the_tokens(self):
        row = added(ROW)
        root = row[row.index(":root {"):row.index("\n}\n", row.index(":root {"))]
        light, dark = root.split("@media (prefers-color-scheme: dark)")
        for block, appearance in ((light, "light"), (dark, "dark")):
            colors = COLORS[appearance]
            for prop, token in (("window", "window_top"), ("ink", "frame_ink"), ("muted", "frame_muted"),
                                ("control-hover", "window_control_hover"), ("focus-ring", "focus_ring")):
                self.assertIn(f"--luma-chrome-{prop}: {colors[token]};", block, (appearance, prop))
        self.assertIn("background: var(--luma-chrome-window);", row)
        self.assertIn("background-color: var(--luma-chrome-window);", row)

    def test_window_controls_are_three_squares(self):
        row = flat(added(ROW))
        size, radius, gap = WINDOW["control_size"], WINDOW["control_radius"], WINDOW["control_gap"]
        # windowcontrols keeps its 2px spacing (patch context) once the island's 0 is gone.
        self.assertIn(f"\n   border-spacing: {gap}px;", (PATCHES / ROW).read_text(encoding="utf-8"))
        self.assertIn("\n-  border-spacing: 0;", (PATCHES / ROW).read_text(encoding="utf-8"))
        self.assertIn(f"min-width: {size}px; min-height: {size}px;", row)
        self.assertIn(f"&, &:backdrop {{ border-radius: {radius}px; background: none;", row)
        self.assertIn(f"-gtk-icon-size: {WINDOW['control_icon']}px;", row)
        close = COLORS["light"]
        self.assertIn(f"background-color: {close['window_close_hover']}; "
                      f"color: {close['window_close_hover_ink']};", row)
        self.assertIn(f"outline: {WINDOW['focus_ring_width']}px solid var(--luma-chrome-focus-ring); "
                      f"outline-offset: {WINDOW['focus_ring_offset']}px;", row)
        # The connected island is gone.
        self.assertNotIn("999px", row)
        self.assertNotIn("windowcontrols.luma-window-controls", row)

    def test_inactive_bars_keep_their_colour_in_dark(self):
        row = added(ROW)
        self.assertIn("@define-color headerbar_backdrop_color @headerbar_bg_color;", row)

    def test_identity_metrics_and_resolution(self):
        identity = added(IDENTITY)
        self.assertIn(f"font-size: {WINDOW['identity_name_size']}px;", identity)
        self.assertIn(f"font-weight: {WINDOW['identity_name_weight']};", identity)
        self.assertIn(f"letter-spacing: {WINDOW['identity_name_tracking']}px;", identity)
        self.assertIn(f"-gtk-icon-size: {WINDOW['identity_icon']}px;", identity)
        self.assertIn(f"-gtk-icon-size: {WINDOW['identity_chevron']}px;", identity)
        self.assertIn("box-shadow: 0 1px 2px rgba(0, 0, 0, 0.3);", identity)
        # Desktop entries only: an interpreter is never the program, and no
        # entry means no identity.
        self.assertIn("luma_is_interpreter (prgname)", identity)
        self.assertIn('"python3"', identity)
        self.assertIn("g_assert_cmpint (identity_nat, ==, 22);", identity)


if __name__ == "__main__":
    unittest.main()
