# SPDX-License-Identifier: Apache-2.0
"""A real click (Xvfb) on detected text opens its menu; dragging over it still selects."""
from pathlib import Path
import sys
import tempfile
import time
import unittest
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import GdkPixbuf, Gio, GLib, Graphene, Gtk
from luma_viewer.application import ViewerApplication, ViewerWindow
from luma_viewer.ocr import TextRegion

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'prairie-core/tests'))
from native_input import outside_click


def until(predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        if not GLib.MainContext.default().iteration(False):
            time.sleep(.005)
    return False


class DetectedText(unittest.TestCase):
    def test_a_click_opens_the_menu(self):
        app = ViewerApplication()
        app.set_application_id('org.projectluma.Viewer.DetectedTextTest')
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        with tempfile.TemporaryDirectory(prefix='viewer-text-') as directory:
            picture = Path(directory) / 'card.png'
            pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 800, 500)
            pixbuf.fill(0xffffffff)
            pixbuf.savev(str(picture), 'png', [], [])
            window = ViewerWindow(app, opening=str(picture))
            window.set_default_size(1100, 760)
            window.present()
            failed = []
            render_failed = window._render_failed
            window._render_failed = lambda token, reason: (failed.append(reason), render_failed(token, reason))[1]
            self.assertTrue(until(lambda: failed or (window.loaded and window.live_layer.get_width() > 0)),
                            f'not shown: loaded={window.loaded} width={window.live_layer.get_width()}')
            self.assertFalse(failed)
            until(lambda: False, .5)
            opened = []
            menu = window._detector_menu
            window._detector_menu = lambda anchor, kind, text: (opened.append((kind, text)), menu(anchor, kind, text))
            window.text_regions = (TextRegion('(510) 555-0183', 200, 200, 300, 40),)
            window._live_text()
            label = window.live_layer.get_first_child()
            self.assertTrue(until(lambda: label.get_mapped() and label.get_width() > 0))
            until(lambda: False, .5)
            ok, at = label.compute_point(window, Graphene.Point().init(label.get_width() / 2, label.get_height() / 2))
            self.assertTrue(ok)
            dx, dy = window.get_surface_transform()
            outside_click(window, round(at.x + dx), round(at.y + dy))
            self.assertTrue(until(lambda: opened, 3), 'the click never reached the detected text')
            self.assertEqual(opened, [('tel', '(510) 555-0183')])
            def menu_open():
                child = label.get_last_child()
                return isinstance(child, Gtk.Popover) and child.get_mapped()
            self.assertTrue(until(menu_open, 3), 'no menu on the text')
            self.assertFalse(until(lambda: not menu_open(), .6), 'the menu closed again')
            label.get_last_child().popdown()
            self.assertTrue(until(lambda: not menu_open(), 3))
            until(lambda: False, .5)
            outside_click(window, round(at.x + dx) - 60, round(at.y + dy), drag=90)
            self.assertTrue(until(lambda: label.get_selection_bounds()[0], 3), 'dragging no longer selects')
            until(lambda: False, .5)
            self.assertEqual(len(opened), 1, 'selecting text opened the menu')
            window.destroy()


if __name__ == '__main__':
    unittest.main()
