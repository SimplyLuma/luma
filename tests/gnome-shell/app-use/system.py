# SPDX-License-Identifier: Apache-2.0
"""What the Shell needs on the system bus to have a lock screen and to hear of sleep: GDM's version and logind."""
import os
import signal

from gi.repository import Gio, GLib

GDM = """<node><interface name="org.gnome.DisplayManager.Manager"><property name="Version" type="s" access="read"/></interface></node>"""
LOGIN = """<node><interface name="org.freedesktop.login1.Manager">
<method name="Inhibit"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="h" direction="out"/></method>
<method name="Sleep"/>
<signal name="PrepareForSleep"><arg type="b" name="active"/></signal></interface></node>"""
bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def call(_c, _s, path, interface, method, _args, invocation):
    if method == "Inhibit":
        read, _write = os.pipe()
        invocation.return_value_with_unix_fd_list(GLib.Variant("(h)", (0,)), Gio.UnixFDList.new_from_array([read]))
        return
    for going, after in ((True, 0), (False, 1500)):     # asleep for a moment: as far as a container can
        GLib.timeout_add(after, lambda going=going: bus.emit_signal(None, path, interface, "PrepareForSleep", GLib.Variant("(b)", (going,))) and False)
    invocation.return_value(None)


for name, path, xml in (("org.gnome.DisplayManager", "/org/gnome/DisplayManager/Manager", GDM),
                        ("org.freedesktop.login1", "/org/freedesktop/login1", LOGIN)):
    info = Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
    bus.register_object(path, info, call, lambda *_a: GLib.Variant("s", "50.0"), None)
    Gio.bus_own_name_on_connection(bus, name, Gio.BusNameOwnerFlags.NONE, None, None)
loop = GLib.MainLoop()
signal.signal(signal.SIGTERM, lambda *_a: os._exit(0))
loop.run()
