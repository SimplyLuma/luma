#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# A GtkApplication (GTK 3 or 4) with a menubar exported over org.gtk.Menus, or
# none (--no-menubar). Every activation is appended to --log.
import argparse
import os

import gi

parser = argparse.ArgumentParser()
parser.add_argument("--gtk", default="4")
parser.add_argument("--app-id", default="org.example.Tessera")
parser.add_argument("--title", default="Tessera")
parser.add_argument("--no-menubar", action="store_true")
parser.add_argument("--headerbar", action="store_true", help="GTK 4: a header bar with search and a primary menu button")
parser.add_argument("--log", default=os.environ.get("APPMENU_LOG", "/tmp/appmenu.log"))
args = parser.parse_args()
gi.require_version("Gtk", f"{args.gtk}.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402


def log(text):
    with open(args.log, "a", encoding="utf-8") as handle:
        handle.write(f"{args.app_id} {text}\n")


def item(label, action, accel=None):
    entry = Gio.MenuItem.new(label, action)
    if accel:
        entry.set_attribute_value("accel", GLib.Variant("s", accel))
    return entry


def section(*items):
    menu = Gio.Menu()
    for entry in items:
        menu.append_item(entry)
    return menu


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=args.app_id, flags=Gio.ApplicationFlags.NON_UNIQUE)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: (log("quit"), self.quit()))
        self.add_action(quit_action)
        if args.no_menubar:
            return
        bar = Gio.Menu()
        bar.append_submenu("_File", section(item("_New", "app.new", "<Primary>n"), item("_Quit", "app.quit", "<Primary>q")))
        edit = Gio.Menu()
        edit.append_section(None, section(item("_Undo Move object", "win.undo", "<Primary>z"),
                                          item("_Redo", "win.redo", "<Primary><Shift>z")))
        edit.append_section(None, section(item("Snap to grid", "win.snap")))
        transform = Gio.MenuItem.new_submenu("Transform", section(item("Rotate", "win.rotate")))
        edit.append_section(None, section(transform, item("Minimize", "win.minimize-self")))
        bar.append_submenu("_Edit", edit)
        self.set_menubar(bar)

    def do_activate(self):
        window = Gtk.ApplicationWindow(application=self, title=args.title)
        window.set_show_menubar(not args.no_menubar)
        window.set_default_size(640, 480)
        if args.headerbar and Gtk.get_major_version() == 4:
            header = Gtk.HeaderBar()
            primary = Gio.Menu()
            primary.append("About", "app.about")
            menu = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=primary)
            header.pack_end(menu)
            header.pack_end(Gtk.Button(icon_name="system-search-symbolic"))
            window.set_titlebar(header)
        for name in ("undo", "redo", "rotate", "minimize-self"):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", self.on_action, window)
            window.add_action(action)
        window.lookup_action("redo").set_enabled(False)
        snap = Gio.SimpleAction.new_stateful("snap", None, GLib.Variant("b", True))
        snap.connect("change-state", lambda action, value: (action.set_state(value), log(f"snap {value.unpack()}")))
        window.add_action(snap)
        if args.gtk == "3":
            window.add(Gtk.Label(label=args.title))
            window.show_all()
        else:
            window.set_child(Gtk.Label(label=args.title))
            window.present()

    def on_action(self, action, _param, window):
        log(action.get_name())
        if action.get_name() == "minimize-self":
            window.iconify() if args.gtk == "3" else window.minimize()


App().run([])
