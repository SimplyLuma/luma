# SPDX-License-Identifier: Apache-2.0
"""A window for window-insets.js: GTK 4, GTK 3, libadwaita, Qt 6 or a LumaUI
application window. Its top and bottom rows are painted red, so a cut-off
edge shows in a screenshot. --mark sets LumaUI's insets-itself marker on a
plain GTK 4 window; --fullscreen asks for fullscreen; --min-height sets a
minimum content height."""
import argparse
import os
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--toolkit", choices=["gtk4", "gtk3", "adw", "qt", "lumaui"], default="gtk4")
parser.add_argument("--app-id", required=True)
parser.add_argument("--mark", action="store_true")
parser.add_argument("--fullscreen", action="store_true")
parser.add_argument("--min-height", type=int, default=0)
args = parser.parse_args()
title = args.app_id.rsplit(".", 1)[-1]
CSS = ".edge { background: #d01010; min-height: 6px; } .body { background: #3060c0; }"

if args.toolkit == "qt":
    from PyQt6.QtWidgets import QApplication, QFrame, QMainWindow, QVBoxLayout, QWidget
    app = QApplication(sys.argv)
    app.setDesktopFileName(args.app_id)
    window = QMainWindow()
    window.setWindowTitle(title)
    window.menuBar().addMenu("&File").addAction("&Quit", app.quit)
    body = QWidget()
    column = QVBoxLayout(body)
    column.setContentsMargins(0, 0, 0, 0)
    for colour, stretch in (("#d01010", 0), ("#3060c0", 1), ("#d01010", 0)):
        frame = QFrame()
        frame.setStyleSheet(f"background: {colour};")
        if not stretch:
            frame.setFixedHeight(6)
        column.addWidget(frame, stretch)
    if args.min_height:
        body.setMinimumHeight(args.min_height)
    window.setCentralWidget(body)
    window.resize(640, 480)
    window.showFullScreen() if args.fullscreen else window.show()
    sys.exit(app.exec())

import gi  # noqa: E402

if args.toolkit == "gtk3":
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk  # noqa: E402

    def activate(app):
        window = Gtk.ApplicationWindow(application=app, title=title)
        header = Gtk.HeaderBar(title=title, show_close_button=True)
        window.set_titlebar(header)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for name, expand in (("edge", False), ("body", True), ("edge", False)):
            part = Gtk.Box()
            part.get_style_context().add_class(name)
            part.get_style_context().add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            box.pack_start(part, expand, expand, 0)
        if args.min_height:
            box.set_size_request(-1, args.min_height)
        window.add(box)
        window.set_default_size(640, 480)
        window.show_all()
        if args.fullscreen:
            window.fullscreen()

    app = Gtk.Application(application_id=args.app_id)
    app.connect("activate", activate)
    sys.exit(app.run(None))

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402


def content():
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS)
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                              Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    for name, expand in (("edge", False), ("body", True), ("edge", False)):
        part = Gtk.Box(css_classes=[name], vexpand=expand)
        box.append(part)
    if args.min_height:
        box.set_size_request(-1, args.min_height)
    return box


def activate(app):
    if args.toolkit == "lumaui":
        gi.require_version("LumaUI", "1")
        from gi.repository import LumaUI
        window = LumaUI.ApplicationWindow.new(app, None)
        window.set_title(title)
        window.set_body(content())
    elif args.toolkit == "adw":
        window = Adw.ApplicationWindow(application=app, title=title)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(content())
        window.set_content(view)
    else:
        window = Gtk.ApplicationWindow(application=app, title=title)
        window.set_titlebar(Gtk.HeaderBar())
        window.set_child(content())
    if args.mark:
        gi.require_version("LumaUI", "1")
        from gi.repository import LumaUI
        LumaUI.window_set_insets_itself(window, True)
    window.set_default_size(640, 480)
    if args.fullscreen:
        window.fullscreen()
    if os.environ.get("APPMENU_LOG"):
        log_window_controls(window)
    window.present()


def log_window_controls(window):
    """Logs '<app-id> window-controls <gtk-decoration-layout> <n>' to
    APPMENU_LOG, n being the window's non-empty GtkWindowControls, once the
    window shows and whenever the layout changes."""
    settings = Gtk.Settings.get_default()

    def controls(widget):
        found = [widget] if isinstance(widget, Gtk.WindowControls) else []
        child = widget.get_first_child()
        while child:
            found += controls(child)
            child = child.get_next_sibling()
        return found

    def write():
        shown = sum(1 for c in controls(window) if not c.get_empty())
        layout = settings.get_property("gtk-decoration-layout")
        with open(os.environ["APPMENU_LOG"], "a") as log:
            log.write(f"{args.app_id} window-controls {layout} {shown}\n")
        return GLib.SOURCE_REMOVE

    settings.connect("notify::gtk-decoration-layout", lambda *_a: GLib.idle_add(write))
    GLib.idle_add(write)


app = (Adw.Application if args.toolkit in ("adw", "lumaui") else Gtk.Application)(application_id=args.app_id)
app.connect("activate", activate)
sys.exit(app.run(None))
