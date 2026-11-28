# SPDX-License-Identifier: MPL-2.0
import json
import os
import re
import unittest

from luma_cast import compose

TOKENS = next((p for p in (os.path.join(os.path.dirname(__file__), "design-tokens.json"),
                           os.path.join(os.path.dirname(__file__), "..", "..", "config", "shared", "design-tokens.json"))
               if os.path.exists(p)), None)


def parse_shadow(text):
    layers = []
    for part in text.split("),"):
        numbers = re.findall(r"-?\d*\.?\d+", part)
        y, blur, spread = (float(numbers[1]), float(numbers[2]), float(numbers[3])) if len(numbers) >= 8 else (
            float(numbers[1]), float(numbers[2]), 0.0)
        layers.append((y, blur, spread, float(numbers[-1])))
    return layers


class ComposeTest(unittest.TestCase):
    def test_fit_window_margin_and_upscale_cap(self):
        rect, scale = compose.fit_window(900, 600, 1920, 1080)
        self.assertAlmostEqual(scale, 1.5)
        self.assertEqual((rect.w, rect.h), (1350, 900))
        big, s2 = compose.fit_window(2880, 1800, 1920, 1080)
        margin = round(1080 * 0.04)
        self.assertEqual(big.y, margin)
        self.assertLess(s2, 1)

    @unittest.skipIf(TOKENS is None, "design tokens not available")
    def test_elevation_matches_design_tokens(self):
        with open(TOKENS) as handle:
            tokens = json.load(handle)
        self.assertEqual(tokens["radius"]["window"], compose.WINDOW_RADIUS)
        for scheme in ("light", "dark"):
            expected = parse_shadow(tokens["window_elevation"][scheme]["shadow"])
            actual = [tuple(float(v) for v in layer) for layer in compose.ELEVATION[scheme]["layers"]]
            self.assertEqual(len(expected), len(actual))
            for e, a in zip(expected, actual):
                self.assertEqual(e, a, scheme)
            stroke = float(re.findall(r"\d*\.\d+", tokens["window_elevation"][scheme]["stroke"])[-1])
            self.assertAlmostEqual(stroke, compose.ELEVATION[scheme]["stroke"])

    def test_content_bounds_drops_padding_and_client_shadow(self):
        W, H = 200, 120
        buf = bytearray(W * H * 4)
        for y in range(H):
            for x in range(W):
                i = (y * W + x) * 4
                inside = 30 <= x < 130 and 20 <= y < 80
                if inside:
                    cx, cy = min(max(x, 36), 123), min(max(y, 26), 73)
                    inside = (x - cx) ** 2 + (y - cy) ** 2 <= 36
                if inside:
                    buf[i + 3] = 255
                elif 24 <= x < 136 and 14 <= y < 90:
                    buf[i + 3] = 120
        self.assertEqual(compose.content_bounds(bytes(buf), W, H), (30, 20, 100, 60))
        self.assertIsNone(compose.content_bounds(bytes(W * H * 4), W, H))

    def test_uniforms_structure(self):
        rect, scale = compose.fit_window(900, 600, 1920, 1080)
        text = compose.shader_uniforms(1920, 1080, rect, (0, 0, 1, 1), 900, 600, scale, 1.0, "dark")
        self.assertTrue(text.startswith("uniforms, "))
        self.assertIn("l2_blur=(float)120.000000", text)

    def test_slideshow_picks_current_image(self):
        import tempfile
        xml = """<background><starttime><year>2020</year><month>1</month><day>1</day><hour>0</hour>
        <minute>0</minute><second>0</second></starttime>
        <static><duration>43200.0</duration><file>/day.png</file></static>
        <static><duration>43200.0</duration><file>/night.png</file></static></background>"""
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as handle:
            handle.write(xml)
        import time
        begin = time.mktime((2020, 1, 1, 0, 0, 0, 0, 0, -1))
        self.assertEqual(compose.resolve_slideshow(handle.name, begin + 3600), "/day.png")
        self.assertEqual(compose.resolve_slideshow(handle.name, begin + 50000), "/night.png")
        os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main()
