#!/usr/bin/python3
# SPDX-License-Identifier: MPL-2.0
"""A test app for luma-cast scenarios: a solid magenta window, optionally animated.

    testwindow.py [--animate] [--size WxH] [--dialog-after SECONDS]
"""
import argparse
import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

parser = argparse.ArgumentParser()
parser.add_argument("--animate", action="store_true")
parser.add_argument("--size", default="900x600")
args, _rest = parser.parse_known_args()
width, height = (int(v) for v in args.size.split("x"))

CSS = b"""
window.cast-test, window.cast-test > * { background: #d0308a; }
.stripe { background: #10e0f0; }
"""


def activate(app):
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, 800)
    window = Gtk.ApplicationWindow(application=app, title="Cast Test")
    window.add_css_class("cast-test")
    window.set_default_size(width, height)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    stripe = Gtk.Box()
    stripe.add_css_class("stripe")
    stripe.set_size_request(-1, 40)
    box.append(stripe)
    area = Gtk.DrawingArea(vexpand=True, hexpand=True)
    counter = {"n": 0}

    def draw(_area, cr, w, h):
        n = counter["n"]
        cr.set_source_rgb(208 / 255, 48 / 255, 138 / 255)
        cr.paint()
        if args.animate:
            # a moving white bar, one position per frame
            x = (n * 7) % max(w - 60, 1)
            cr.set_source_rgb(1, 1, 1)
            cr.rectangle(x, 0, 60, h)
            cr.fill()

    area.set_draw_func(draw)
    box.append(area)
    window.set_child(box)
    if args.animate:
        def tick(widget, clock):
            counter["n"] += 1
            area.queue_draw()
            return True
        area.add_tick_callback(tick)
    window.present()


app = Gtk.Application(application_id="org.projectluma.CastTest")
app.connect("activate", activate)
sys.exit(app.run([sys.argv[0]]))
