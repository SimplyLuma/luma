#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A window whose keys ask the portals, with its own handle as the parent: s share the screen, a who are you, o open with, f a file."""
import os, tempfile
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("GdkWayland", "4.0")
from gi.repository import Gdk, GdkWayland, Gio, GLib, Gtk  # noqa: F401
S = GLib.Variant
app = Gtk.Application(application_id="org.projectluma.RigOne", flags=Gio.ApplicationFlags.NON_UNIQUE)
def go(app):
    w = Gtk.ApplicationWindow(application=app, title="Ask", default_width=640, default_height=360); w.set_child(Gtk.Label(label="s a o f"))
    bus, n, handle = Gio.bus_get_sync(Gio.BusType.SESSION), [0], [""]
    def token(): n[0] += 1; return S("s", f"t{n[0]}")
    def said(b, r, method):
        try: print(method, b.call_with_unix_fd_list_finish(r)[0], flush=True)
        except GLib.Error as e: print(method, e.message, flush=True)
    def call(iface, method, args, fds=None): bus.call_with_unix_fd_list("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal." + iface, method, args, None, 0, -1, fds, None, said, method)
    def answer(b, sender, path, iface, sig, args):
        r = args.unpack()[1]
        if "session_handle" in r:
            s = r["session_handle"]; call("ScreenCast", "SelectSources", S("(oa{sv})", (s, {"handle_token": token()})))
            GLib.timeout_add(300, lambda: call("ScreenCast", "Start", S("(osa{sv})", (s, handle[0], {"handle_token": token()}))) and False)
    bus.signal_subscribe("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Request", "Response", None, None, 0, answer)
    def key(c, v, code, st):
        k, o = chr(Gdk.keyval_to_unicode(v) or 32), {"handle_token": token()}
        if k == "s": call("ScreenCast", "CreateSession", S("(a{sv})", ({**o, "session_handle_token": token()},)))
        if k == "a": call("Account", "GetUserInformation", S("(sa{sv})", (handle[0], o)))
        if k == "f": call("FileChooser", "OpenFile", S("(ssa{sv})", (handle[0], "Open", o)))
        if k == "o":
            p = tempfile.mkstemp(suffix=".txt")[1]; open(p, "w").write("x\n"); l = Gio.UnixFDList(); i = l.append(os.open(p, os.O_RDONLY))
            call("OpenURI", "OpenFile", S("(sha{sv})", (handle[0], i, {**o, "ask": S("b", True)})), l)
        return True
    k = Gtk.EventControllerKey(); k.connect("key-pressed", key); w.add_controller(k); w.present()
    GLib.timeout_add(500, lambda: w.get_surface().export_handle(lambda t, h: handle.__setitem__(0, "wayland:" + h)) and False)
app.connect("activate", go); app.run()
