# SPDX-License-Identifier: GPL-3.0-only
"""Find in page: the bar's row becomes the find field over Chromium's find."""
import unittest
from types import SimpleNamespace
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, GLib, Gtk
from luma_appkit import ActionCenter, BarAction, ToastHost, install_appkit
from native_find import NativeFind, count_text, field_key, page_identity, step_key

SHIFT = Gdk.ModifierType.SHIFT_MASK
CTRL = Gdk.ModifierType.CONTROL_MASK
NONE = Gdk.ModifierType(0)


def settle(ms=200):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, lambda: loop.quit() or False)
    loop.run()


class Keys(unittest.TestCase):
    def test_field_keys(self):
        self.assertEqual(field_key(Gdk.KEY_Escape, NONE), 'close')
        self.assertEqual(field_key(Gdk.KEY_Return, NONE), 1)
        self.assertEqual(field_key(Gdk.KEY_Return, SHIFT), -1)
        self.assertEqual(field_key(Gdk.KEY_KP_Enter, SHIFT), -1)
        self.assertEqual(field_key(Gdk.KEY_Down, NONE), 1)   # a TV remote
        self.assertEqual(field_key(Gdk.KEY_Up, NONE), -1)
        self.assertIsNone(field_key(Gdk.KEY_Return, CTRL))
        self.assertIsNone(field_key(Gdk.KEY_a, NONE))

    def test_window_step_keys(self):
        self.assertEqual(step_key(Gdk.KEY_F3, NONE), 1)
        self.assertEqual(step_key(Gdk.KEY_F3, SHIFT), -1)
        self.assertEqual(step_key(Gdk.KEY_g, CTRL), 1)
        self.assertEqual(step_key(Gdk.KEY_G, CTRL | SHIFT), -1)
        self.assertIsNone(step_key(Gdk.KEY_g, NONE))
        self.assertIsNone(step_key(Gdk.KEY_f, CTRL))

    def test_count_and_page(self):
        self.assertEqual(count_text(3, 12), '3 of 12')
        self.assertEqual(count_text(0, 0), 'No matches')
        self.assertEqual(page_identity({'activeTabId': 't', 'activeUrl': 'https://a.invalid/x#y'}),
                         ('t', 'https://a.invalid/x'))


class FindBar(unittest.TestCase):
    def setUp(self):
        install_appkit()
        self.page = Gtk.Button(label='Page', vexpand=True)
        region = ToastHost(self.page)
        self.window = Gtk.Window(child=region, default_width=900, default_height=600)
        self.addCleanup(self.window.destroy)
        self.center = ActionCenter().attach(region)
        self.center.show_bar([BarAction('chevron-left', tooltip='Back'),
                              BarAction('rotate-cw', tooltip='Reload')])
        self.window.present()
        settle()
        self.sent = []
        services = SimpleNamespace(send=lambda surface, channel, payload=None:
                                   self.sent.append((surface, channel, payload)))
        window = self.window
        window.services = services
        window.state = {'activeTabId': 'tab-1', 'activeUrl': 'https://a.invalid/'}
        window.page_input = SimpleNamespace(target='target-1')
        window.page = self.page
        window.open_popover = None
        window.mini = False
        window.address_suggestions = SimpleNamespace(close=lambda: None)
        window.submit = lambda work, done=None: work()
        window.responsive = SimpleNamespace(center=self.center, reveal_bar=lambda: None, panel=None)
        self.find = NativeFind(window)

    def queries(self):
        return [payload for _surface, channel, payload in self.sent if channel == 'find:query']

    def test_open_types_steps_and_closes(self):
        self.find.open()
        settle()
        self.assertTrue(self.center.searching)
        field = self.window.get_focus()
        self.assertIsInstance(field, Gtk.Text)
        self.assertIs(field, self.find.field)
        self.assertFalse(self.find.count.get_visible())
        self.assertTrue(all(not key.get_sensitive() for key in self.find.keys))
        field.set_text('luma')
        settle(300)
        self.assertEqual(self.queries()[-1], {'text': 'luma', 'targetId': 'target-1', 'forward': True})
        self.assertTrue(all(surface == 'overlay' for surface, _c, _p in self.sent))
        self.find.receive({'targetId': 'target-1', 'text': 'luma', 'active': 2, 'matches': 7})
        self.assertEqual(self.find.count.get_label(), '2 of 7')
        self.assertTrue(all(key.get_sensitive() for key in self.find.keys))
        self.find.receive({'targetId': 'target-1', 'text': 'lum', 'active': 1, 'matches': 9})
        self.assertEqual(self.find.count.get_label(), '2 of 7')   # a stale result is ignored
        self.find.field_key(None, Gdk.KEY_Return, 0, SHIFT)
        self.assertEqual(self.queries()[-1]['forward'], False)
        self.find.field_key(None, Gdk.KEY_Return, 0, NONE)
        self.assertEqual(self.queries()[-1]['forward'], True)
        self.find.receive({'targetId': 'target-1', 'text': 'luma', 'active': 0, 'matches': 0})
        self.assertEqual(self.find.count.get_label(), 'No matches')
        self.assertTrue(self.find.count.has_css_class('none'))
        self.assertTrue(all(not key.get_sensitive() for key in self.find.keys))
        self.assertTrue(self.find.field_key(None, Gdk.KEY_Escape, 0, NONE))
        settle()
        self.assertFalse(self.find.active)
        self.assertFalse(self.center.searching)
        self.assertEqual(self.sent[-1][:2], ('overlay', 'find:close'))
        self.assertIs(self.window.get_focus(), self.page)

    def test_reopen_keeps_query_and_searches_again(self):
        self.find.open()
        settle()
        self.find.field.set_text('viola')
        settle(300)
        self.find.close()
        self.sent.clear()
        self.find.open()
        settle()
        self.assertEqual(self.find.field.get_text(), 'viola')
        self.assertEqual(self.find.field.get_selection_bounds(), (0, 5))
        self.assertEqual(self.queries()[0]['text'], 'viola')

    def test_close_button_and_tab_switch(self):
        self.find.open()
        settle()
        self.find.field.set_text('x')
        settle(300)
        row = self.center.entry_row
        close = row.get_last_child()
        while not isinstance(close, Gtk.Button):
            close = close.get_first_child()
        close.emit('clicked')   # ✕
        settle()
        self.assertFalse(self.find.active)
        self.assertEqual(self.sent[-1][1], 'find:close')
        self.find.open()
        settle()
        self.find.state_changed({'activeTabId': 'tab-1', 'activeUrl': 'https://a.invalid/#part'})
        self.assertTrue(self.find.active)
        self.find.state_changed({'activeTabId': 'tab-2', 'activeUrl': 'https://a.invalid/'})
        self.assertFalse(self.find.active)
        self.assertFalse(self.center.searching)

    def test_bar_rebuild_keeps_find(self):
        self.find.open()
        settle()
        self.find.field.set_text('kept')
        settle(300)
        self.find.hold()
        self.center.show_bar([BarAction('chevron-left', tooltip='Back')])
        self.find.rebuilt()
        settle()
        self.assertTrue(self.center.searching)
        self.assertEqual(self.find.field.get_text(), 'kept')

    def test_row_order_and_names(self):
        self.find.open()
        settle()
        row = self.center.entry_row
        children = []
        child = row.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        self.assertEqual(len(children), 4)   # field, Previous, Next, ✕
        self.assertTrue(self.find.count.is_ancestor(children[0]))
        self.assertEqual(children[1:3], list(self.find.keys))
        self.assertEqual(children[3].get_tooltip_text(), 'Close (Esc)')
        self.assertEqual(self.find.field.get_placeholder_text(), 'Find on page')

    def test_reload_closes(self):
        self.find.open()
        settle()
        self.find.state_changed({'activeTabId': 'tab-1', 'activeUrl': 'https://a.invalid/', 'loading': True})
        self.assertFalse(self.find.active)

    def test_steps_open_find_when_closed(self):
        self.assertTrue(self.find.window_key(None, Gdk.KEY_F3, 0, NONE))
        settle()
        self.assertTrue(self.find.active)


if __name__ == '__main__':
    unittest.main()
