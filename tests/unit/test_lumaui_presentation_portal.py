#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The appkit session's sources, in order (ADR-058): the Settings portal's
org.projectluma.presentation, then ShellState1, then the environment."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src/luma-platform/appkit"))

import gi  # noqa: E402

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk  # noqa: E402

from luma_appkit.context import (  # noqa: E402
    AppContext, InputMode, PresentationMode, context_from_session,
)
from luma_appkit.session_context import WindowOutputs, session_facts  # noqa: E402

PORTAL = {"mode": "mobile", "presentation": "mobile", "status-height": 44,
          "gesture-height": 28, "touchscreen": True}
SHELL = {"Presentation": "tablet", "Posture": "tablet",
         "InputCapabilities": {"touchscreen": False}}
DESKTOP = AppContext(PresentationMode.WINDOWED, InputMode.POINTER, "desktop")


class Sources(unittest.TestCase):
    def test_portal_first(self):
        self.assertEqual(session_facts(PORTAL, SHELL),
                         ("mobile", {"touchscreen": True}, "mobile", 44, 28, ()))

    def test_portal_without_touch_takes_the_shells(self):
        portal = {k: v for k, v in PORTAL.items() if k != "touchscreen"}
        self.assertEqual(session_facts(portal, SHELL)[1], {"touchscreen": False})

    def test_shell_without_portal(self):
        self.assertEqual(session_facts({}, SHELL),
                         ("tablet", {"touchscreen": False}, "tablet", 0, 0, ()))
        self.assertEqual(session_facts(None, SHELL)[0], "tablet")

    def test_neither_keeps_the_environment(self):
        self.assertIsNone(session_facts({}, None))
        self.assertIsNone(session_facts({"mode": "tablet"}, {}))

    def test_tv_mode_keeps_the_presentation(self):
        facts = session_facts(dict(PORTAL, mode="tv", presentation="desktop"), None)
        context = context_from_session(DESKTOP, *facts[:3])
        self.assertTrue(context.tv)
        self.assertIs(context.presentation, PresentationMode.WINDOWED)

    def test_client_fullscreen_needs_the_shells_word(self):
        self.assertFalse(context_from_session(DESKTOP, "tablet", {}).client_fullscreen)
        self.assertTrue(context_from_session(DESKTOP, "tablet", {}, client_fullscreen=True).client_fullscreen)

    def test_context_carries_the_insets(self):
        mode, capabilities, posture, status, gesture, _outputs = session_facts(
            dict(PORTAL, mode="tablet", presentation="tablet"), None)
        context = context_from_session(DESKTOP, mode, capabilities, posture,
                                       status_height=status, gesture_height=gesture)
        self.assertEqual((context.device_class, context.status_height, context.gesture_height),
                         ("tablet", 44, 28))
        self.assertIs(context.presentation, PresentationMode.FULLSCREEN)
        self.assertIs(context.input_mode, InputMode.TOUCH)


class Monitor:
    def __init__(self, connector):
        self.connector, self.valid = connector, True

    def get_connector(self):
        return self.connector

    def is_valid(self):
        return self.valid


class Emitter:
    def __init__(self):
        self.handlers = {}

    def connect(self, signal, handler):
        self.handlers[signal] = handler
        return signal

    def disconnect(self, signal):
        del self.handlers[signal]

    def emit(self, signal, *args):
        self.handlers[signal](self, *args)


class Surface(Emitter):
    state = 0

    def get_state(self):
        return self.state


class Window(Emitter):
    def __init__(self):
        super().__init__()
        self.surface = Surface()

    def get_realized(self):
        return False

    def get_surface(self):
        return self.surface


class DesktopDisplays(unittest.TestCase):
    """A display attached to a tablet keeps the Desktop form."""

    def setUp(self):
        self.tablet = context_from_session(
            DESKTOP, "tablet", {"touchscreen": True}, "tablet", status_height=52,
            gesture_height=28, desktop_outputs=["DP-2"])

    def test_sources_name_them(self):
        self.assertEqual(session_facts(dict(PORTAL, **{"desktop-outputs": ["DP-2"]}), SHELL)[5], ["DP-2"])
        self.assertEqual(session_facts({}, dict(SHELL, DesktopOutputs=["DP-2"]))[5], ["DP-2"])

    def test_only_tablet_has_them(self):
        for mode in ("desktop", "mobile"):
            context = context_from_session(DESKTOP, mode, {}, mode, desktop_outputs=["DP-2"])
            self.assertEqual(context.desktop_outputs, ())
            self.assertIs(context.on_outputs({"DP-2"}), context)

    def test_the_form_is_the_displays(self):
        self.assertIs(self.tablet.on_outputs({"eDP-1"}), self.tablet)
        self.assertIs(self.tablet.on_outputs(set()), self.tablet)
        for outputs in ({"DP-2"}, {"eDP-1", "DP-2"}, None):
            context = self.tablet.on_outputs(outputs)
            self.assertEqual((context.presentation, context.device_class, context.status_height,
                              context.gesture_height, context.input_mode),
                             (PresentationMode.WINDOWED, "desktop", 0, 0, InputMode.TOUCH))

    def test_a_window_follows_its_display(self):
        window, seen = Window(), []
        outputs = WindowOutputs(window, lambda: seen.append(outputs.connectors))
        panel, monitor = Monitor("eDP-1"), Monitor("DP-2")
        self.assertEqual(outputs.connectors, set())
        window.emit("realize")
        self.assertEqual(outputs.connectors, set(), "not configured: nothing is known")
        window.surface.state = Gdk.ToplevelState.FOCUSED
        window.surface.emit("notify::state", None)
        self.assertEqual(seen, [None], "not opened maximized: a window")
        window.surface.state |= Gdk.ToplevelState.FULLSCREEN
        self.assertEqual(outputs.connectors, set())
        window.surface.emit("enter-monitor", panel)
        window.surface.emit("leave-monitor", panel)
        self.assertEqual(outputs.connectors, {"eDP-1"}, "between two displays it keeps its form")
        window.surface.emit("enter-monitor", monitor)
        self.assertEqual(seen[1:], [{"eDP-1"}, {"DP-2"}])
        window.surface.emit("enter-monitor", panel)
        self.assertEqual(outputs.connectors, {"DP-2"}, "its shadow reaches the next display: it stays where it is")
        window.surface.emit("leave-monitor", panel)
        window.surface.emit("enter-monitor", panel)
        self.assertEqual(len(seen), 3)
        monitor.valid = False
        self.assertEqual(outputs.connectors, {"eDP-1"}, "an unplugged display is not left")
        window.emit("unrealize")
        self.assertEqual(window.surface.handlers, {})


if __name__ == "__main__":
    unittest.main()
