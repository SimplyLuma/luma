# Push a RemoteDesktop virtual pointer into the right edge, then move, click and type (evdev codes).
import time, gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
def call(path, iface, method, args=None, reply=None, name="org.gnome.Mutter.RemoteDesktop"):
    return bus.call_sync(name, path, iface, method, args, GLib.VariantType(reply) if reply else None, 0, 5000, None)
sp = call("/org/gnome/Mutter/RemoteDesktop", "org.gnome.Mutter.RemoteDesktop", "CreateSession", None, "(o)")[0]
S = "org.gnome.Mutter.RemoteDesktop.Session"
call(sp, S, "Start")
mv = lambda dx, dy: call(sp, S, "NotifyPointerMotionRelative", GLib.Variant("(dd)", (dx, dy)))
for _ in range(40): mv(100, 0); time.sleep(0.005)   # reach the edge and push into the barrier
time.sleep(0.2)
for _ in range(50): mv(-3, 1); time.sleep(0.004)    # now on B: move a little
call(sp, S, "NotifyPointerButton", GLib.Variant("(ib)", (0x110, True))); call(sp, S, "NotifyPointerButton", GLib.Variant("(ib)", (0x110, False)))
for k in (30, 48):                                  # a, b
    call(sp, S, "NotifyKeyboardKeycode", GLib.Variant("(ub)", (k, True))); call(sp, S, "NotifyKeyboardKeycode", GLib.Variant("(ub)", (k, False)))
time.sleep(0.3)
for _ in range(300): mv(-20, 0); time.sleep(0.002)  # back through B's left edge: home
time.sleep(0.3)
print("pushed")
