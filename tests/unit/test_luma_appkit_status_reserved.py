"""Maximized on a handheld: Mobile's window starts below the status bar, Tablet's under it."""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from luma_appkit.session_context import InputMode, PresentationMode, _apply_window_context


def classes(device_class, maximized=False, tv=False, client_fullscreen=False, presentation=PresentationMode.FULLSCREEN,
            desktop_outputs=()):
    window, css = MagicMock(), set()
    window.is_maximized.return_value = maximized
    window.add_css_class.side_effect = css.add
    window.remove_css_class.side_effect = css.discard
    _apply_window_context(window, SimpleNamespace(
        presentation=presentation, device_class=device_class, tv=tv,
        input_mode=InputMode.TOUCH, client_fullscreen=client_fullscreen,
        desktop_outputs=desktop_outputs))
    return css


def reserved(*args, **kwargs):
    return 'lumaui-status-reserved' in classes(*args, **kwargs)


class StatusReserved(unittest.TestCase):
    def test_only_a_maximized_mobile_window_starts_below_the_bar(self):
        self.assertTrue(reserved('phone', True))
        self.assertFalse(reserved('phone', False))
        self.assertFalse(reserved('tablet', True))
        self.assertFalse(reserved('tablet', False))
        self.assertFalse(reserved('phone', True, tv=True))

    def test_full_screen_drops_the_frame_only_where_the_shell_says_it_is_the_apps(self):
        for device in ('tablet', 'phone'):
            self.assertIn('lumaui-client-fullscreen', classes(device, client_fullscreen=True))
            self.assertNotIn('lumaui-client-fullscreen', classes(device))
            self.assertNotIn('lumaui-client-fullscreen', classes(device, tv=True, client_fullscreen=True))
        self.assertNotIn('lumaui-client-fullscreen',
                         classes('desktop', client_fullscreen=True, presentation=PresentationMode.WINDOWED))
        css = (Path(__file__).parents[2] / 'src/luma-platform/ui/luma-ui.css').read_text()
        for selector in re.findall(r'^window\.luma-app-window\.fullscreen[^,{]*', css, re.M):
            self.assertIn('.lumaui-client-fullscreen', selector)

    def test_maximized_beside_another_display_casts_no_shadow_on_it(self):
        for device in ('tablet', 'desktop'):
            self.assertIn('lumaui-fills-display', classes(device, True, desktop_outputs=('DP-2',)))
            self.assertNotIn('lumaui-fills-display', classes(device, False, desktop_outputs=('DP-2',)))
            self.assertNotIn('lumaui-fills-display', classes(device, True))


if __name__ == '__main__':
    unittest.main()
