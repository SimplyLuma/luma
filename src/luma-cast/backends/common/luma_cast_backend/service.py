# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Gio implementation of the backend side of org.projectluma.Cast1.Backend.

Contract: docs/architecture/luma-cast-backends.md. A protocol backend
subclasses Backend and BackendSession and implements the protocol hooks; this
module owns the bus name, object export, a{sv} typing, fd hand-off, caller
checks and the idle exit rule.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, Iterable, List, Optional

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

log = logging.getLogger("luma-cast-backend")

INTERFACE_XML_PATHS = (
    os.environ.get("LUMA_CAST_BACKEND_XML", ""),
    "/usr/share/dbus-1/interfaces/org.projectluma.Cast1.Backend.xml",
)
BACKEND_PATH = "/org/projectluma/Cast1/Backend"
BACKEND_IFACE = "org.projectluma.Cast1.Backend"
SESSION_IFACE = "org.projectluma.Cast1.BackendSession"
CORE_BUS_NAME = "org.projectluma.Cast1"
ERROR_PREFIX = "org.projectluma.Cast1.Error."
IDLE_EXIT_SECONDS = 30
PROBE_TIMEOUT_MS = 3000

# Keys whose D-Bus type is not the obvious one for their Python value.
KEY_TYPES: Dict[str, str] = {
    "signal": "i",
    "position": "x",
    "duration": "x",
    "volume": "d",
    "level": "d",
    "max-framerate": "d",
    "packet-loss": "d",
    "frames-dropped": "t",
    "preferred-mode": "(uud)",
    "modes": "a(uud)",
    "audio-rates": "au",
    "codec-data": "ay",
    "max-width": "u",
    "max-height": "u",
    "probe-ms": "u",
    # Beam route capability keys (docs/beam/routes.md section 4)
    "max_width": "u",
    "max_height": "u",
    "max_fps": "u",
    "probe_ms": "u",
}

ENDED_CODES = frozenset({
    "", "no-answer", "code-rejected", "declined", "receiver-busy", "wifi-direct-busy",
    "wifi-direct-disabled", "lost-connection", "unsupported-source", "backend-failed",
})


def to_variant(key: str, value: Any) -> GLib.Variant:
    sig = KEY_TYPES.get(key)
    if key == "modes" and isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        sig = "as"  # Beam route modes; endpoint info "modes" are display modes a(uud)
    if sig == "(uud)":
        w, h, r = value
        return GLib.Variant(sig, (int(w), int(h), float(r)))
    if sig == "a(uud)":
        return GLib.Variant(sig, [(int(w), int(h), float(r)) for w, h, r in value])
    if sig:
        if sig == "ay":
            return GLib.Variant(sig, bytes(value))
        return GLib.Variant(sig, value)
    if isinstance(value, GLib.Variant):
        return value
    if isinstance(value, bool):
        return GLib.Variant("b", value)
    if isinstance(value, int):
        return GLib.Variant("u" if 0 <= value < 2 ** 32 else "x", value)
    if isinstance(value, float):
        return GLib.Variant("d", value)
    if isinstance(value, str):
        return GLib.Variant("s", value)
    if isinstance(value, (bytes, bytearray)):
        return GLib.Variant("ay", bytes(value))
    if isinstance(value, dict):
        return GLib.Variant("a{sv}", {k: to_variant(k, v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        if all(isinstance(v, str) for v in value):
            return GLib.Variant("as", list(value))
        if all(isinstance(v, int) and not isinstance(v, bool) for v in value):
            return GLib.Variant("au", list(value))
    raise TypeError(f"cannot convert {key}={value!r} to a D-Bus value")


def to_vardict(info: Dict[str, Any]) -> Dict[str, GLib.Variant]:
    return {k: to_variant(k, v) for k, v in info.items() if v is not None}


def load_interface_info() -> Gio.DBusNodeInfo:
    for path in INTERFACE_XML_PATHS:
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return Gio.DBusNodeInfo.new_for_xml(f.read())
    raise FileNotFoundError(
        "org.projectluma.Cast1.Backend.xml not found; install luma-cast or set "
        "LUMA_CAST_BACKEND_XML")


class DBusError(Exception):
    def __init__(self, name: str, message: str):
        super().__init__(message)
        self.name = ERROR_PREFIX + name


class BackendSession:
    """One protocol session. Subclasses implement the on_* hooks."""

    def __init__(self, backend: "Backend", number: int, endpoint_id: str,
                 options: Dict[str, Any]):
        self.backend = backend
        self.path = f"{BACKEND_PATH}/sessions/{number}"
        self.endpoint_id = endpoint_id
        self.options = options
        self.state = "connecting"
        self.receiver: Dict[str, Any] = {}
        self._registration = 0
        self._ended = False
        # Set by the Beam route adapter for casts it runs itself: observer(event, *args).
        self.observer = None

    def _observe(self, event: str, *args: Any) -> None:
        if self.observer is not None:
            try:
                self.observer(event, *args)
            except Exception:  # noqa: BLE001
                log.exception("route observer failed on %s", event)

    # -- hooks ---------------------------------------------------------
    def on_connect(self) -> None:
        raise NotImplementedError

    def on_start_stream(self, stream: Dict[str, Any], fds: List[int]) -> None:
        raise DBusError("NotSupported", "this backend does not stream")

    def on_update_stream(self, stream: Dict[str, Any]) -> None:
        pass

    def on_submit_auth(self, prompt_id: str, response: Dict[str, Any]) -> None:
        raise DBusError("NotFound", "no prompt is open")

    def on_load_media(self, media: Dict[str, Any]) -> None:
        raise DBusError("NotSupported", "this backend cannot play media")

    def on_media_control(self, action: str, arguments: Dict[str, Any]) -> None:
        raise DBusError("NotSupported", "this backend cannot control media")

    def on_stop(self) -> None:
        self.ended("", "")

    # -- emitters --------------------------------------------------------
    def _emit(self, signal: str, params: Optional[GLib.Variant]) -> None:
        conn = self.backend.connection
        if conn is None:
            return
        conn.emit_signal(self.backend.core_unique_name, self.path, SESSION_IFACE,
                         signal, params)

    def _set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        self.backend.connection and self.backend.connection.emit_signal(
            self.backend.core_unique_name, self.path, "org.freedesktop.DBus.Properties",
            "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (SESSION_IFACE, {"State": GLib.Variant("s", state)}, [])))

    def set_state(self, state: str) -> None:
        if not self._ended:
            self._set_state(state)

    def connected(self, receiver: Dict[str, Any]) -> None:
        self.receiver = receiver
        self._set_state("connected")
        self._emit("Connected", GLib.Variant("(a{sv})", (to_vardict(receiver),)))
        self._observe("connected", receiver)

    def auth_requested(self, prompt_id: str, kind: str, details: Dict[str, Any]) -> None:
        self._set_state("waiting")
        self._emit("AuthRequested", GLib.Variant("(ssa{sv})", (prompt_id, kind,
                                                                to_vardict(details))))
        self._observe("auth", prompt_id, kind, details)

    def auth_cancelled(self, prompt_id: str, reason: str) -> None:
        self._emit("AuthCancelled", GLib.Variant("(ss)", (prompt_id, reason)))

    def keyframe_requested(self) -> None:
        self._emit("KeyframeRequested", None)

    def bitrate_hint(self, bps: int) -> None:
        self._emit("BitrateHint", GLib.Variant("(u)", (max(0, int(bps)),)))

    def stats(self, stats: Dict[str, Any]) -> None:
        self._emit("Stats", GLib.Variant("(a{sv})", (to_vardict(stats),)))

    def media_status(self, status: Dict[str, Any]) -> None:
        self._emit("MediaStatus", GLib.Variant("(a{sv})", (to_vardict(status),)))
        self._observe("media-status", status)

    def ended(self, code: str, message: str) -> None:
        if self._ended:
            return
        if code not in ENDED_CODES:
            log.warning("unknown end code %r, reporting backend-failed", code)
            message = f"{code}: {message}"
            code = "backend-failed"
        self._set_state("ended")
        self._ended = True
        self._emit("Ended", GLib.Variant("(ss)", (code, message)))
        self._observe("ended", code, message)
        self.backend._session_finished(self)

    # -- D-Bus plumbing ---------------------------------------------------
    def export(self, connection: Gio.DBusConnection, info: Gio.DBusInterfaceInfo) -> None:
        self._registration = connection.register_object(
            self.path, info, self._method_call, self._get_property, None)

    def unexport(self) -> None:
        if self._registration and self.backend.connection:
            self.backend.connection.unregister_object(self._registration)
        self._registration = 0

    def _get_property(self, _conn, _sender, _path, _iface, name):
        if name == "Endpoint":
            return GLib.Variant("s", self.endpoint_id)
        if name == "State":
            return GLib.Variant("s", self.state)
        if name == "Receiver":
            return GLib.Variant("a{sv}", to_vardict(self.receiver))
        return None

    def _method_call(self, conn, sender, path, iface, method, params, invocation):
        if not self.backend.caller_allowed(sender):
            invocation.return_dbus_error(ERROR_PREFIX + "AccessDenied",
                                         "only the luma-cast core may call backends")
            return
        try:
            args = params.unpack()
            if method == "StartStream":
                fds = []
                fd_list = invocation.get_message().get_unix_fd_list()
                stream = dict(args[0])
                for key in ("fd", "pipewire-fd"):
                    if key in stream and fd_list is not None:
                        stream[key] = fd_list.get(stream[key])
                        fds.append(stream[key])
                self.on_start_stream(stream, fds)
            elif method == "UpdateStream":
                self.on_update_stream(dict(args[0]))
            elif method == "SubmitAuth":
                self.on_submit_auth(args[0], dict(args[1]))
            elif method == "LoadMedia":
                self.on_load_media(dict(args[0]))
            elif method == "MediaControl":
                self.on_media_control(args[0], dict(args[1]))
            elif method == "Stop":
                self.on_stop()
            else:
                raise DBusError("NotSupported", method)
            invocation.return_value(None)
        except DBusError as e:
            invocation.return_dbus_error(e.name, str(e))
        except Exception as e:  # noqa: BLE001 - a backend must answer every call
            log.exception("%s failed", method)
            invocation.return_dbus_error(ERROR_PREFIX + "Failed", str(e))


class Backend:
    """Backend object. Subclasses set the class attributes and hooks."""

    name = ""
    bus_name = ""
    protocols: Iterable[str] = ()
    session_class = BackendSession
    # Serve org.projectluma.Beam1.Route.<route_name or name> too (luma_cast_backend.route).
    beam_route = True
    route_name = ""

    def __init__(self, loop: GLib.MainLoop, *, allow_any_caller: bool = False,
                 idle_exit: bool = True):
        self.loop = loop
        self.connection: Optional[Gio.DBusConnection] = None
        self.core_unique_name: Optional[str] = None  # None broadcasts
        self.allow_any_caller = allow_any_caller or bool(
            os.environ.get("LUMA_CAST_BACKEND_ALLOW_ANY_CALLER"))
        self.idle_exit = idle_exit
        self.discovering = False
        self.available = True
        self.unavailable_reason = ""
        self.endpoints: Dict[str, Dict[str, Any]] = {}
        self.sessions: Dict[str, BackendSession] = {}
        self._next_session = 1
        self._node: Optional[Gio.DBusNodeInfo] = None
        self._idle_source = 0
        self._discovery_clients: set = set()
        self.route = None
        if self.beam_route:
            from .route import RouteAdapter  # noqa: PLC0415
            self.route = RouteAdapter(self, self.route_name or self.name)

    # -- hooks -------------------------------------------------------------
    def capabilities(self) -> Dict[str, Any]:
        return {}

    def max_sessions(self) -> int:
        return 1

    def on_start_discovery(self, options: Dict[str, Any]) -> None:
        pass

    def on_stop_discovery(self) -> None:
        pass

    def on_forget_endpoint(self, endpoint_id: str) -> None:
        pass

    def on_probe(self, endpoint_id: str, options: Dict[str, Any], reply) -> None:
        """Query the receiver and call reply(dict) once.

        Keys are the Beam route capability keys (docs/beam/routes.md section 4;
        luma_cast_backend.routecaps). A failed probe replies ready=False with a
        reason. The default adds nothing to what the endpoint advertised.
        Backends that block run the query in a thread and deliver with
        GLib.idle_add.
        """
        reply({"probed": "advertised"})

    # -- endpoints ---------------------------------------------------------
    def set_endpoint(self, endpoint_id: str, info: Dict[str, Any]) -> None:
        info = {k: v for k, v in info.items() if v is not None}
        old = self.endpoints.get(endpoint_id)
        if old == info:
            return
        self.endpoints[endpoint_id] = info
        if self.available:
            self._emit_backend("EndpointChanged" if old else "EndpointAdded",
                               GLib.Variant("(sa{sv})", (endpoint_id, to_vardict(info))))
        if self.route:
            self.route.endpoint_changed(endpoint_id)

    def remove_endpoint(self, endpoint_id: str) -> None:
        if self.endpoints.pop(endpoint_id, None) is not None and self.available:
            self._emit_backend("EndpointRemoved", GLib.Variant("(s)", (endpoint_id,)))
            if self.route:
                self.route.endpoint_removed(endpoint_id)

    def set_available(self, available: bool, reason: str = "") -> None:
        if available == self.available and reason == self.unavailable_reason:
            return
        self.available, self.unavailable_reason = available, reason
        self._properties_changed({"Available": GLib.Variant("b", available),
                                  "UnavailableReason": GLib.Variant("s", reason)})
        if self.route:
            self.route.availability_changed()
        if available:
            for eid, info in self.endpoints.items():
                self._emit_backend("EndpointAdded",
                                   GLib.Variant("(sa{sv})", (eid, to_vardict(info))))

    def discovery_client(self, client: str, active: bool, options: Optional[Dict[str, Any]] = None) -> None:
        """Discovery runs while the core ("cast") or luma-nearbyd ("route") wants it."""
        was = bool(self._discovery_clients)
        if active:
            self._discovery_clients.add(client)
        else:
            self._discovery_clients.discard(client)
        self.discovering = bool(self._discovery_clients)
        if active:
            self.on_start_discovery(options or {})  # idempotent; a repeat start searches again
        elif was and not self.discovering:
            self.on_stop_discovery()

    # -- bus -----------------------------------------------------------------
    def caller_allowed(self, sender: str) -> bool:
        if self.allow_any_caller or self.connection is None:
            return True
        try:
            reply = self.connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetNameOwner", GLib.Variant("(s)", (CORE_BUS_NAME,)),
                GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 1000, None)
            owner = reply.unpack()[0]
        except GLib.Error:
            return False
        self.core_unique_name = owner
        return owner == sender

    def run(self) -> None:
        self._node = load_interface_info()
        Gio.bus_own_name(Gio.BusType.SESSION, self.bus_name,
                         Gio.BusNameOwnerFlags.DO_NOT_QUEUE,
                         self._on_bus_acquired, None, self._on_name_lost)
        self._arm_idle_exit()

    def _on_bus_acquired(self, connection, _name):
        self.connection = connection
        connection.register_object(BACKEND_PATH, self._node.lookup_interface(BACKEND_IFACE),
                                   self._method_call, self._get_property, None)
        log.info("%s backend on %s", self.name, self.bus_name)
        if self.route:
            self.route.export(connection)

    def _on_name_lost(self, _connection, name):
        log.error("could not own %s (another instance?)", name)
        self.loop.quit()

    def _emit_backend(self, signal: str, params: Optional[GLib.Variant]) -> None:
        if self.connection:
            self.connection.emit_signal(self.core_unique_name, BACKEND_PATH, BACKEND_IFACE,
                                        signal, params)

    def _properties_changed(self, changed: Dict[str, GLib.Variant]) -> None:
        if self.connection:
            self.connection.emit_signal(
                self.core_unique_name, BACKEND_PATH, "org.freedesktop.DBus.Properties",
                "PropertiesChanged", GLib.Variant("(sa{sv}as)", (BACKEND_IFACE, changed, [])))

    def _get_property(self, _conn, _sender, _path, _iface, name):
        values = {
            "Version": GLib.Variant("u", 1),
            "Protocols": GLib.Variant("as", list(self.protocols)),
            "Capabilities": GLib.Variant("a{sv}", to_vardict(
                dict(self.capabilities(), **{"max-sessions": self.max_sessions()}))),
            "Discovering": GLib.Variant("b", self.discovering),
            "Available": GLib.Variant("b", self.available),
            "UnavailableReason": GLib.Variant("s", self.unavailable_reason),
        }
        return values.get(name)

    def _method_call(self, conn, sender, path, iface, method, params, invocation):
        if not self.caller_allowed(sender):
            invocation.return_dbus_error(ERROR_PREFIX + "AccessDenied",
                                         "only the luma-cast core may call backends")
            return
        try:
            args = params.unpack()
            if method == "StartDiscovery":
                self.discovery_client("cast", True, dict(args[0]))
                for eid, info in self.endpoints.items():
                    self._emit_backend("EndpointAdded",
                                       GLib.Variant("(sa{sv})", (eid, to_vardict(info))))
                self._properties_changed({"Discovering": GLib.Variant("b", True)})
                invocation.return_value(None)
            elif method == "StopDiscovery":
                self.discovery_client("cast", False)
                self._properties_changed({"Discovering": GLib.Variant("b", False)})
                invocation.return_value(None)
            elif method == "GetEndpoints":
                invocation.return_value(GLib.Variant(
                    "(a{sa{sv}})",
                    ({k: to_vardict(v) for k, v in self.endpoints.items()}
                     if self.available else {},)))
            elif method == "Connect":
                session = self.connect(args[0], dict(args[1]))
                invocation.return_value(GLib.Variant("(o)", (session.path,)))
            elif method == "ForgetEndpoint":
                self.on_forget_endpoint(args[0])
                invocation.return_value(None)
            elif method == "Probe":
                self._probe(args[0], dict(args[1]), invocation)
            else:
                raise DBusError("NotSupported", method)
        except DBusError as e:
            invocation.return_dbus_error(e.name, str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("%s failed", method)
            invocation.return_dbus_error(ERROR_PREFIX + "Failed", str(e))
        self._arm_idle_exit()

    # -- probes ----------------------------------------------------------------
    def _probe(self, endpoint_id: str, options: Dict[str, Any], invocation) -> None:
        if endpoint_id not in self.endpoints:
            raise DBusError("NotFound", f"unknown endpoint {endpoint_id}")
        self.probe(endpoint_id, options, lambda result: invocation.return_value(
            GLib.Variant("(a{sv})", (to_vardict(result),))))

    def probe(self, endpoint_id: str, options: Dict[str, Any], deliver) -> None:
        """Run on_probe with the timeout and deliver(result) exactly once."""
        started = time.monotonic()
        timeout_ms = int(options.get("timeout_ms") or options.get("timeout-ms") or PROBE_TIMEOUT_MS)
        state = {"done": False, "timer": 0}

        def reply(result: Dict[str, Any]) -> None:
            if state["done"]:
                return
            state["done"] = True
            if state["timer"]:
                GLib.source_remove(state["timer"])
            result = {k: v for k, v in result.items() if v is not None}
            result.setdefault("ready", not result.get("reason"))
            result.setdefault("probe_ms", int((time.monotonic() - started) * 1000))
            deliver(result)
            self._arm_idle_exit()

        def expire() -> bool:
            state["timer"] = 0
            reply({"ready": False, "reason": "timeout"})
            return False
        state["timer"] = GLib.timeout_add(timeout_ms, expire)
        try:
            self.on_probe(endpoint_id, options, reply)
        except Exception as e:  # noqa: BLE001 - a probe failure is an answer
            log.exception("probe %s failed", endpoint_id)
            reply({"ready": False, "reason": "unreachable", "message": str(e)})

    # -- sessions ------------------------------------------------------------
    def connect(self, endpoint_id: str, options: Dict[str, Any]) -> BackendSession:
        if not self.available:
            raise DBusError("Unavailable", self.unavailable_reason or "backend unavailable")
        if endpoint_id not in self.endpoints:
            raise DBusError("NotFound", f"unknown endpoint {endpoint_id}")
        # Ended sessions stay exported for a few seconds so late property reads
        # work; they must not block the core's next Connect (a retry or the
        # next cast right after a stop).
        active = [s for s in self.sessions.values() if s.state != "ended"]
        if len(active) >= self.max_sessions():
            raise DBusError("Busy", "session limit reached")
        session = self.session_class(self, self._next_session, endpoint_id, options)
        self._next_session += 1
        self.sessions[session.path] = session
        if self.connection:
            session.export(self.connection, self._node.lookup_interface(SESSION_IFACE))
        GLib.idle_add(lambda: (session.on_connect(), False)[1])
        return session

    def _session_finished(self, session: BackendSession) -> None:
        def drop():
            self.sessions.pop(session.path, None)
            session.unexport()
            self._arm_idle_exit()
            return False
        GLib.timeout_add_seconds(5, drop)

    def _arm_idle_exit(self) -> None:
        if not self.idle_exit:
            return
        if self._idle_source:
            GLib.source_remove(self._idle_source)
            self._idle_source = 0
        if self.discovering or self.sessions:
            return

        def fire():
            self._idle_source = 0
            if not self.discovering and not self.sessions:
                log.info("idle for %d s, exiting", IDLE_EXIT_SECONDS)
                self.loop.quit()
            return False
        self._idle_source = GLib.timeout_add_seconds(IDLE_EXIT_SECONDS, fire)
