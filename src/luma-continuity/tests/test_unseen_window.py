"""A window nobody sees (kept ready for a quick launch) loads once and then leaves changes alone."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from luma_continuity.application import ConnectWindow

METHODS = ('_refresh', '_ov_refresh', '_shown', '_hidden', '_unseen')


def window(**values):
    made = SimpleNamespace(proxy=Mock(), state=None, closed=False, missed=False, cloud_timer=0, ov_bus=Mock(), ov=None,
                           ov_serial=0, _refresh_cloud=Mock(), _cloud_tick=Mock(), mapped=False, **values)
    made.get_mapped = lambda: made.mapped
    for name in METHODS:
        setattr(made, name, getattr(ConnectWindow, name).__get__(made))
    return made


class UnseenWindowTest(unittest.TestCase):
    def test_changes_wait_until_the_window_is_shown(self):
        unseen = window()
        unseen._refresh()
        unseen._ov_refresh()
        first = unseen.ov_bus.call.call_count
        self.assertEqual(unseen.proxy.call.call_count, 1)       # the first load still happens
        self.assertGreater(first, 0)
        unseen.state, unseen.ov = {'account_status': 'signed_in'}, {'state': {}}
        for _ in range(100):
            unseen._refresh()
            unseen._ov_refresh()
        self.assertEqual(unseen.proxy.call.call_count, 1)
        self.assertEqual(unseen.ov_bus.call.call_count, first)
        unseen.mapped = True
        with patch('luma_continuity.application.GLib') as glib:
            glib.timeout_add_seconds.return_value = 7
            unseen._shown()
            self.assertEqual(unseen.proxy.call.call_count, 2)   # once for all that was missed
            self.assertEqual(unseen.ov_bus.call.call_count, 2 * first)
            unseen._refresh_cloud.assert_called_once()
            unseen._refresh()
            self.assertEqual(unseen.proxy.call.call_count, 3)   # shown: every change again
            unseen._hidden()
            glib.source_remove.assert_called_once_with(7)
        self.assertEqual(unseen.cloud_timer, 0)

    def test_a_first_showing_does_not_load_twice(self):
        shown = window()
        shown._refresh()
        shown.mapped = True
        with patch('luma_continuity.application.GLib'):
            shown._shown()
        self.assertEqual(shown.proxy.call.call_count, 1)


if __name__ == '__main__':
    unittest.main()
