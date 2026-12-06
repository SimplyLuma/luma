# SPDX-License-Identifier: Apache-2.0
"""The GTK 3 theme draws the LumaUI window (lumaui-toolkit.css, v70)."""

import importlib.util
import math
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "tokens", ROOT / "scripts/developer/generate-luma-platform-tokens.py")
tokens = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tokens)


def gtk3_extents(stack: str) -> tuple[int, int, int, int]:
    """GTK 3's own arithmetic (gtkcssshadowsvalue.c, gtkcairoblur.c)."""
    left = top = right = bottom = 0
    for layer in stack.split("), "):
        if layer.startswith("inset"):
            continue
        x, y, blur, *spread = (float(v.removesuffix("px")) for v in
                               re.match(r"([-\d.]+(?:px)?) ([-\d.]+(?:px)?) ([-\d.]+(?:px)?)(?: ([-\d.]+px))? ",
                                        layer).groups() if v)
        spread = spread[0] if spread else 0
        clip = math.floor(blur * 1.5 * 3 * math.sqrt(2 * math.pi) / 4 + 0.5)
        left, right = max(left, math.ceil(clip + spread - x)), max(right, math.ceil(clip + spread + x))
        top, bottom = max(top, math.ceil(clip + spread - y)), max(bottom, math.ceil(clip + spread + y))
    return left, top, right, bottom


class Gtk3LumaUIChromeTests(unittest.TestCase):
    def test_shadow_is_the_v70_stack(self):
        toolkit = (ROOT / "src/luma-platform/appkit/lumaui-toolkit.css").read_text(encoding="utf-8")
        frame = toolkit[toolkit.index("/* The frame: 20 round"):toolkit.index("/* Frost:")]
        light, dark = re.findall(r"box-shadow: (.*?);", frame, re.S)
        for appearance, css in (("light", light), ("dark", dark)):
            layers = [" ".join(f"{v}px" if v else "0" for v in (x, y, blur))
                      + (f" {spread}px" if spread else "") + f" @luma_{role}"
                      for x, y, blur, spread, role in tokens.LUMAUI_WINDOW_SHADOW[appearance]]
            self.assertEqual(" ".join(css.split()).split(", inset")[0], ", ".join(layers))

    def test_gtk3_reserves_what_lumaui_reserves(self):
        self.assertEqual(gtk3_extents(tokens.gtk3_window_shadow("light")), (145, 95, 145, 195))
        self.assertEqual(gtk3_extents(tokens.gtk3_window_shadow("dark")), (109, 69, 109, 149))

    def test_theme_is_generated_and_complete(self):
        for name, appearance in (("gtk.css", "light"), ("gtk-dark.css", "dark")):
            css = (ROOT / "src/luma-shell-state" / name).read_text(encoding="utf-8")
            self.assertEqual(css, tokens.render_window_theme(3, appearance))
            for needle in ("border-radius: 20px", "min-height: 46px", "padding: 0 10px 0 14px",
                           "min-width: 30px", "border-radius: 9px", "font-size: 13.5px",
                           "letter-spacing: -0.135px", 'url("assets/lumaui-x-symbolic.svg")'):
                self.assertIn(needle, css)
            self.assertNotIn("15px", css)
            # Stock GTK 3 (Flatpak) paints nothing under a maximized title row.
            self.assertRegex(css, r"\.maximized headerbar\.titlebar,[^{]*\{\n  background-color: @luma_window_top;")
            # GTK 3 paints the window background as a square box over the decoration.
            self.assertRegex(css, r"\.background:backdrop \{\n(  .*;\n)*  border-radius: 0 0 20px 20px;")
            self.assertRegex(css, r"\.background\.maximized,[^{]*\.background\.fullscreen:backdrop \{\n  border-radius: 0;")
        common = (ROOT / "src/luma-shell-state/luma-common.css").read_text(encoding="utf-8")
        self.assertNotIn("border-radius: 15px;\n}\n\nheaderbar", common)
        self.assertNotIn(".titlebar button.titlebutton", common)

    def test_glyphs_use_gtk3_symbolic_strokes(self):
        for glyph in tokens.GTK3_GLYPHS:
            svg = (ROOT / f"src/luma-shell-state/gtk3-assets/lumaui-{glyph}-symbolic.svg").read_text(encoding="utf-8")
            prairie = (ROOT / f"assets/icon-theme/Prairie/symbolic/actions/lumaui-{glyph}-symbolic.svg").read_text(encoding="utf-8")
            self.assertIn('width="14" height="14" viewBox="0 0 24 24"', svg)
            self.assertIn('stroke-width="1.6"', svg)
            self.assertEqual(re.findall(r' d="([^"]+)"', svg), re.findall(r' d="([^"]+)"', prairie))
            self.assertEqual(svg.count('class="stroke"'), svg.count("<path"))

    def test_flatpak_extension_carries_the_installed_theme(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, main in (("Luma", "gtk.css"), ("Luma-dark", "gtk-dark.css")):
                out = Path(tmp) / name
                subprocess.run([ROOT / "scripts/depot/runtime/gtk3-theme-extension.sh", out, name], check=True)
                files = out / "files"
                self.assertEqual((files / "gtk.css").read_bytes(),
                                 (ROOT / "src/luma-shell-state" / main).read_bytes())
                self.assertTrue((files / "luma-common.css").is_file())
                self.assertTrue((files / "gtk-dark.css").is_file())
                self.assertEqual(sorted(p.name for p in (files / "assets").iterdir()),
                                 sorted(f"lumaui-{g}-symbolic.svg" for g in tokens.GTK3_GLYPHS))
                self.assertIn(f"name=org.gtk.Gtk3theme.{name}", (out / "metadata").read_text())

    def test_offline_baseline_carries_both_themes(self):
        spec = importlib.util.spec_from_file_location(
            "baseline_producer", ROOT / "scripts/depot/build-offline-baseline.py")
        producer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(producer)
        themes = {"org.gtk.Gtk3theme.Luma", "org.gtk.Gtk3theme.Luma-dark"}
        self.assertEqual({name for name, branch in producer.RUNTIMES.items() if branch == "3.22"}, themes)
        handoff = (ROOT / "image/luma-desktop/rootfs/usr/libexec/luma-app-baseline").read_text(encoding="utf-8")
        installer = (ROOT / "src/luma-installer/luma_installer/app_baseline.py").read_text(encoding="utf-8")
        for consumer in (handoff, installer):
            for name in themes:
                self.assertIn(f"'{name}'", consumer)


if __name__ == "__main__":
    unittest.main()
