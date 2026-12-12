"""Maximized on a handheld: Mobile's window starts below the status bar, Tablet's under it."""
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from luma_appkit.session_context import InputMode, PresentationMode, _apply_window_context


def reserved(device_class, maximized, tv=False):
    window, css = MagicMock(), set()
    window.is_maximized.return_value = maximized
    window.add_css_class.side_effect = css.add
    window.remove_css_class.side_effect = css.discard
    _apply_window_context(window, SimpleNamespace(
        presentation=PresentationMode.FULLSCREEN, device_class=device_class, tv=tv,
        input_mode=InputMode.TOUCH))
    return 'lumaui-status-reserved' in css


class StatusReserved(unittest.TestCase):
    def test_only_a_maximized_mobile_window_starts_below_the_bar(self):
        self.assertTrue(reserved('phone', True))
        self.assertFalse(reserved('phone', False))
        self.assertFalse(reserved('tablet', True))
        self.assertFalse(reserved('tablet', False))
        self.assertFalse(reserved('phone', True, tv=True))


if __name__ == '__main__':
    unittest.main()
