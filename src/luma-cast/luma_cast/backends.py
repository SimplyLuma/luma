# SPDX-License-Identifier: MPL-2.0
"""The core's side of org.projectluma.Cast1.Backend: find, activate and watch backends."""
from __future__ import annotations

import configparser
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

BACKEND_IFACE = "org.projectluma.Cast1.Backend"
SESSION_IFACE = "org.projectluma.Cast1.BackendSession"
BACKEND_PATH = "/org/projectluma/Cast1/Backend"
DEFAULT_DIRS = ["/usr/share/luma-cast/backends", "/usr/local/share/luma-cast/backends"]
RESTART_BACKOFF = (1, 5, 30)


@dataclass
class Descriptor:
    name: str
    bus_name: str
    protocols: list[str]
    path: str


def load_descriptors(dirs: list[str] | None = None) -> list[Descriptor]:
    if dirs is None:
        env = os.environ.get("LUMA_CAST_BACKEND_DIRS")
        dirs = env.split(":") if env else DEFAULT_DIRS
    found: dict[str, Descriptor] = {}
    for directory in dirs:
        for path in sorted(Path(directory).glob("*.backend")) if Path(directory).is_dir() else []:
            if path.name.startswith("."):
                continue  # editor backups, AppleDouble files from copies
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(path, encoding="utf-8")
                section = parser["Backend"]
                name = section["Name"].strip()
                bus_name = section["BusName"].strip()
            except (KeyError, configparser.Error, UnicodeDecodeError, OSError) as error:
                # One broken descriptor must never take the whole service down.
                print(f"luma-cast: ignoring backend descriptor {path}: {error}", flush=True)
                continue
            protocols = [p.strip() for p in section.get("Protocols", name).split(";") if p.strip()]
            found.setdefault(name, Descriptor(name, bus_name, protocols, str(path)))
    return list(found.values())


def _unpack(variant):
    return variant.unpack() if isinstance(variant, GLib.Variant) else variant


@dataclass
class Backend:
    descriptor: Descriptor
    owner: str | None = None
    state: str = "stopped"        # running | stopped | crashed | missing
    restarts: int = 0
    last_crash: float = 0.0
    capabilities: dict = field(default_factory=dict)
    discovering: bool = False
    watch_id: int = 0
    subscriptions: list[int] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.descriptor.name


class BackendManager:
    """Owns the connections to every backend and forwards their events to the service."""

    def __init__(self, connection: Gio.DBusConnection, *, on_endpoint_added, on_endpoint_removed,
                 on_backend_lost, on_backends_changed) -> None:
        self.connection = connection
        self.on_endpoint_added = on_endpoint_added
        self.on_endpoint_removed = on_endpoint_removed
        self.on_backend_lost = on_backend_lost
        self.on_backends_changed = on_backends_changed
        self.backends: dict[str, Backend] = {}
        self.discovery_options: dict | None = None
        self.reload()

    def reload(self) -> None:
        for descriptor in load_descriptors():
            if descriptor.name in self.backends:
                continue
            backend = Backend(descriptor)
            backend.watch_id = Gio.bus_watch_name_on_connection(
                self.connection, descriptor.bus_name, Gio.BusNameWatcherFlags.NONE,
                lambda c, n, owner, b=backend: self._appeared(b, owner),
                lambda c, n, b=backend: self._vanished(b))
            self.backends[descriptor.name] = backend

    def summary(self) -> dict[str, dict]:
        return {name: {"state": b.state, "protocols": b.descriptor.protocols, "restarts": b.restarts}
                for name, b in self.backends.items()}

    # -- name tracking ----------------------------------------------------------------------

    def _appeared(self, backend: Backend, owner: str) -> None:
        backend.owner = owner
        backend.state = "running"
        for sub in backend.subscriptions:
            self.connection.signal_unsubscribe(sub)
        backend.subscriptions = [
            self.connection.signal_subscribe(owner, BACKEND_IFACE, signal, BACKEND_PATH, None,
                                             Gio.DBusSignalFlags.NONE, handler)
            for signal, handler in (
                ("EndpointAdded", lambda *a, b=backend: self._endpoint_signal(b, a[5], added=True)),
                ("EndpointChanged", lambda *a, b=backend: self._endpoint_signal(b, a[5], added=True)),
                ("EndpointRemoved", lambda *a, b=backend: self._endpoint_signal(b, a[5], added=False)),
            )]
        # Capabilities may change while the backend runs (Miracast's
        # wifi-direct-available follows the Wi-Fi Direct device).
        backend.subscriptions.append(self.connection.signal_subscribe(
            owner, "org.freedesktop.DBus.Properties", "PropertiesChanged", BACKEND_PATH, None,
            Gio.DBusSignalFlags.NONE, lambda *a, b=backend: self._properties_changed(b, a[5])))
        try:
            reply = self.connection.call_sync(
                owner, BACKEND_PATH, "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (BACKEND_IFACE, "Capabilities")), GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NO_AUTO_START, 2000, None)
            backend.capabilities = reply.unpack()[0]
        except GLib.Error:
            backend.capabilities = {}
        if self.discovery_options is not None:
            self._start_discovery(backend)
        self._resync(backend)
        self.on_backends_changed()

    def _vanished(self, backend: Backend) -> None:
        was_running = backend.owner is not None
        backend.owner = None
        for sub in backend.subscriptions:
            self.connection.signal_unsubscribe(sub)
        backend.subscriptions = []
        backend.discovering = False
        if was_running:
            backend.state = "crashed" if self.on_backend_lost(backend.name) else "stopped"
            if backend.state == "crashed":
                backend.restarts += 1
                backend.last_crash = time.monotonic()
            self.on_endpoint_removed(backend.name, None)
            if self.discovery_options is not None:
                delay = RESTART_BACKOFF[min(backend.restarts - 1, len(RESTART_BACKOFF) - 1)] if backend.restarts else 1
                GLib.timeout_add_seconds(delay, lambda b=backend: (self._activate(b), False)[1])
        self.on_backends_changed()

    def _properties_changed(self, backend: Backend, parameters) -> None:
        interface, changed, _invalidated = parameters.unpack()
        if interface != BACKEND_IFACE or "Capabilities" not in changed:
            return
        backend.capabilities = dict(changed["Capabilities"])
        self.on_backends_changed()

    def _endpoint_signal(self, backend: Backend, parameters, added: bool) -> None:
        values = parameters.unpack()
        if added:
            endpoint_id, info = values
            self.on_endpoint_added(backend.name, endpoint_id, info)
        else:
            self.on_endpoint_removed(backend.name, values[0])

    def _resync(self, backend: Backend) -> None:
        def done(conn, result):
            try:
                endpoints = conn.call_finish(result).unpack()[0]
            except GLib.Error:
                return
            for endpoint_id, info in endpoints.items():
                self.on_endpoint_added(backend.name, endpoint_id, info)
        self.connection.call(backend.owner, BACKEND_PATH, BACKEND_IFACE, "GetEndpoints", None,
                             GLib.VariantType("(a{sa{sv}})"), Gio.DBusCallFlags.NO_AUTO_START, 5000, None, done)

    # -- discovery ------------------------------------------------------------------------------

    def _activate(self, backend: Backend) -> None:
        if backend.owner is not None:
            return

        def done(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as error:
                if "ServiceUnknown" in (error.message or "") or "not provided" in (error.message or ""):
                    backend.state = "missing"
                    self.on_backends_changed()
        self.connection.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "StartServiceByName", GLib.Variant("(su)", (backend.descriptor.bus_name, 0)),
                             None, Gio.DBusCallFlags.NONE, 25000, None, done)

    def _start_discovery(self, backend: Backend) -> None:
        options = {k: GLib.Variant("b", bool(v)) for k, v in (self.discovery_options or {}).items()}
        self.connection.call(backend.owner, BACKEND_PATH, BACKEND_IFACE, "StartDiscovery",
                             GLib.Variant("(a{sv})", (options,)), None, Gio.DBusCallFlags.NO_AUTO_START,
                             10000, None, None)
        backend.discovering = True

    def start_discovery(self, options: dict) -> None:
        self.discovery_options = dict(options)
        for backend in self.backends.values():
            if backend.owner is None:
                self._activate(backend)
            else:
                self._start_discovery(backend)

    def stop_discovery(self) -> None:
        self.discovery_options = None
        for backend in self.backends.values():
            if backend.owner is not None and backend.discovering:
                self.connection.call(backend.owner, BACKEND_PATH, BACKEND_IFACE, "StopDiscovery", None, None,
                                     Gio.DBusCallFlags.NO_AUTO_START, 5000, None, None)
                backend.discovering = False

    def forget(self, backend_name: str, endpoint_id: str) -> None:
        backend = self.backends.get(backend_name)
        if backend is None:
            return
        self.connection.call(backend.descriptor.bus_name, BACKEND_PATH, BACKEND_IFACE, "ForgetEndpoint",
                             GLib.Variant("(s)", (endpoint_id,)), None, Gio.DBusCallFlags.NONE, 10000, None, None)

    def probe(self, name: str, endpoint_id: str, options: dict, callback) -> None:
        """Calls the backend's Probe; callback(result dict or None, error name or "")."""
        backend = self.backends.get(name)
        if backend is None or backend.owner is None:
            callback(None, "Unavailable")
            return
        variant_options = {k: GLib.Variant("u", int(v)) if k == "timeout-ms" else GLib.Variant("b", bool(v))
                           for k, v in options.items()}

        def done(conn, result):
            try:
                callback(dict(conn.call_finish(result).unpack()[0]), "")
            except GLib.Error as error:
                remote = Gio.DBusError.get_remote_error(error) or ""
                callback(None, remote.rsplit(".", 1)[-1] or "Failed")
        timeout = int(options.get("timeout-ms", 2000)) + 1000
        self.connection.call(backend.owner, BACKEND_PATH, BACKEND_IFACE, "Probe",
                             GLib.Variant("(sa{sv})", (endpoint_id, variant_options)),
                             GLib.VariantType("(a{sv})"), Gio.DBusCallFlags.NO_AUTO_START, timeout, None, done)

    def get(self, name: str) -> Backend | None:
        return self.backends.get(name)


class BackendSession:
    """A connection to one receiver through one backend."""

    SIGNALS = ("Connected", "AuthRequested", "AuthCancelled", "KeyframeRequested", "BitrateHint",
               "Stats", "MediaStatus", "Ended")

    def __init__(self, manager: BackendManager, backend: Backend, endpoint_id: str, handlers: dict) -> None:
        self.manager = manager
        self.connection = manager.connection
        self.backend = backend
        self.endpoint_id = endpoint_id
        self.handlers = handlers
        self.path: str | None = None
        self.owner: str | None = None
        self._subs: list[int] = []
        self.ended = False

    def connect(self, options: dict, on_error) -> None:
        bus_name = self.backend.descriptor.bus_name
        variant_options = {k: GLib.Variant("b", v) if isinstance(v, bool) else GLib.Variant("s", str(v))
                           for k, v in options.items()}

        self._early: list[tuple[str, str, GLib.Variant]] = []
        self.owner = self.backend.owner
        # Subscribe before calling Connect, on every path of the backend, so a
        # Connected emitted right after the reply is never missed.
        for signal in self.SIGNALS:
            self._subs.append(self.connection.signal_subscribe(
                self.owner or bus_name, SESSION_IFACE, signal, None, None, Gio.DBusSignalFlags.NONE,
                lambda c, s, path, i, name, params: self._on_signal(path, name, params)))

        def done(conn, result):
            try:
                self.path = conn.call_finish(result).unpack()[0]
            except GLib.Error as error:
                on_error(error)
                return
            if self.owner is None:
                self.owner = self.backend.owner
            early, self._early = self._early, []
            for path, name, params in early:
                if path == self.path:
                    self._dispatch(name, params)
        self.connection.call(bus_name, BACKEND_PATH, BACKEND_IFACE, "Connect",
                             GLib.Variant("(sa{sv})", (self.endpoint_id, variant_options)),
                             GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, 20000, None, done)

    def _on_signal(self, path: str, name: str, params: GLib.Variant) -> None:
        if self.path is None:
            self._early.append((path, name, params))
        elif path == self.path:
            self._dispatch(name, params)

    def _dispatch(self, name: str, params: GLib.Variant) -> None:
        handler = self.handlers.get(name)
        if name == "Ended":
            self.ended = True
        if handler:
            handler(*params.unpack())

    def _call(self, method: str, parameters=None, fd_list=None, callback=None, timeout=10000) -> None:
        if not self.path or not self.owner:
            return

        def done(conn, result):
            try:
                if fd_list is not None:
                    conn.call_with_unix_fd_list_finish(result)
                else:
                    conn.call_finish(result)
                ok, error = True, None
            except GLib.Error as err:
                ok, error = False, err
            if callback:
                callback(ok, error)
        if fd_list is not None:
            self.connection.call_with_unix_fd_list(self.owner, self.path, SESSION_IFACE, method, parameters, None,
                                                   Gio.DBusCallFlags.NO_AUTO_START, timeout, fd_list, None, done)
        else:
            self.connection.call(self.owner, self.path, SESSION_IFACE, method, parameters, None,
                                 Gio.DBusCallFlags.NO_AUTO_START, timeout, None, done)

    def start_stream(self, stream: dict, fd: int, callback) -> None:
        fd_list = Gio.UnixFDList.new()
        index = fd_list.append(fd)
        stream = dict(stream)
        stream["fd"] = GLib.Variant("h", index)
        self._call("StartStream", GLib.Variant("(a{sv})", (stream,)), fd_list=fd_list, callback=callback)

    def update_stream(self, stream: dict) -> None:
        self._call("UpdateStream", GLib.Variant("(a{sv})", (stream,)))

    def submit_auth(self, prompt_id: str, response: dict) -> None:
        self._call("SubmitAuth", GLib.Variant("(sa{sv})", (prompt_id, response)))

    def load_media(self, media: dict, callback=None) -> None:
        self._call("LoadMedia", GLib.Variant("(a{sv})", (media,)), callback=callback)

    def media_control(self, action: str, arguments: dict) -> None:
        self._call("MediaControl", GLib.Variant("(sa{sv})", (action, arguments)))

    def stop(self) -> None:
        if not self.ended:
            self._call("Stop", timeout=3000)
        self.close()

    def close(self) -> None:
        for sub in self._subs:
            self.connection.signal_unsubscribe(sub)
        self._subs = []
