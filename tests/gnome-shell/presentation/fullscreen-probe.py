# SPDX-License-Identifier: Apache-2.0
"""A window that goes full screen on SIGUSR1 and reports what it was given.

--kind gtk      plain Gtk.ApplicationWindow, fullscreen() / unfullscreen()
--kind lumaui   luma_appkit AppWindow; set_immersive() when the kit has it,
                else set_immersive_fullscreen(True) + fullscreen()
Each state change writes one JSON line to --log: the window size, GTK's
fullscreen state, and the content's bounds inside the window (the insets
LumaUI's frame takes) and, for lumaui, the status_inset its pages keep.
"""
import argparse
import json
import signal
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

parser = argparse.ArgumentParser()
parser.add_argument("--kind", choices=("gtk", "lumaui"), default="gtk")
parser.add_argument("--edge", action="store_true", help="lumaui: the page runs edge to edge")
parser.add_argument("--log", default="/tmp/fullscreen-probe.log")
args = parser.parse_args()

app = Adw.Application(application_id=f"org.projectluma.FullscreenProbe.{args.kind}",
                      flags=Gio.ApplicationFlags.NON_UNIQUE)
provider = Gtk.CssProvider()
provider.load_from_string(".probe-content { background: #e0218a; color: white; font-size: 28px; }")


def report(window, content, tag):
    width, height = window.get_width(), window.get_height()
    ok, bounds = content.compute_bounds(window)
    inset = None
    if ok:
        x, y = bounds.get_x(), bounds.get_y()
        inset = {"top": round(y), "left": round(x),
                 "bottom": round(height - y - bounds.get_height()),
                 "right": round(width - x - bounds.get_width())}
    line = {"tag": tag, "kind": args.kind, "width": width, "height": height,
            "fullscreen": window.is_fullscreen(), "maximized": window.is_maximized(),
            "classes": [c for c in window.get_css_classes() if c.startswith(("lumaui", "fullscreen", "maximized"))],
            "status_inset": getattr(window, "status_inset", None), "content_inset": inset}
    with open(args.log, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(line) + "\n")


def activate(app):
    Gtk.StyleContext.add_provider_for_display(window_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    content = Gtk.Label(label=f"{args.kind} probe", hexpand=True, vexpand=True)
    content.add_css_class("probe-content")
    if args.kind == "lumaui":
        from luma_appkit import AppWindow, CommandRegistry, Island
        window = AppWindow(application=app, app_id=app.get_application_id(), title="Full screen probe",
                           icon_name="application-x-executable", commands=CommandRegistry(()))
        island = Island()
        island.append(content)
        window.set_body(island)
        window.set_edge_to_edge(args.edge)

        def enter(on):
            if hasattr(window, "set_immersive"):
                window.set_immersive(on)
            else:
                window.set_immersive_fullscreen(True)
                (window.fullscreen if on else window.unfullscreen)()
    else:
        window = Gtk.ApplicationWindow(application=app, title="Full screen probe")
        window.set_child(content)

        def enter(on):
            (window.fullscreen if on else window.unfullscreen)()
    state = {"on": False}

    def toggle(*_args):
        state["on"] = not state["on"]
        enter(state["on"])
        return GLib.SOURCE_CONTINUE

    def changed(*_args):
        GLib.timeout_add(400, lambda: (report(window, content, "change"), GLib.SOURCE_REMOVE)[1])

    for prop in ("notify::fullscreened", "notify::maximized", "notify::default-width", "notify::default-height"):
        window.connect(prop, changed)
    from gi.repository import Gdk
    legacy = Gtk.EventControllerLegacy()
    names = {Gdk.EventType.TOUCH_BEGIN: "begin", Gdk.EventType.TOUCH_END: "end",
             Gdk.EventType.TOUCH_CANCEL: "cancel"}

    def touched(controller, event):
        event = event or controller.get_current_event()
        if event is None:
            return False
        kind = names.get(event.get_event_type())
        if kind:
            ok, x, y = event.get_position()
            with open(args.log, "a", encoding="utf-8") as stream:
                stream.write(json.dumps({"tag": "touch", "event": kind, "x": round(x), "y": round(y)}) + "\n")
        return False

    legacy.connect("event", touched)
    window.add_controller(legacy)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, toggle)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR2,
                         lambda: (report(window, content, "probe"), GLib.SOURCE_CONTINUE)[1])
    window.present()
    changed()


def window_display():
    from gi.repository import Gdk
    return Gdk.Display.get_default()


app.connect("activate", activate)
app.run(None)
