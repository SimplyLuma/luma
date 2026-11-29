# SPDX-License-Identifier: Apache-2.0
# fakegdm.py: answers org.gnome.DisplayManager Manager.Version on the system bus, so the Shell's canLock() is true
# and it builds the screen shield as on a real GDM session.
import gi
from gi.repository import Gio, GLib
XML = """<node><interface name="org.gnome.DisplayManager.Manager"><property name="Version" type="s" access="read"/></interface></node>"""
def get_prop(conn, sender, path, iface, name):
    return GLib.Variant("s", "50.3") if name == "Version" else None
def acquired(conn, name):
    conn.register_object("/org/gnome/DisplayManager/Manager", Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0],
                         None, get_prop, None)
Gio.bus_own_name(Gio.BusType.SYSTEM, "org.gnome.DisplayManager", 0, acquired, None, None)
GLib.MainLoop().run()
