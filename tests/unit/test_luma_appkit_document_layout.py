# SPDX-License-Identifier: Apache-2.0
"""DocumentBlockLayout: page breaks add space above a paragraph and never touch the text."""
import time
import unittest

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from luma_appkit import DocumentBlockLayout


def pump(seconds=.2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().iteration(False):
            pass
        time.sleep(.005)


class BreakTests(unittest.TestCase):
    def test_breaks_add_space_above_their_paragraph(self):
        view = Gtk.TextView()
        window = Gtk.Window(child=view, default_width=400, default_height=600)
        window.present()
        buffer = view.get_buffer()
        buffer.set_text('\n'.join(f'Paragraph {k}' for k in range(6)))
        layout = DocumentBlockLayout(view, lambda _line: ('paragraph', 0))
        pump()
        line = lambda n: view.get_line_yrange(buffer.get_iter_at_line(n)[1])
        before = [line(n) for n in range(6)]
        layout.set_breaks({3: 120, 4: 0})
        pump()
        self.assertEqual(layout.breaks, {3: 120})
        self.assertEqual(line(2), before[2])
        self.assertEqual(line(3)[1], before[3][1] + 120)
        self.assertEqual(line(4)[0], before[4][0] + 120)
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), True).count('\n'), 5)
        layout.set_breaks({})
        pump()
        self.assertEqual([line(n) for n in range(6)], before)
        window.destroy()


if __name__ == '__main__':
    unittest.main()
