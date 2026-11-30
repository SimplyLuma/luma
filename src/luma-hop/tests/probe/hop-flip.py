#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# Host side of the Hop latency probe: a fullscreen window that flips black/white on every
# pointer press (latency) or on every frame (fps). Usage: hop-flip.py [press|frames]
import sys
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

mode = sys.argv[1] if len(sys.argv) > 1 else "press"
state = {"on": False}


def draw(_area, cr, _w, _h):
    v = 1.0 if state["on"] else 0.0
    cr.set_source_rgb(v, v, v)
    cr.paint()


def flip(*_):
    state["on"] = not state["on"]
    area.queue_draw()
    return True


def activate(app):
    global area
    win = Gtk.ApplicationWindow(application=app, title="hop-flip")
    area = Gtk.DrawingArea(hexpand=True, vexpand=True)
    area.set_draw_func(draw)
    if mode == "frames":
        area.add_tick_callback(lambda *_: flip())
    else:
        click = Gtk.GestureClick()
        click.connect("pressed", flip)
        area.add_controller(click)
    win.set_child(area)
    win.fullscreen()
    win.present()


app = Gtk.Application(application_id="org.projectluma.HopFlip")
app.connect("activate", activate)
app.run([])
