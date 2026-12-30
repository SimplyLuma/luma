#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""One window for the swap tests: app.py KIND NAME [WIDTH HEIGHT] [OPTION...]

KIND is gtk4, gtk3 or qt6; GDK_BACKEND or QT_QPA_PLATFORM choose Wayland or
Xwayland. Options: fixed, min=WxH, steps (whole rows and columns, as an X11
terminal), dialog (opens a dialog of its own, not attached).
"""
import ctypes
import sys

kind, name, *rest = sys.argv[1:]
sizes = [int(a) for a in rest if a.isdigit()] or [700, 500]
options = {a.partition("=")[0]: a.partition("=")[2] for a in rest if not a.isdigit()}
least = [int(v) for v in options["min"].split("x")] if "min" in options else None
sys.argv[0] = f"test.swap.{name}"

if kind == "qt6":
    # No Python binding in the image: the few calls needed, by their symbols.
    ctypes.CDLL("libQt6Core.so.6", ctypes.RTLD_GLOBAL)
    ctypes.CDLL("libQt6Gui.so.6", ctypes.RTLD_GLOBAL)
    qt = ctypes.CDLL("libQt6Widgets.so.6")
    argc = ctypes.c_int(1)
    argv = (ctypes.c_char_p * 2)(sys.argv[0].encode(), None)
    app, widget = ctypes.create_string_buffer(256), ctypes.create_string_buffer(512)
    qt._ZN12QApplicationC1ERiPPci(app, ctypes.byref(argc), argv, 0x060000)
    qt._ZN7QWidgetC1EPS_6QFlagsIN2Qt10WindowTypeEE(widget, None, 0)
    qt._ZN7QWidget6resizeERK5QSize(widget, (ctypes.c_int * 2)(*sizes))
    if least:
        qt._ZN7QWidget14setMinimumSizeEii(widget, *least)
    qt._ZN7QWidget4showEv(widget)
    sys.exit(qt._ZN12QApplication4execEv())

import gi  # noqa: E402

for namespace in ("Gdk", "Gtk"):
    gi.require_version(namespace, "4.0" if kind == "gtk4" else "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

GLib.set_prgname(sys.argv[0])


def gtk4(app):
    window = Gtk.ApplicationWindow(application=app, title=name)
    window.set_default_size(*sizes)
    area = Gtk.DrawingArea(hexpand=True, vexpand=True)
    if least:
        area.set_size_request(least[0], least[1])
    window.set_child(area)
    window.set_resizable("fixed" not in options)
    window.present()
    if "dialog" in options:
        dialog = Gtk.Window(application=app, title=f"{name}-dialog", transient_for=window)
        dialog.set_default_size(260, 180)
        dialog.present()


def gtk3(app):
    window = Gtk.ApplicationWindow(application=app, title=name)
    window.set_default_size(*sizes)
    if "steps" in options:
        area = Gtk.DrawingArea()
        window.add(area)
        geometry = Gdk.Geometry()
        geometry.base_width, geometry.base_height = 4, 4
        geometry.min_width, geometry.min_height = 90, 80
        geometry.width_inc, geometry.height_inc = 9, 19
        hints = Gdk.WindowHints
        window.set_geometry_hints(None, geometry, hints.BASE_SIZE | hints.MIN_SIZE | hints.RESIZE_INC)
    else:
        window.set_titlebar(Gtk.HeaderBar(title=name, show_close_button=True))
    if least:
        window.set_size_request(*least)
    window.set_resizable("fixed" not in options)
    window.show_all()


application = Gtk.Application(application_id=sys.argv[0])
application.connect("activate", gtk4 if kind == "gtk4" else gtk3)
application.run([sys.argv[0]])
