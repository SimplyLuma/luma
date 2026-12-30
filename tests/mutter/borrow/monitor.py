#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# A monitor of the session (org.gnome.Mutter.ScreenCast RecordVirtual) that is there until this program ends.
import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst
Gst.init(None)
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
def call(path, interface, method, args, reply=None):
    return bus.call_sync("org.gnome.Mutter.ScreenCast", path, interface, method, args, None, 0, -1, None)
session, = call("/org/gnome/Mutter/ScreenCast", "org.gnome.Mutter.ScreenCast", "CreateSession", GLib.Variant("(a{sv})", ({},)))
stream, = call(session, "org.gnome.Mutter.ScreenCast.Session", "RecordVirtual", GLib.Variant("(a{sv})", ({},)))
def added(_bus, _sender, _path, _interface, _signal, args):
    global pipeline
    pipeline = Gst.parse_launch(f"pipewiresrc path={args[0]} ! video/x-raw,width=1280,height=720,max-framerate=60/1 ! fakesink sync=false")
    pipeline.set_state(Gst.State.PLAYING)
bus.signal_subscribe(None, "org.gnome.Mutter.ScreenCast.Stream", "PipeWireStreamAdded", stream, None, 0, added)
call(session, "org.gnome.Mutter.ScreenCast.Session", "Start", None)
GLib.MainLoop().run()
