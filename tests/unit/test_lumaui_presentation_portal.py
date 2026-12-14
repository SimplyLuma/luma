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

from luma_appkit.context import (  # noqa: E402
    AppContext, InputMode, PresentationMode, context_from_session,
)
from luma_appkit.session_context import session_facts  # noqa: E402

PORTAL = {"mode": "mobile", "presentation": "mobile", "status-height": 44,
          "gesture-height": 28, "touchscreen": True}
SHELL = {"Presentation": "tablet", "Posture": "tablet",
         "InputCapabilities": {"touchscreen": False}}
DESKTOP = AppContext(PresentationMode.WINDOWED, InputMode.POINTER, "desktop")


class Sources(unittest.TestCase):
    def test_portal_first(self):
        self.assertEqual(session_facts(PORTAL, SHELL),
                         ("mobile", {"touchscreen": True}, "mobile", 44, 28))

    def test_portal_without_touch_takes_the_shells(self):
        portal = {k: v for k, v in PORTAL.items() if k != "touchscreen"}
        self.assertEqual(session_facts(portal, SHELL)[1], {"touchscreen": False})

    def test_shell_without_portal(self):
        self.assertEqual(session_facts({}, SHELL),
                         ("tablet", {"touchscreen": False}, "tablet", 0, 0))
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
        mode, capabilities, posture, status, gesture = session_facts(
            dict(PORTAL, mode="tablet", presentation="tablet"), None)
        context = context_from_session(DESKTOP, mode, capabilities, posture,
                                       status_height=status, gesture_height=gesture)
        self.assertEqual((context.device_class, context.status_height, context.gesture_height),
                         ("tablet", 44, 28))
        self.assertIs(context.presentation, PresentationMode.FULLSCREEN)
        self.assertIs(context.input_mode, InputMode.TOUCH)


if __name__ == "__main__":
    unittest.main()
