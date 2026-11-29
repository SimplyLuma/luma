# SPDX-License-Identifier: Apache-2.0
# vmon.py WxH [SCALE]: add a Mutter virtual monitor (ScreenCast RecordVirtual with a mode) and hold it until
# SIGTERM/SIGINT; the monitor goes away when the session stops (the same monitors-changed path as an unplug).
import os, sys, signal, gi
gi.require_version("Gio", "2.0")
gi.require_version("GLibUnix", "2.0")
from gi.repository import Gio, GLib, GLibUnix
w, h = (int(v) for v in sys.argv[1].split("x"))
scale = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
def call(path, iface, method, args=None, reply=None):
    return bus.call_sync("org.gnome.Mutter.ScreenCast", path, iface, method, args,
                         GLib.VariantType(reply) if reply else None, 0, 10000, None)
sp = call("/org/gnome/Mutter/ScreenCast", "org.gnome.Mutter.ScreenCast", "CreateSession",
          GLib.Variant("(a{sv})", ({},)), "(o)")[0]
S = "org.gnome.Mutter.ScreenCast.Session"
mode = {"size": GLib.Variant("(uu)", (w, h)), "is-preferred": GLib.Variant("b", True),
        "preferred-scale": GLib.Variant("d", scale)}
call(sp, S, "RecordVirtual", GLib.Variant("(a{sv})", ({"modes": GLib.Variant("aa{sv}", [mode])},)), "(o)")
call(sp, S, "Start")
open("/tmp/vmon.pid", "w").write(str(os.getpid()))
print("vmon up", w, h, scale, flush=True)
loop = GLib.MainLoop()
def stop(*_):
    try: call(sp, S, "Stop")
    except Exception as e: print("stop:", e, flush=True)
    loop.quit()
    return GLib.SOURCE_REMOVE
GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, stop)
GLibUnix.signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, stop)
loop.run()
print("vmon down", flush=True)
