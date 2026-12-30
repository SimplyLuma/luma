#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""An app that writes down what reaches it: app.py NAME LOG [long] [dialog|second|popup]. Text, a menu, a dialog, a second window, touch, scrolling,
a drawing that never rests, a tone. One JSON line for each thing. SIGUSR1 closes the dialog or second window it started with."""
import json, signal, sys, time
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

NAME, log = sys.argv[1], open(sys.argv[2], "w", buffering=1)
def said(what, **more): log.write(json.dumps({"what": what, "t": time.time(), "b": time.clock_gettime(time.CLOCK_BOOTTIME), **more}) + "\n")


def window(app, title, text=""):
    w = Gtk.ApplicationWindow(application=app, title=title, default_width=700, default_height=460)
    bar = Gtk.HeaderBar(); w.set_titlebar(bar)
    menu = Gio.Menu(); menu.append("Pick me", "win.pick"); menu.append("Second window", "win.second"); menu.append("Dialog", "win.dialog")
    w.menu = Gtk.MenuButton(menu_model=menu, icon_name="open-menu-symbolic"); bar.pack_end(w.menu)
    for name, f in {"pick": lambda *_: said("picked"), "second": lambda *_: window(app, NAME + " two").present(), "dialog": lambda *_: dialog(w)}.items():
        a = Gio.SimpleAction(name=name); a.connect("activate", f); w.add_action(a)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); w.set_child(box)
    tap = Gtk.DrawingArea(height_request=120, css_classes=["card"]); box.append(tap)
    tap.set_draw_func(lambda _a, c, x, y: (c.set_source_rgb(.2, .5, .8), c.rectangle(0, 0, x, y), c.fill()))
    for g, touch in ((Gtk.GestureClick(touch_only=True), True), (Gtk.GestureClick(), False)):
        g.connect("pressed", lambda g, n, x, y, t=touch: said("touch" if t else "press", x=round(x), y=round(y), by=(g.get_current_event_device() or tap.get_display().get_default_seat().get_pointer()).get_source().value_nick))
        tap.add_controller(g)
    d = Gtk.GestureDrag(); d.connect("drag-end", lambda _g, x, y: said("dragged", x=round(x), y=round(y))); tap.add_controller(d)
    s = Gtk.ScrolledWindow(vexpand=True); box.append(s)
    v = Gtk.TextView(monospace=True, left_margin=12, top_margin=8); v.get_buffer().set_text(text); s.set_child(v)
    v.get_buffer().connect("changed", lambda b: said("text", text=b.get_text(b.get_start_iter(), b.get_end_iter(), False)[-120:]))
    s.get_vadjustment().connect("value-changed", lambda a: said("scrolled", to=round(a.get_value())))
    w.connect("notify::is-active", lambda *_: said("active", yes=w.is_active(), title=title))
    w.connect("notify::suspended", lambda *_: said("suspended", yes=w.is_suspended()))
    w.connect("close-request", lambda *_: said("closed", title=title) or False)
    last = [None]
    def size(*_):
        now = (w.get_width(), w.get_height(), w.get_scale_factor())
        if now != last[0]: last[0] = now; said("size", title=title, w=now[0], h=now[1], scale=now[2])
        return True
    GLib.timeout_add(100, size)
    v.grab_focus()
    return w


def dialog(w):
    d = Gtk.Window(transient_for=w, modal=True, title="A question", default_width=300, default_height=140)
    b = Gtk.Button(label="Yes", margin_top=30, margin_bottom=30, margin_start=60, margin_end=60); d.set_child(b)
    b.connect("clicked", lambda *_: (said("yes"), d.close())); b.grab_focus(); d.present(); said("dialog")
    return d


app = Gtk.Application(application_id="org.projectluma.Rig" + NAME, flags=Gio.ApplicationFlags.NON_UNIQUE)
def start(a):
    w = window(a, NAME, "\n".join(f"line {i}" for i in range(1, 200)) if "long" in sys.argv else ""); w.present()
    def more():
        o = dialog(w) if "dialog" in sys.argv else window(a, NAME + " two") if "second" in sys.argv else None
        if o: o.present(); GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, lambda: o.close())
        if "popup" in sys.argv: w.menu.popup()
    GLib.timeout_add(700, more)
app.connect("activate", start)
app.run()
