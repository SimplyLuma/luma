# SPDX-License-Identifier: Apache-2.0
"""The Settings portal frontend for the rig, as a Luma device has it: Luma's
backend (luma_portal.presentation, fed by the Shell's ShellState1) for
org.projectluma.presentation, then the GNOME and GTK backends for every other
namespace (org.gnome.desktop.wm.preferences button-layout among them), in
the order luma-appchooser.conf gives org.freedesktop.impl.portal.Settings.
The first backend that answers a namespace or key wins. Served as
org.freedesktop.portal.Settings at /org/freedesktop/portal/desktop on
org.freedesktop.portal.Desktop. The rig's xdg-desktop-portal has no Luma
backend; when the Shell has already activated it, this file queues for the
name and stops it. PYTHONPATH must hold src/luma-platform/portal."""
import os
import signal
from pathlib import Path

from gi.repository import Gio, GLib

from luma_portal import presentation

FRONTEND = "org.freedesktop.portal.Settings"
IMPL = "org.freedesktop.impl.portal.Settings"
PATH = "/org/freedesktop/portal/desktop"
NOT_FOUND = "org.freedesktop.portal.Error.NotFound"
CONF = Path(__file__).resolve().parents[3] / "src/luma-platform/portal/data/luma-appchooser.conf"
ORDER = next(line.split("=", 1)[1].strip().strip(";").split(";")
             for line in CONF.read_text().splitlines() if line.startswith(f"{IMPL}="))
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
print(f"presentation-portal Settings backends {ORDER}", flush=True)


def emit(namespace, key, value):
    connection.emit_signal(None, PATH, FRONTEND, "SettingChanged", GLib.Variant("(ssv)", (namespace, key, value)))
    print(f"presentation-portal {namespace} {key} {value}", flush=True)


class Frontend(presentation.PresentationSettings):
    """The backend, re-announcing each change on the frontend path."""

    def update(self, **kwargs):
        before = self.settings
        super().update(**kwargs)
        for key, value in self.settings.items():
            if before.get(key) is None or not before[key].equal(value):
                emit(presentation.NAMESPACE, key, value)


backend = Frontend(connection, "/org/projectluma/rig/presentation")


def impl_call(name, method, parameters, reply_type, callback):
    connection.call(f"org.freedesktop.impl.portal.desktop.{name}", PATH, IMPL, method, parameters,
                    GLib.VariantType(reply_type), Gio.DBusCallFlags.NONE, 10000, None, callback)


def relay(_connection, _sender, _path, _interface, _signal, parameters):
    namespace, key, value = parameters.unpack()[0], parameters.unpack()[1], parameters.get_child_value(2).get_variant()
    if namespace != presentation.NAMESPACE:
        emit(namespace, key, value)


for name in ORDER:
    if name != "luma":
        connection.signal_subscribe(f"org.freedesktop.impl.portal.desktop.{name}", IMPL, "SettingChanged",
                                    PATH, None, Gio.DBusSignalFlags.NONE, relay)


def read_all(invocation, patterns):
    result, order = {}, list(ORDER)

    def step():
        while order:
            name = order.pop(0)
            if name == "luma":
                if backend.settings and presentation.namespace_requested(patterns):
                    result.setdefault(presentation.NAMESPACE, dict(backend.settings))
                continue
            impl_call(name, "ReadAll", GLib.Variant("(as)", (patterns,)), "(a{sa{sv}})",
                      lambda conn, res, name=name: answered(conn, res, name))
            return
        invocation.return_value(GLib.Variant("(a{sa{sv}})", (result,)))

    def answered(conn, res, name):
        try:
            namespaces = conn.call_finish(res).get_child_value(0)
        except GLib.Error as error:
            print(f"presentation-portal {name} ReadAll {patterns}: {error.message}", flush=True)
        else:
            for i in range(namespaces.n_children()):
                entry = namespaces.get_child_value(i)
                namespace, values = entry.get_child_value(0).get_string(), entry.get_child_value(1)
                if namespace not in result:
                    result[namespace] = {values.get_child_value(j).get_child_value(0).get_string():
                                         values.get_child_value(j).get_child_value(1).get_variant()
                                         for j in range(values.n_children())}
        step()

    step()


def read_one(invocation, method, namespace, key):
    order = list(ORDER)

    def answer(value):  # the deprecated Read wraps the value twice
        invocation.return_value(GLib.Variant("(v)", (GLib.Variant("v", value) if method == "Read" else value,)))

    def step():
        while order:
            name = order.pop(0)
            if name == "luma":
                value = backend.settings.get(key) if namespace == presentation.NAMESPACE else None
                if value is not None:
                    return answer(value)
                continue
            impl_call(name, "Read", GLib.Variant("(ss)", (namespace, key)), "(v)", answered)
            return
        invocation.return_dbus_error(NOT_FOUND, "Requested setting not found")

    def answered(conn, res):
        try:
            answer(conn.call_finish(res).get_child_value(0).get_variant())
        except GLib.Error:
            step()

    step()


def call(_connection, _sender, _path, _interface, method, parameters, invocation):
    if method == "ReadAll":
        read_all(invocation, parameters.unpack()[0])
    else:
        read_one(invocation, method, *parameters.unpack())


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
