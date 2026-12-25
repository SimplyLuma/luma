# SPDX-License-Identifier: Apache-2.0
"""Exercise the keyboard backlight timer without devices, real sleeps or key data."""

import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

light = runpy.run_path(str(Path(__file__).with_name("luma-titan2e-key-light")))


class KeyLightTest(unittest.TestCase):
    def test_idle_extension_wakeup_and_close(self):
        events = iter([([7], [], []), ([], [], []), ([7], [], []), ([7], [], [])])
        led = Mock()
        with (
            patch("time.monotonic", side_effect=[0, 0, 10, 10, 30, 31]),
            patch("select.select", side_effect=events) as wait,
            patch("os.read", side_effect=[b"x", b"x", b""]) as read,
        ):
            light["illuminate"](7, led, 5, 12)
        # Activity during the first interval starts a fresh interval with no
        # duplicate LED write. While dark, wait indefinitely for the next event.
        self.assertEqual([c.args[3] for c in wait.call_args_list], [12, 12, None, 11])
        self.assertEqual(
            [c.args[0] for c in led.write_text.call_args_list], ["5", "0", "5", "0"]
        )
        self.assertEqual(read.call_count, 3)

    def test_interruption_turns_light_off(self):
        led = Mock()
        with (
            patch("select.select", side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            light["illuminate"](7, led, 2, 3)
        self.assertEqual([c.args[0] for c in led.write_text.call_args_list], ["2", "0"])

    def test_reject_invalid_settings_before_opening_keyboard(self):
        for level, seconds in [(0, 1), (13, 1), (5, 0), (5, 301)]:
            with (
                self.subTest(level=level, seconds=seconds),
                patch.dict(
                    "os.environ",
                    KEY_LIGHT_LEVEL=str(level),
                    KEY_LIGHT_SECONDS=str(seconds),
                ),
                patch.object(Path, "read_text", return_value="12"),
                patch.object(Path, "open") as keyboard,
                self.assertRaises(SystemExit),
            ):
                light["main"]()
            keyboard.assert_not_called()

    def test_wrong_input_is_never_read(self):
        with (
            patch.dict("os.environ", KEY_LIGHT_LEVEL="5", KEY_LIGHT_SECONDS="12"),
            patch.object(Path, "read_text", side_effect=["12", "External keyboard"]),
            patch.object(Path, "open"),
            patch("os.fstat", return_value=Mock(st_rdev=0)),
            patch("os.read") as read,
            patch.object(Path, "write_text") as write,
            self.assertRaisesRegex(SystemExit, "Unexpected input device"),
        ):
            light["main"]()
        read.assert_not_called()
        write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
