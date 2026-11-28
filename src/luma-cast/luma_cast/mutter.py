# SPDX-License-Identifier: MPL-2.0
"""Mutter ScreenCast (capture) and Shell Introspect (windows) clients.

luma-cast runs inside the session, so it is trusted like the Shell's own screen
recorder and talks to org.gnome.Mutter.ScreenCast directly. Every stream is a
PipeWire node; `pipewiresrc path=<node>` consumes it. Streams, and the
virtual monitor behind RecordVirtual, belong to this process's bus connection:
if the service dies, Mutter ends them.
"""
from __future__ import annotations

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

SCREEN_CAST = "org.gnome.Mutter.ScreenCast"
SCREEN_CAST_PATH = "/org/gnome/Mutter/ScreenCast"
SESSION_IFACE = "org.gnome.Mutter.ScreenCast.Session"
STREAM_IFACE = "org.gnome.Mutter.ScreenCast.Stream"

CURSOR_HIDDEN, CURSOR_EMBEDDED, CURSOR_METADATA = 0, 1, 2


class CaptureError(Exception):
    pass


class Stream:
    def __init__(self, capture: "CaptureSession", path: str, kind: str) -> None:
        self.capture = capture
        self.path = path
        self.kind = kind
        self.node_id: int | None = None
        self.parameters: dict = {}
        self._waiters: list = []
        self._sub = capture.connection.signal_subscribe(
            SCREEN_CAST, STREAM_IFACE, "PipeWireStreamAdded", path, None,
            Gio.DBusSignalFlags.NONE, self._on_added)

    def _on_added(self, _conn, _sender, _path, _iface, _signal, params):
        self.node_id = params.unpack()[0]
        try:
            reply = self.capture.connection.call_sync(
                SCREEN_CAST, self.path, "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (STREAM_IFACE, "Parameters")), GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NONE, 2000, None)
            self.parameters = reply.unpack()[0]
        except GLib.Error:
            self.parameters = {}
        waiters, self._waiters = self._waiters, []
        for callback in waiters:
            callback(self)

    def when_ready(self, callback) -> None:
        if self.node_id is not None:
            GLib.idle_add(lambda: (callback(self), False)[1])
        else:
            self._waiters.append(callback)

    def close(self) -> None:
        if self._sub:
            self.capture.connection.signal_unsubscribe(self._sub)
            self._sub = 0


class CaptureSession:
    """One org.gnome.Mutter.ScreenCast session holding one or more streams."""

    def __init__(self, connection: Gio.DBusConnection | None = None) -> None:
        self.connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.path: str | None = None
        self.streams: list[Stream] = []
        self.started = False
        self.on_closed = None
        self._closed_sub = 0

    def _call(self, path, iface, method, params=None, reply="()"):
        try:
            return self.connection.call_sync(
                SCREEN_CAST, path, iface, method, params,
                GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, 10000, None)
        except GLib.Error as error:
            raise CaptureError(f"{method}: {error.message}") from error

    def create(self) -> None:
        reply = self._call(SCREEN_CAST_PATH, SCREEN_CAST, "CreateSession",
                           GLib.Variant("(a{sv})", ({},)), "(o)")
        self.path = reply.unpack()[0]
        self._closed_sub = self.connection.signal_subscribe(
            SCREEN_CAST, SESSION_IFACE, "Closed", self.path, None, Gio.DBusSignalFlags.NONE,
            lambda *a: self.on_closed and self.on_closed())

    def _record(self, method, params, kind) -> Stream:
        if self.path is None:
            self.create()
        reply = self._call(self.path, SESSION_IFACE, method, params, "(o)")
        stream = Stream(self, reply.unpack()[0], kind)
        self.streams.append(stream)
        return stream

    def record_monitor(self, connector: str, cursor: bool = True) -> Stream:
        props = {"cursor-mode": GLib.Variant("u", CURSOR_EMBEDDED if cursor else CURSOR_HIDDEN),
                 "is-recording": GLib.Variant("b", False)}
        return self._record("RecordMonitor", GLib.Variant("(sa{sv})", (connector, props)), "monitor")

    def record_window(self, window_id: int, cursor: bool = True) -> Stream:
        props = {"window-id": GLib.Variant("t", int(window_id)),
                 "cursor-mode": GLib.Variant("u", CURSOR_EMBEDDED if cursor else CURSOR_HIDDEN),
                 "is-recording": GLib.Variant("b", False)}
        return self._record("RecordWindow", GLib.Variant("(a{sv})", (props,)), "window")

    def record_virtual(self, width: int, height: int, refresh: float, cursor: bool = True) -> Stream:
        mode = {"size": GLib.Variant("(uu)", (int(width), int(height))),
                "refresh-rate": GLib.Variant("d", float(refresh)),
                "is-preferred": GLib.Variant("b", True)}
        props = {"cursor-mode": GLib.Variant("u", CURSOR_EMBEDDED if cursor else CURSOR_HIDDEN),
                 "is-platform": GLib.Variant("b", False),
                 "modes": GLib.Variant("aa{sv}", [mode])}
        return self._record("RecordVirtual", GLib.Variant("(a{sv})", (props,)), "virtual")

    def start(self) -> None:
        self._call(self.path, SESSION_IFACE, "Start")
        self.started = True

    def stop(self) -> None:
        for stream in self.streams:
            stream.close()
        if self._closed_sub:
            self.connection.signal_unsubscribe(self._closed_sub)
            self._closed_sub = 0
        if self.path:
            try:
                self._call(self.path, SESSION_IFACE, "Stop")
            except CaptureError:
                pass
        self.path = None
        self.streams = []
        self.started = False


class Windows:
    """App windows through org.gnome.Shell.Introspect.

    The Shell allows this interface only to listed callers (and in unsafe
    mode); Luma's Shell lists org.projectluma.Cast1. When it is refused, app
    sharing still works with window ids supplied by the Shell, but cannot
    follow dialogs or notice minimizing.
    """

    NAME = "org.gnome.Shell.Introspect"
    PATH = "/org/gnome/Shell/Introspect"

    def __init__(self, connection: Gio.DBusConnection | None = None) -> None:
        self.connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.available = True
        self._sub = 0

    def list(self) -> dict[int, dict] | None:
        try:
            reply = self.connection.call_sync(
                self.NAME, self.PATH, self.NAME, "GetWindows", None,
                GLib.VariantType("(a{ta{sv}})"), Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error:
            self.available = False
            return None
        self.available = True
        return {int(k): dict(v) for k, v in reply.unpack()[0].items()}

    def watch(self, callback) -> None:
        if not self._sub:
            self._sub = self.connection.signal_subscribe(
                self.NAME, self.NAME, "WindowsChanged", self.PATH, None, Gio.DBusSignalFlags.NONE,
                lambda *a: callback())

    def unwatch(self) -> None:
        if self._sub:
            self.connection.signal_unsubscribe(self._sub)
            self._sub = 0
