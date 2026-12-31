# SPDX-License-Identifier: Apache-2.0
"""The setup session's own settings: the on-screen keyboard where no keyboard is attached."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from luma_setup import system
except (ImportError, ValueError):  # no GLib bindings on this machine
    system = None

POWER_KEYS = "I:1\nE:ID_INPUT=1\nE:ID_INPUT_KEY=1\n"
TOUCH = "I:2\nE:ID_INPUT=1\nE:ID_INPUT_TOUCHSCREEN=1\n"
KEYBOARD = "I:3\nE:ID_INPUT=1\nE:ID_INPUT_KEY=1\nE:ID_INPUT_KEYBOARD=1\n"


@unittest.skipIf(system is None, "needs GLib")
class OnScreenKeyboard(unittest.TestCase):
    def attached(self, *devices: str) -> bool:
        with tempfile.TemporaryDirectory() as folder:
            for number, text in enumerate(devices, 64):
                Path(folder, f"c13:{number}").write_text(text)
            return system.keyboard_attached(folder)

    def test_a_phone_has_none(self):
        self.assertFalse(self.attached(POWER_KEYS, TOUCH))
        self.assertFalse(self.attached())

    def test_a_laptop_has_one(self):
        self.assertTrue(self.attached(POWER_KEYS, TOUCH, KEYBOARD))

    def test_the_setting_follows(self):
        for attached in (False, True):
            settings = mock.Mock()
            with mock.patch.object(system, "_settings", return_value=settings), \
                    mock.patch.object(system, "keyboard_attached", return_value=attached):
                system.show_keyboard()
            settings.set_boolean.assert_called_once_with("screen-keyboard-enabled", not attached)


@unittest.skipIf(system is None, "needs GLib")
class ScreenStaysOn(unittest.TestCase):
    def test_the_session_manager_is_asked(self):
        with mock.patch.object(system.Gio, "bus_get_sync") as bus:
            system.keep_screen_on("org.projectluma.Setup", "Set up this Luma")
        name, _path, _interface, method, arguments = bus.return_value.call.call_args.args[:5]
        self.assertEqual((name, method), ("org.gnome.SessionManager", "Inhibit"))
        self.assertEqual(arguments.unpack(), ("org.projectluma.Setup", 0, "Set up this Luma", 8))

    def test_no_session_bus_is_no_error(self):
        with mock.patch.object(system.Gio, "bus_get_sync", side_effect=system.GLib.Error("none")):
            system.keep_screen_on("org.projectluma.Setup", "")


if __name__ == "__main__":
    unittest.main()
