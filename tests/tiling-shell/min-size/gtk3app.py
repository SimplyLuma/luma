#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# GTK 3 window with a minimum size (a size request on its content) that
# redraws in a new colour every 400 ms: gtk3app.py CLASS MINW MINH
import sys

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

cls, mw, mh = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
GLib.set_prgname(cls)
colours = [(0.85, 0.47, 0.34), (0.18, 0.49, 0.2), (0.08, 0.4, 0.75)]
state = {"i": 0}

win = Gtk.Window(title=cls)
win.set_default_size(mw + 100, mh + 100)
area = Gtk.DrawingArea()
area.set_size_request(mw, mh)


def draw(_area, cr):
    cr.set_source_rgb(*colours[state["i"] % len(colours)])
    cr.paint()


def tick():
    state["i"] += 1
    area.queue_draw()
    return True


area.connect("draw", draw)
win.add(area)
win.connect("destroy", Gtk.main_quit)
win.show_all()
GLib.timeout_add(400, tick)
Gtk.main()
