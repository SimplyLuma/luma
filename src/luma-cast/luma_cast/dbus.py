# SPDX-License-Identifier: MPL-2.0
"""Small helpers for exporting objects with Gio and converting variants."""
from __future__ import annotations

import os
import traceback
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

ERROR_PREFIX = "org.projectluma.Cast1.Error."


class CastError(Exception):
    def __init__(self, name: str, message: str) -> None:
        super().__init__(message)
        self.name = name
        self.message = message


def interface_xml_dirs() -> list[Path]:
    dirs = []
    if os.environ.get("LUMA_CAST_DATA_DIR"):
        dirs.append(Path(os.environ["LUMA_CAST_DATA_DIR"]) / "dbus")
    dirs.append(Path(__file__).resolve().parent.parent / "data" / "dbus")
    dirs.append(Path("/usr/share/dbus-1/interfaces"))
    return dirs


def load_node_info(filename: str) -> Gio.DBusNodeInfo:
    for directory in interface_xml_dirs():
        path = directory / filename
        if path.exists():
            return Gio.DBusNodeInfo.new_for_xml(path.read_text())
    raise FileNotFoundError(filename)


def to_variant(signature: str, value) -> GLib.Variant:
    return GLib.Variant(signature, value)


def vardict(values: dict) -> dict[str, GLib.Variant]:
    """Python dict to a{sv} with guessed types (strings, bools, ints, floats, lists, dicts)."""
    return {key: guess(value) for key, value in values.items() if value is not None}


def guess(value) -> GLib.Variant:
    if isinstance(value, GLib.Variant):
        return value
    if isinstance(value, bool):
        return GLib.Variant("b", value)
    if isinstance(value, int):
        if -2 ** 31 <= value < 2 ** 31:
            return GLib.Variant("i", value)
        return GLib.Variant("x", value)
    if isinstance(value, float):
        return GLib.Variant("d", value)
    if isinstance(value, str):
        return GLib.Variant("s", value)
    if isinstance(value, dict):
        return GLib.Variant("a{sv}", vardict(value))
    if isinstance(value, (list, tuple)):
        if all(isinstance(v, str) for v in value):
            return GLib.Variant("as", list(value))
        if all(isinstance(v, bool) for v in value):
            return GLib.Variant("ab", list(value))
        if all(isinstance(v, int) for v in value):
            return GLib.Variant("ax", list(value))
        return GLib.Variant("av", [guess(v) for v in value])
    raise TypeError(f"cannot convert {value!r} to a variant")


def unpack_dict(variant_dict) -> dict:
    if isinstance(variant_dict, GLib.Variant):
        return variant_dict.unpack()
    return {k: (v.unpack() if isinstance(v, GLib.Variant) else v) for k, v in dict(variant_dict).items()}


class ExportedObject:
    """One object path with interfaces from introspection XML.

    `methods` maps "Interface.Method" (or just "Method") to callables receiving
    (invocation, *args) and returning a tuple for the reply, a GLib.Variant, None
    for an empty reply, or ASYNC when they reply later.
    """

    ASYNC = object()

    def __init__(self, connection: Gio.DBusConnection, path: str, node_info: Gio.DBusNodeInfo,
                 interfaces: list[str], methods: dict, properties) -> None:
        self.connection = connection
        self.path = path
        self.node_info = node_info
        self.methods = methods
        self.properties = properties  # callable(interface, name) -> GLib.Variant
        self.ids = []
        for name in interfaces:
            info = node_info.lookup_interface(name)
            self.ids.append(connection.register_object(path, info, self._on_call, self._on_get, None))

    def _on_call(self, connection, sender, path, interface, method, parameters, invocation):
        handler = self.methods.get(f"{interface}.{method}") or self.methods.get(method)
        if handler is None:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        try:
            result = handler(invocation, *parameters.unpack())
        except CastError as error:
            invocation.return_dbus_error(ERROR_PREFIX + error.name, error.message)
            return
        except Exception as error:  # never let a bug take the service down
            traceback.print_exc()
            invocation.return_dbus_error(ERROR_PREFIX + "Failed", str(error))
            return
        if result is ExportedObject.ASYNC:
            return
        info = self.node_info.lookup_interface(interface).lookup_method(method)
        signature = "(" + "".join(arg.signature for arg in info.out_args) + ")"
        if result is None:
            invocation.return_value(None if signature == "()" else GLib.Variant(signature, ()))
        elif isinstance(result, GLib.Variant):
            invocation.return_value(result)
        else:
            if not isinstance(result, tuple):
                result = (result,)
            fd_list = None
            invocation.return_value_with_unix_fd_list(GLib.Variant(signature, result), fd_list)

    def _on_get(self, connection, sender, path, interface, name):
        try:
            return self.properties(interface, name)
        except Exception:
            traceback.print_exc()
            return None

    def emit(self, interface: str, signal: str, signature: str, values: tuple) -> None:
        self.connection.emit_signal(None, self.path, interface, signal, GLib.Variant(signature, values))

    def properties_changed(self, interface: str, names: list[str]) -> None:
        changed = {}
        for name in names:
            value = self.properties(interface, name)
            if value is not None:
                changed[name] = value
        if changed:
            self.connection.emit_signal(
                None, self.path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (interface, changed, [])))

    def unregister(self) -> None:
        for registration in self.ids:
            self.connection.unregister_object(registration)
        self.ids = []


def caller_is_sandboxed(connection: Gio.DBusConnection, sender: str) -> bool:
    """True for Flatpak (and other xdg-dbus-proxy) callers."""
    try:
        reply = connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                     "GetConnectionUnixProcessID", GLib.Variant("(s)", (sender,)),
                                     GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 1000, None)
        pid = reply.unpack()[0]
    except GLib.Error:
        return True
    try:
        if os.path.exists(f"/proc/{pid}/root/.flatpak-info"):
            return True
        with open(f"/proc/{pid}/cgroup", encoding="utf-8") as handle:
            cgroup = handle.read()
        return "app-flatpak-" in cgroup or "snap." in cgroup
    except OSError:
        # We cannot see the process: it is in another mount/PID namespace, so sandboxed.
        return True
