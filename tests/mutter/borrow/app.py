#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# app.py APP_ID [dialog|second|menu]: a window, with a dialog of its own, a second one or an open
# menu. SIGUSR1 closes the dialog or the second window, SIGTERM ends the application.
import signal
import sys
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

def activate(app):
    window = Gtk.ApplicationWindow(application=app, title=app.get_application_id(), default_width=400, default_height=300)
    menu = Gio.Menu()
    menu.append("One", "app.one")
    menu.append("Another window", "app.window")
    button = Gtk.MenuButton(menu_model=menu, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    window.set_child(button)
    window.present()
    for kind in ("dialog", "second"):
        if kind in sys.argv:
            other = Gtk.Window(application=app, title=kind, default_width=200, default_height=100)
            if kind == "dialog":
                other.set_transient_for(window)
                other.set_modal(True)
            other.present()
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, lambda: other.close())
    if "menu" in sys.argv:
        GLib.timeout_add(700, lambda: button.popup())

app = Gtk.Application(application_id=sys.argv[1], flags=Gio.ApplicationFlags.NON_UNIQUE)
app.connect("activate", activate)
one = Gio.SimpleAction(name="one")
one.connect("activate", lambda *_: print("chosen", flush=True))
app.add_action(one)
another = Gio.SimpleAction(name="window")
another.connect("activate", lambda *_: Gtk.Window(application=app, title="another", default_width=200, default_height=100).present())
app.add_action(another)
app.run([])
