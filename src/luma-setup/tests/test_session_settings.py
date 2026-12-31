# SPDX-License-Identifier: Apache-2.0
"""The setup session's own settings: the on-screen keyboard where no keyboard is attached."""
import ast
import sys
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


class Session:
    """The session's bus: the Shell's idle time, and a session manager that hands out one lock at a time."""
    def __init__(self):
        self.idle, self.lock, self.asked = 0, None, []

    def call_sync(self, name, _path, _interface, method, arguments, *_rest):
        if method == "GetIdletime":
            return system.GLib.Variant("(t)", (self.idle * 1000,))
        self.asked.append((name, method, *arguments.unpack()))
        if method == "Inhibit":
            self.lock = 77
            return system.GLib.Variant("(u)", (77,))
        assert arguments.unpack() == (self.lock,)
        self.lock, self.idle = None, 0      # Mutter's idle time begins anew when a lock goes (meta-idle-monitor.c)
        return system.GLib.Variant("()", ())


@unittest.skipIf(system is None, "needs GLib")
class ScreenStaysOn(unittest.TestCase):
    def setUp(self):
        self.session = Session()
        self.screen = system.ScreenOn("org.projectluma.Setup", "Set up this Luma", self.session)

        self.clock = 1000.0

    def lit(self, on_battery, minutes):
        self.clock += 36_000
        self.session.idle = minutes * 60
        with mock.patch.object(self.screen, "on_battery", return_value=on_battery), \
                mock.patch.object(self.screen, "now", lambda: self.clock):
            self.assertTrue(self.screen.look())     # and looks again
        return self.session.lock is not None

    def test_the_session_manager_is_asked_once(self):
        self.assertTrue(self.lit(False, 0))
        self.assertTrue(self.lit(False, 5))
        self.assertEqual(self.session.asked, [("org.gnome.SessionManager", "Inhibit", "org.projectluma.Setup", 0, "Set up this Luma", 8)])

    def test_on_power_it_stays_on_for_good(self):
        self.assertTrue(self.lit(False, 0))
        self.assertTrue(self.lit(False, 600))

    def test_a_laptop_left_on_battery_goes_dark(self):
        self.assertTrue(self.lit(True, 0))
        self.assertTrue(self.lit(True, 14))
        self.assertFalse(self.lit(True, 15))
        self.assertFalse(self.lit(True, 300))
        self.assertTrue(self.lit(True, 0), "somebody is back")
        self.assertFalse(self.lit(True, 20))
        self.assertTrue(self.lit(False, 20), "plugged in")

    def test_the_lock_that_goes_is_nobodys_touch(self):
        """Eight hours at the setup with Mutter's own idle time: dark once, and it stays dark."""
        lit = []
        with mock.patch.object(self.screen, "on_battery", return_value=True), \
                mock.patch.object(self.screen, "now", lambda: self.clock):
            for _look in range(8 * 180):
                self.screen.look()
                lit.append(self.session.lock is not None)
                self.clock += 20
                self.session.idle += 20
            self.assertEqual(lit.count(True), 45)
            self.assertFalse(any(lit[45:]))
            self.session.idle = 3
            self.screen.look()
        self.assertIsNotNone(self.session.lock, "somebody is back")

    def test_when_nobody_can_say_it_counts_as_battery(self):
        self.assertTrue(self.lit(None, 1))
        self.assertFalse(self.lit(None, 20))

    def test_no_session_bus_is_no_error(self):
        with mock.patch.object(system.Gio, "bus_get_sync", side_effect=system.GLib.Error("none")):
            system.keep_screen_on("org.projectluma.Setup", "")


@unittest.skipIf(system is None, "needs GLib")
class TheSetupAsks(unittest.TestCase):
    """app.py really makes both calls, and only where they belong."""
    def activate(self, posture, **state):
        from luma_setup import app, sheet, welcome
        window = mock.Mock(pages=[])
        with mock.patch.object(app.system, "show_keyboard") as keyboard, \
                mock.patch.object(app.system, "keep_screen_on") as screen, \
                mock.patch.object(sheet, "posture", return_value=posture), \
                mock.patch.object(sheet, "SetupWindow", return_value=window), \
                mock.patch.dict(sys.modules, {"luma_setup.sheet_tv": mock.Mock(SetupTVWindow=lambda *_: window)}), \
                mock.patch.object(welcome, "WelcomeWindow", return_value=window), \
                mock.patch.object(welcome, "carry_accessibility"), \
                mock.patch.object(app, "initial_setup"):
            setup = app.SetupApplication()
            for name, value in state.items():
                setattr(setup, name, value)
            setup.do_activate()
        window.present.assert_called_once_with()
        return keyboard.call_count, screen.call_count

    def test_desktop_phone_and_tv(self):
        from luma_setup.sheet import Posture
        self.assertEqual(self.activate(Posture.DESKTOP), (1, 1))
        self.assertEqual(self.activate(Posture.PHONE), (1, 1))
        self.assertEqual(self.activate(Posture.TV), (0, 1))

    def test_the_steps_after_the_sign_in_leave_the_persons_settings_alone(self):
        from luma_setup.sheet import Posture
        self.assertEqual(self.activate(Posture.DESKTOP, welcome=mock.Mock()), (0, 0))


class TheSetupAsksInItsSource(unittest.TestCase):
    """The same where there is no GTK, as in the package's build."""
    def test_both_calls_are_in_do_activate(self):
        source = ast.parse((Path(__file__).resolve().parents[1] / "luma_setup/app.py").read_text())
        activate = next(node for node in ast.walk(source)
                        if isinstance(node, ast.FunctionDef) and node.name == "do_activate")
        called = [ast.unparse(node.func) for node in ast.walk(activate) if isinstance(node, ast.Call)]
        self.assertEqual([called.count(name) for name in ("system.show_keyboard", "system.keep_screen_on")], [1, 1])


if __name__ == "__main__":
    unittest.main()
