# SPDX-License-Identifier: GPL-3.0-only
"""A still window leaves the frame clock alone; a resized one is adapted (real GTK)."""
import unittest
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk
from layout_watch import LayoutWatch


def settle(milliseconds=150):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, lambda: loop.quit() or False)
    loop.run()


class LayoutWatchTest(unittest.TestCase):
    def setUp(self):
        self.busy = False
        self.widths = []
        self.window = Gtk.Window(child=Gtk.Box(), default_width=640, default_height=400)
        self.addCleanup(self.window.destroy)
        self.watch = LayoutWatch(self.window, (lambda: self.widths.append(self.window.get_width()),),
                                 lambda: self.busy)

    def frames(self, milliseconds=400):
        """Updates the frame clock makes by itself."""
        clock, seen = self.window.get_frame_clock(), []
        handler = clock.connect('update', lambda *_: seen.append(1))
        settle(milliseconds)
        clock.disconnect(handler)
        return len(seen)

    def test_adapts_at_the_first_layout_then_stays_out_of_the_way(self):
        self.window.present()
        settle(400)
        self.assertEqual(self.widths[-1], 640)
        self.widths.clear()
        self.assertLessEqual(self.frames(), 1)
        self.assertEqual(self.widths, [])

    def test_follows_a_resize(self):
        self.window.present()
        settle()
        self.window.set_default_size(420, 400)
        for _ in range(40):       # a busy builder takes its time
            settle()
            if self.widths[-1] == 420:
                break
        self.assertEqual(self.widths[-1], 420)

    def test_every_frame_only_while_busy(self):
        self.window.present()
        settle(400)
        self.widths.clear()
        self.busy = True
        self.watch.schedule()
        settle(300)
        self.assertGreater(len(self.widths), 3)
        self.busy = False
        settle(100)
        self.widths.clear()
        settle(200)
        self.assertEqual(self.widths, [])


if __name__ == '__main__':
    unittest.main()
