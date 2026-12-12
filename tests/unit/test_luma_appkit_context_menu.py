"""LumaUI's standard context menu: fixed metrics, opens at the press point, clear of the edge bands."""
import time
import unittest

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from luma_appkit import install_appkit, install_lumaui  # noqa: E402
from luma_appkit.context_menu import (CONTEXT_MENU_ICON_SIZE, CONTEXT_MENU_MAX_WIDTH, CONTEXT_MENU_MIN_WIDTH,  # noqa: E402
                                      CONTEXT_MENU_ROW_HEIGHT, EDGE_MARGIN, SEPARATOR, ContextItem, ContextMenu)
from luma_appkit.commands import Command, CommandGroup, CommandRegistry  # noqa: E402
from luma_appkit.structure_layers import LayerHost  # noqa: E402


def settle(seconds=.3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


def descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


class ContextMenuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init(); install_appkit(); install_lumaui()

    def setUp(self):
        self.anchor = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.START)
        self.anchor.set_size_request(200, 300)
        self.anchor.set_margin_start(40)
        self.anchor.set_margin_top(60)
        self.host = LayerHost(self.anchor, name='window')
        self.window = Gtk.Window(child=self.host, default_width=900, default_height=700)
        self.window.add_css_class('luma-app-window')
        self.window.present(); settle()

    def tearDown(self):
        self.window.close(); settle(.05)

    def items(self, label='New note'):
        return [ContextItem(label, icon='square-pen', on_activate=lambda: None),
                ContextItem('Pinned', icon='pin', checked=True, on_activate=lambda: None),
                SEPARATOR,
                ContextItem('Delete folder', icon='trash-2', destructive=True, on_activate=lambda: None)]

    def bounds(self, menu):
        ok, rect = menu.compute_bounds(self.host)
        self.assertTrue(ok)
        return rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()

    def test_metrics(self):
        menu = ContextMenu(self.items()).popup_at(self.anchor, 10, 10); settle()
        _x, _y, width, _h = self.bounds(menu)
        self.assertEqual(round(width), CONTEXT_MENU_MIN_WIDTH)
        rows = [b for b in menu.buttons if b.has_css_class('lumaui-menu-item')]
        self.assertEqual(len(rows), 3)
        for row in rows:
            ok, box = row.compute_bounds(row)   # its border box: the 5 px padding included
            self.assertEqual(round(box.get_height()), CONTEXT_MENU_ROW_HEIGHT)
            icon = next(w for w in descendants(row) if isinstance(w, Gtk.Image))
            self.assertEqual(icon.measure(Gtk.Orientation.HORIZONTAL, -1)[1], CONTEXT_MENU_ICON_SIZE)
            label = next(w for w in descendants(row) if isinstance(w, Gtk.Label))
            font = label.get_pango_context().get_font_description()
            self.assertEqual(font.get_size(), 13 * Pango.SCALE)
            self.assertIn('Figtree', font.get_family())
        self.assertTrue(rows[2].has_css_class('danger'))
        menu.close(); settle(.05)
        long = ContextMenu(self.items('Move this note to a folder with a very long name indeed, then more words'))
        long.popup_at(self.anchor, 10, 10); settle()
        self.assertEqual(round(self.bounds(long)[2]), CONTEXT_MENU_MAX_WIDTH)
        long.close()

    def test_opens_at_the_press_point(self):
        menu = ContextMenu(self.items()).popup_at(self.anchor, 7, 9); settle()
        rect = menu.get_pointing_to()
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (47, 69, 1, 1))
        x, y, _w, _h = self.bounds(menu)
        self.assertEqual((round(x), round(y)), (47, 69))   # its top start corner at the press
        menu.close()

    def test_stays_clear_of_the_edge_bands(self):
        hw, hh = self.host.get_width(), self.host.get_height()
        for px, py in ((hw - 5, hh - 5), (3, hh - 2), (hw - 2, 3), (2, 2)):
            menu = ContextMenu(self.items()).popup_at(self.host, px, py); settle()
            rect = menu.get_pointing_to()
            self.assertEqual((rect.x, rect.y), (px, py))
            x, y, w, h = self.bounds(menu)
            self.assertGreaterEqual(x, EDGE_MARGIN - .5)
            self.assertGreaterEqual(y, EDGE_MARGIN - .5)
            self.assertLessEqual(x + w, hw - EDGE_MARGIN + .5)
            self.assertLessEqual(y + h, hh - EDGE_MARGIN + .5)
            menu.close(); settle(.05)

    def test_from_registry(self):
        ran = []
        registry = CommandRegistry((
            CommandGroup('Folder', (Command('folder.new-note', 'New note here', lambda: ran.append(1), 'plus'),
                                    Command('folder.off', 'Off', lambda: None, 'x', enabled=lambda: False))),
            CommandGroup(None, (Command('folder.delete', 'Delete folder', lambda: None, 'trash-2', destructive=True),))))
        menu = ContextMenu.from_registry(registry, names=lambda c: 'cmd-' + c.id).popup_at(self.anchor, 5, 5); settle()
        names = [b.get_name() for b in menu.buttons]
        self.assertEqual(names, ['cmd-folder.new-note', 'cmd-folder.off', 'cmd-folder.delete'])
        self.assertFalse(menu.buttons[1].get_sensitive())
        self.assertTrue(menu.buttons[2].has_css_class('danger'))
        menu.buttons[0].emit('clicked'); settle()
        self.assertEqual(ran, [1])


if __name__ == '__main__':
    unittest.main()
