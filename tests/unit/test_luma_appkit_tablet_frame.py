"""Tablet: the content island keeps one gap at the sides and at the foot."""
import time
import unittest
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk
from luma_appkit import Island, install_appkit, install_lumaui
from luma_appkit.lumaui_tokens import TABLET_FRAME


def settle():
    end = time.monotonic() + .35
    while time.monotonic() < end:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


class TabletFrame(unittest.TestCase):
    def test_island_bottom_gap_equals_its_side_gap(self):
        Gtk.init()
        install_appkit()
        install_lumaui()
        edge = TABLET_FRAME['edge']
        for sidebar, details in ((s, d) for s in (False, True) for d in (False, True)):
            body = Gtk.Box()
            body.add_css_class('luma-window-body')
            if sidebar:
                body.add_css_class('lumaui-frame-sidebar')
            island = Island()
            island.set_hexpand(True)
            body.append(island)
            last = island
            if details:
                last = Gtk.Box(width_request=200)
                last.add_css_class('lumaui-details')
                body.append(last)
            window = Gtk.Window(child=body, default_width=1280, default_height=800)
            for css in ('luma-app-window', 'lumaui-phone-device', 'lumaui-tablet-mode'):
                window.add_css_class(css)
            window.set_decorated(False)
            window.present()
            settle()
            for part in {island, last}:
                ok, bounds = part.compute_bounds(window)
                self.assertTrue(ok)
                self.assertEqual(round(window.get_height() - bounds.get_y() - bounds.get_height()), edge,
                                 (type(part).__name__, sidebar, details))
            ok, bounds = last.compute_bounds(window)
            self.assertEqual(round(window.get_width() - bounds.get_x() - bounds.get_width()), edge)
            window.close()


if __name__ == '__main__':
    unittest.main()
