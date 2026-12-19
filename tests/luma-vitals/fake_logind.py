# SPDX-License-Identifier: MPL-2.0
"""A fake logind on a private bus, for luma-vitals-lid-guard.

Serves the Manager properties and methods the guard reads (LidClosed, Docked,
HandleLidSwitch, HandleLidSwitchExternalPower, ListInhibitors, CanHibernate)
and emits PrepareForSleep. Test-only control on org.luma.Test:
  Sleep()                       PrepareForSleep(true) then PrepareForSleep(false)
  SetLid(b)                     LidClosed
  AddInhibitor(s what, s who, s why, s mode)

Prints "ready" when its names are owned.
"""
import sys
import warnings

from gi.repository import Gio, GLib

# register_object's closure form is the one every PyGObject on Fedora 44 has.
warnings.filterwarnings("ignore", category=DeprecationWarning)

XML = """
<node>
  <interface name="org.freedesktop.login1.Manager">
    <property name="LidClosed" type="b" access="read"/>
    <property name="Docked" type="b" access="read"/>
    <property name="HandleLidSwitch" type="s" access="read"/>
    <property name="HandleLidSwitchExternalPower" type="s" access="read"/>
    <method name="ListInhibitors"><arg type="a(ssssuu)" direction="out"/></method>
    <method name="CanHibernate"><arg type="s" direction="out"/></method>
    <signal name="PrepareForSleep"><arg type="b"/></signal>
  </interface>
  <interface name="org.luma.Test">
    <method name="Sleep"/>
    <method name="SetLid"><arg type="b" direction="in"/></method>
    <method name="AddInhibitor">
      <arg type="s" direction="in"/><arg type="s" direction="in"/>
      <arg type="s" direction="in"/><arg type="s" direction="in"/>
    </method>
  </interface>
</node>
"""
MANAGER = ("/org/freedesktop/login1", "org.freedesktop.login1.Manager")


def main():
    address = sys.argv[1]
    state = {"lid": True, "inhibitors": []}
    conn = Gio.DBusConnection.new_for_address_sync(
        address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None, None)
    node = Gio.DBusNodeInfo.new_for_xml(XML)

    def get(_c, _s, _path, _iface, prop):
        return {"LidClosed": GLib.Variant("b", state["lid"]), "Docked": GLib.Variant("b", False),
                "HandleLidSwitch": GLib.Variant("s", "suspend"),
                "HandleLidSwitchExternalPower": GLib.Variant("s", "")}.get(prop)

    def call(_c, _s, _p, _i, method, params, invocation):
        if method == "ListInhibitors":
            invocation.return_value(GLib.Variant("(a(ssssuu))", (state["inhibitors"],)))
            return
        if method == "CanHibernate":
            invocation.return_value(GLib.Variant("(s)", ("na",)))
            return
        if method == "Sleep":
            for going in (True, False):
                conn.emit_signal(None, *MANAGER, "PrepareForSleep", GLib.Variant("(b)", (going,)))
        elif method == "SetLid":
            state["lid"] = params.unpack()[0]
        elif method == "AddInhibitor":
            what, who, why, mode = params.unpack()
            state["inhibitors"].append((what, who, why, mode, 1000, 4242))
        invocation.return_value(None)

    conn.register_object(MANAGER[0], node.lookup_interface(MANAGER[1]), call, get, None)
    conn.register_object("/org/luma/Test", node.lookup_interface("org.luma.Test"), call, None, None)
    for name in ("org.freedesktop.login1", "org.luma.Test"):
        conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                       GLib.Variant("(su)", (name, 4)), GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
    print("ready", flush=True)
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
