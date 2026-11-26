# SPDX-License-Identifier: Apache-2.0
"""The Settings portal's org.projectluma.presentation namespace for the rig:
Luma's backend (luma_portal.presentation, fed by the Shell's ShellState1)
answers on a private path, and this file serves it as the frontend's
org.freedesktop.portal.Settings at /org/freedesktop/portal/desktop on
org.freedesktop.portal.Desktop. The rig's xdg-desktop-portal has no Luma
backend; when the Shell has already activated it, this file queues for the
name and stops it. PYTHONPATH must hold src/luma-platform/portal."""
import os
import signal

from gi.repository import Gio, GLib

from luma_portal import presentation

FRONTEND = "org.freedesktop.portal.Settings"
PATH = "/org/freedesktop/portal/desktop"
NOT_FOUND = "org.freedesktop.portal.Error.NotFound"
XML = f"""
<node>
  <interface name='{FRONTEND}'>
    <method name='ReadAll'><arg type='as' direction='in'/><arg type='a{{sa{{sv}}}}' direction='out'/></method>
    <method name='Read'><arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='v' direction='out'/></method>
    <method name='ReadOne'><arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='v' direction='out'/></method>
    <signal name='SettingChanged'><arg type='s'/><arg type='s'/><arg type='v'/></signal>
    <property name='version' type='u' access='read'/>
  </interface>
</node>"""

connection = Gio.bus_get_sync(Gio.BusType.SESSION)


class Frontend(presentation.PresentationSettings):
    """The backend, re-announcing each change on the frontend path."""

    def update(self, **kwargs):
        before = self.settings
        super().update(**kwargs)
        for key, value in self.settings.items():
            if before.get(key) is None or not before[key].equal(value):
                connection.emit_signal(None, PATH, FRONTEND, "SettingChanged",
                                       GLib.Variant("(ssv)", (presentation.NAMESPACE, key, value)))
                print(f"presentation-portal {key} {value}", flush=True)


backend = Frontend(connection, "/org/projectluma/rig/presentation")


def call(_connection, _sender, _path, _interface, method, parameters, invocation):
    settings = backend.settings
    if method == "ReadAll":
        (patterns,) = parameters.unpack()
        result = {}
        if settings and presentation.namespace_requested(patterns):
            result[presentation.NAMESPACE] = settings
        invocation.return_value(GLib.Variant("(a{sa{sv}})", (result,)))
        return
    namespace, key = parameters.unpack()
    value = settings.get(key) if namespace == presentation.NAMESPACE else None
    if value is None:
        invocation.return_dbus_error(NOT_FOUND, "Requested setting not found")
    elif method == "Read":  # the deprecated call wraps the value twice
        invocation.return_value(GLib.Variant("(v)", (GLib.Variant("v", value),)))
    else:
        invocation.return_value(GLib.Variant("(v)", (value,)))


def get(_connection, _sender, _path, _interface, prop):
    return GLib.Variant("u", 2) if prop == "version" else None


connection.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], call, get, None)
NAME = "org.freedesktop.portal.Desktop"


def acquired(_connection, name):
    print(f"presentation-portal owns {name}", flush=True)


Gio.bus_own_name_on_connection(connection, NAME, Gio.BusNameOwnerFlags.NONE, acquired, None)
try:
    owner = connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                 "GetNameOwner", GLib.Variant("(s)", (NAME,)), None,
                                 Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
    pid = connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                               "GetConnectionUnixProcessID", GLib.Variant("(s)", (owner,)), None,
                               Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
    if pid != os.getpid():
        with open(f"/proc/{pid}/comm") as comm:
            name = comm.read().strip()
        print(f"presentation-portal stopping {name} ({pid}), the queued name comes here", flush=True)
        os.kill(pid, signal.SIGTERM)
except GLib.Error:
    pass  # no owner: the name is ours
GLib.MainLoop().run()
