# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.presentation through the Settings portal (ADR-058).

What matters: the keys follow ShellState1 and the Shell's bars; a change is
announced once per changed key; a mode switch is a change; nothing is claimed
when the Shell's state is unknown; only Luma's namespace is answered, so the
GNOME backend keeps its own.
"""

import json
import tempfile
import unittest
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib  # noqa: E402

from luma_portal import presentation  # noqa: E402
from luma_portal.presentation import NAMESPACE, NOT_FOUND  # noqa: E402

TABLET = {"Presentation": "tablet", "Posture": "tablet", "InputCapabilities": {"touchscreen": True}}
BARS = {"schema": 1, "mode": "tablet", "top": 44, "bottom": 28}


class Invocation:
    def __init__(self):
        self.value = None
        self.error = None

    def return_value(self, value):
        self.value = value

    def return_dbus_error(self, name, message):
        self.error = name

    def return_error_literal(self, _domain, _code, message):
        self.error = message


class Connection:
    def __init__(self):
        self.signals = []
        self.call = None

    def register_object(self, _path, _iface, call, _get, _set):
        self.call = call
        return 1

    def emit_signal(self, _destination, _path, interface, name, parameters):
        self.signals.append((interface, name, parameters.unpack()))


def keys(settings):
    return {key: value.unpack() for key, value in settings.items()}


class Settings(unittest.TestCase):
    def test_tablet_keys(self):
        self.assertEqual(keys(presentation.presentation_settings(TABLET, BARS)), {
            "mode": "tablet", "presentation": "tablet",
            "status-height": 44, "gesture-height": 28, "touchscreen": True})

    def test_types_are_the_contract(self):
        settings = presentation.presentation_settings(TABLET, BARS)
        self.assertEqual({k: v.get_type_string() for k, v in settings.items()}, {
            "mode": "s", "presentation": "s", "status-height": "u",
            "gesture-height": "u", "touchscreen": "b"})

    def test_tv_is_a_mode_over_the_presentation(self):
        settings = keys(presentation.presentation_settings(
            {"Presentation": "desktop", "Posture": "tv"}, None))
        self.assertEqual((settings["mode"], settings["presentation"]), ("tv", "desktop"))

    def test_desktop_has_no_insets_even_with_a_stale_file(self):
        settings = keys(presentation.presentation_settings({"Presentation": "desktop"}, BARS))
        self.assertEqual((settings["status-height"], settings["gesture-height"]), (0, 0))

    def test_desktop_displays_beside_a_tablet(self):
        settings = presentation.presentation_settings(dict(TABLET, DesktopOutputs=["DP-2", 3]), BARS)
        self.assertEqual(settings["desktop-outputs"].get_type_string(), "as")
        self.assertEqual(keys(settings)["desktop-outputs"], ["DP-2"])
        self.assertEqual(keys(settings)["mode"], "tablet")
        # An older Shell does not say.
        self.assertNotIn("desktop-outputs", presentation.presentation_settings(TABLET, BARS))

    def test_unknown_shell_claims_nothing(self):
        self.assertEqual(presentation.presentation_settings(None, BARS), {})
        self.assertEqual(presentation.presentation_settings({"Presentation": "car"}, BARS), {})

    def test_unknown_touch_is_left_out(self):
        self.assertNotIn("touchscreen", presentation.presentation_settings(
            {"Presentation": "mobile", "InputCapabilities": {}}, BARS))

    def test_bad_bars_are_zero(self):
        settings = keys(presentation.presentation_settings(
            {"Presentation": "mobile"}, {"schema": 1, "top": -3, "bottom": True}))
        self.assertEqual((settings["status-height"], settings["gesture-height"]), (0, 0))

    def test_bars_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bars.json"
            self.assertIsNone(presentation.read_bars(path))
            path.write_text(json.dumps(BARS))
            self.assertEqual(presentation.read_bars(path)["top"], 44)
            path.write_text(json.dumps({"schema": 2, "top": 1}))
            self.assertIsNone(presentation.read_bars(path))
            path.write_text("{")
            self.assertIsNone(presentation.read_bars(path))
        self.assertEqual(presentation.bars_path({"XDG_RUNTIME_DIR": "/run/user/7"}),
                         Path("/run/user/7/luma-shell/bars.json"))

    def test_namespace_filter(self):
        for patterns in ([], [""], [NAMESPACE], ["org.projectluma.*"], ["org.*", "x"]):
            self.assertTrue(presentation.namespace_requested(patterns), patterns)
        for patterns in (["org.gnome.*"], ["org.freedesktop.appearance"], ["org.projectluma"]):
            self.assertFalse(presentation.namespace_requested(patterns), patterns)


class Backend(unittest.TestCase):
    def setUp(self):
        self.connection = Connection()
        self.backend = presentation.PresentationSettings(
            self.connection, "/org/freedesktop/portal/desktop",
            bars=Path("/nonexistent/bars.json"), watch=False)

    def call(self, method, signature, *args):
        invocation = Invocation()
        self.connection.call(None, ":1.9", "/org/freedesktop/portal/desktop",
                             "org.freedesktop.impl.portal.Settings", method,
                             GLib.Variant(signature, args), invocation)
        return invocation

    def changed(self):
        for interface, name, (namespace, _key, _value) in self.connection.signals:
            self.assertEqual((interface, name, namespace),
                             ("org.freedesktop.impl.portal.Settings", "SettingChanged", NAMESPACE))
        return {key: value for _i, _n, (_ns, key, value) in self.connection.signals}

    def test_read_all_and_read(self):
        self.backend.update(shell=TABLET, bars=BARS)
        everything = self.call("ReadAll", "(as)", []).value.unpack()[0]
        self.assertEqual(everything[NAMESPACE]["mode"], "tablet")
        self.assertEqual(self.call("ReadAll", "(as)", ["org.gnome.*"]).value.unpack(), ({},))
        self.assertEqual(self.call("Read", "(ss)", NAMESPACE, "status-height").value.unpack(), (44,))
        self.assertEqual(self.call("Read", "(ss)", NAMESPACE, "nope").error, NOT_FOUND)
        # Other namespaces fall through to the GNOME backend.
        self.assertEqual(self.call("Read", "(ss)", "org.freedesktop.appearance",
                                   "color-scheme").error, NOT_FOUND)

    def test_no_shell_answers_empty(self):
        self.assertEqual(self.call("ReadAll", "(as)", [NAMESPACE]).value.unpack(), ({},))
        self.assertEqual(self.call("Read", "(ss)", NAMESPACE, "mode").error, NOT_FOUND)

    def test_mode_switch_emits_changed_keys_once(self):
        self.backend.update(shell=TABLET, bars=BARS)
        self.assertEqual(self.changed(), {"mode": "tablet", "presentation": "tablet",
                                          "status-height": 44, "gesture-height": 28,
                                          "touchscreen": True})
        self.connection.signals.clear()
        self.backend.update(shell=TABLET, bars=BARS)
        self.assertEqual(self.connection.signals, [])
        # Tablet to desktop: the Shell writes 0/0 after the switch.
        self.backend.update(shell=dict(TABLET, Presentation="desktop", Posture="desktop",
                                       InputCapabilities={"touchscreen": False}))
        self.assertEqual(self.changed(), {"mode": "desktop", "presentation": "desktop",
                                          "status-height": 0, "gesture-height": 0,
                                          "touchscreen": False})
        # Insets go out before the mode they belong to.
        self.assertEqual(self.connection.signals[-1][2][1], "mode")
        self.connection.signals.clear()
        self.backend.update(bars={"schema": 1, "mode": "desktop", "top": 0, "bottom": 0})
        self.assertEqual(self.connection.signals, [])
        self.backend.update(shell=dict(TABLET, Presentation="desktop", Posture="tv",
                                       InputCapabilities={"touchscreen": False}))
        self.assertEqual(self.changed(), {"mode": "tv"})

    def test_client_fullscreen_only_from_a_shell_that_says_so(self):
        self.backend.update(shell=TABLET, bars=BARS)
        self.assertNotIn("client-fullscreen", self.backend.settings)
        self.connection.signals.clear()
        self.backend.update(bars=dict(BARS, clientFullscreen=True))
        self.assertEqual(self.changed(), {"client-fullscreen": True})
        self.backend.update(bars=dict(BARS, clientFullscreen="yes"))
        self.assertNotIn("client-fullscreen", self.backend.settings)

    def test_a_display_attached_and_removed_changes_one_key(self):
        self.backend.update(shell=dict(TABLET, DesktopOutputs=[]), bars=BARS)
        for outputs in (["DP-2"], []):
            self.connection.signals.clear()
            self.backend.update(shell=dict(TABLET, DesktopOutputs=outputs))
            self.assertEqual(self.changed(), {"desktop-outputs": outputs})

    def test_bars_change_alone(self):
        self.backend.update(shell={"Presentation": "mobile"}, bars=BARS)
        self.connection.signals.clear()
        self.backend.update(bars=dict(BARS, top=52))
        self.assertEqual(self.changed(), {"status-height": 52})

    def test_calls_wait_for_the_shell(self):
        backend = presentation.PresentationSettings(
            self.connection, "/org/freedesktop/portal/desktop",
            bars=Path("/nonexistent/bars.json"), watch=False)
        backend._ready = False
        invocation = self.call("ReadAll", "(as)", [NAMESPACE])
        self.assertIsNone(invocation.value)
        backend.update(shell=TABLET, bars=BARS)
        backend._set_ready()
        self.assertEqual(invocation.value.unpack()[0][NAMESPACE]["status-height"], 44)


if __name__ == "__main__":
    unittest.main()
