# SPDX-License-Identifier: Apache-2.0
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from luma_android.engine import (
    HOST_GESTURE_STRIP_LOGICAL_PX,
    CommandResult,
    WaydroidEngine,
    host_bar_logical_px,
    host_safe_bar_logical_px,
    host_status_bar_px,
)


class StatusBarInsetHeight(unittest.TestCase):
    def test_touch_presentations_use_the_scaled_top_bar(self):
        self.assertEqual(host_status_bar_px("handheld", "3.000000"), 102)
        self.assertEqual(host_status_bar_px("tablet", "2"), 68)

    def test_gesture_strip_scales_like_the_top_bar(self):
        self.assertEqual(
            host_status_bar_px("handheld", "3.000000", HOST_GESTURE_STRIP_LOGICAL_PX), 84)

    def test_desktop_keeps_no_inset(self):
        self.assertEqual(host_status_bar_px("desktop", "3.000000"), 0)
        self.assertEqual(
            host_status_bar_px("desktop", "3.000000", HOST_GESTURE_STRIP_LOGICAL_PX), 0)

    def test_unknown_scale_falls_back_to_logical_height(self):
        for scale in ("", "nan", "0", "-2"):
            self.assertEqual(host_status_bar_px("handheld", scale), 34)


class ShellPublishedBarHeights(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bars.json"
            if text is not None:
                path.write_text(text, encoding="utf-8")
            return host_bar_logical_px(path)

    def test_published_heights_are_used(self):
        self.assertEqual(self.read(json.dumps({"schema": 1, "mode": "mobile", "top": 44, "bottom": 28})), (44, 28))

    def read_safe(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bars.json"
            path.write_text(text, encoding="utf-8")
            return host_safe_bar_logical_px(path)

    def test_safe_heights_include_cutout_clearance(self):
        self.assertEqual(self.read_safe(json.dumps({
            "schema": 1, "top": 44, "bottom": 28, "safeTop": 93, "safeBottom": 39,
        })), (93, 39))

    def test_safe_heights_never_shrink_the_visible_bar_reservation(self):
        self.assertEqual(self.read_safe(json.dumps({
            "schema": 1, "top": 44, "bottom": 28, "safeTop": 20, "safeBottom": 10,
        })), (44, 28))
        self.assertEqual(self.read_safe(json.dumps({
            "schema": 1, "top": 44, "bottom": 28,
        })), (44, 28))

    def test_invalid_safe_heights_fall_back_to_visible_bars(self):
        for key, value in (("safeTop", "93"), ("safeTop", True),
                           ("safeBottom", -1), ("safeBottom", 257)):
            published = {"schema": 1, "top": 44, "bottom": 28, key: value}
            self.assertEqual(self.read_safe(json.dumps(published)), (44, 28))

    def test_desktop_publishes_no_chrome_over_apps(self):
        self.assertEqual(self.read(json.dumps({"schema": 1, "mode": "desktop", "top": 0, "bottom": 0})), (0, 0))

    def test_missing_or_invalid_files_fall_back(self):
        for text in (None, "", "{bad", "[]", json.dumps({"schema": 2, "top": 44, "bottom": 28}),
                     json.dumps({"schema": 1, "top": "44", "bottom": 28}),
                     json.dumps({"schema": 1, "top": True, "bottom": 28}),
                     json.dumps({"schema": 1, "top": -1, "bottom": 28}),
                     json.dumps({"schema": 1, "top": 44})):
            self.assertEqual(self.read(text), (34, 28), text)


class StatusBarInsetProperty(unittest.TestCase):
    def run_sync(self, device_class, scale, status, nav, published=(34, 28)):
        engine = WaydroidEngine("waydroid")
        replies = {
            "waydroid.display_scale": scale,
            "persist.luma.status_bar_px": status,
            "persist.luma.nav_bar_px": nav,
        }

        def fake_run(*arguments, **_):
            if arguments[:2] == ("prop", "get"):
                return CommandResult(replies[arguments[2]] + "\n", "", 0)
            return CommandResult("", "", 0)

        with patch.object(engine, "_run", side_effect=fake_run) as run, \
                patch("luma_android.engine.host_safe_bar_logical_px", return_value=published):
            engine.sync_host_bar_insets(device_class)
        return [c for c in run.call_args_list if c.args[:2] == ("prop", "set")]

    def test_handheld_publishes_physical_bar_heights(self):
        self.assertEqual(self.run_sync("handheld", "3.000000", "", ""), [
            call("prop", "set", "persist.luma.status_bar_px", "102", timeout=30),
            call("prop", "set", "persist.luma.nav_bar_px", "84", timeout=30),
        ])

    def test_desktop_publishes_zero(self):
        self.assertEqual(self.run_sync("desktop", "1.000000", "102", "84"), [
            call("prop", "set", "persist.luma.status_bar_px", "0", timeout=30),
            call("prop", "set", "persist.luma.nav_bar_px", "0", timeout=30),
        ])

    def test_unchanged_heights_are_not_rewritten(self):
        self.assertEqual(self.run_sync("handheld", "3.000000", "102", "84"), [])

    def test_the_shells_published_heights_reach_android(self):
        self.assertEqual(self.run_sync("handheld", "3.000000", "102", "84", published=(44, 28)), [
            call("prop", "set", "persist.luma.status_bar_px", "132", timeout=30),
        ])

    def test_safe_cutout_insets_reach_android_without_changing_the_shell_bar(self):
        self.assertEqual(self.run_sync("handheld", "3.000000", "132", "84", published=(93, 39)), [
            call("prop", "set", "persist.luma.status_bar_px", "279", timeout=30),
            call("prop", "set", "persist.luma.nav_bar_px", "117", timeout=30),
        ])

    def test_only_the_changed_height_is_written(self):
        self.assertEqual(self.run_sync("tablet", "2", "68", ""), [
            call("prop", "set", "persist.luma.nav_bar_px", "56", timeout=30),
        ])


if __name__ == "__main__":
    unittest.main()
