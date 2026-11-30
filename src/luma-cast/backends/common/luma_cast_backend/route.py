# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""org.projectluma.Beam1.Route for luma-cast backends (docs/beam/routes.md).

Every backend built on luma_cast_backend.service serves luma-nearbyd as a Beam
route from the same process: it owns org.projectluma.Beam1.Route.<name> next
to its Cast1 backend name and exports the route at /org/projectluma/Beam1/Route.

- Discovery, screens, probes and Forget map to the backend's own hooks.
- `media` casts run as a backend session in this process (LoadMedia).
- `mirror`, `extend` and `window` casts go through the luma-cast core
  (org.projectluma.Cast1.Connect with the `endpoint` option naming this
  backend's endpoint), so luma-cast keeps capture, composition, encoding and
  the ADR-053 capture rules; the core then drives this backend as usual.

Only the owner of org.projectluma.Beam1 (luma-nearbyd) may call the route.
"""

from __future__ import annotations

import itertools
import logging
from typing import Any, Callable, Dict, List, Optional

from gi.repository import Gio, GLib

from . import routecaps

log = logging.getLogger("luma-cast-backend")

ROUTE_PATH = "/org/projectluma/Beam1/Route"
ROUTE_IFACE = "org.projectluma.Beam1.Route"
ROUTE_BUS_PREFIX = "org.projectluma.Beam1.Route."
HOST_BUS_NAME = "org.projectluma.Beam1"
CAST_BUS_NAME = "org.projectluma.Cast1"
CAST_PATH = "/org/projectluma/Cast1"
CAST_IFACE = "org.projectluma.Cast1"
CAST_SESSION_IFACE = "org.projectluma.Cast1.Session"
ERROR_PREFIX = "org.projectluma.Beam1.Error."
VERSION = 1

# The org.projectluma.Beam1.Route interface (src/luma-nearbyd/data/dbus/org.projectluma.Beam1.Route.xml).
ROUTE_XML = """<node>
  <interface name="org.projectluma.Beam1.Route">
    <property name="Version" type="u" access="read"/>
    <property name="Available" type="b" access="read"/>
    <property name="UnavailableReason" type="s" access="read"/>
    <method name="StartDiscovery"><arg name="options" type="a{sv}" direction="in"/></method>
    <method name="StopDiscovery"/>
    <method name="GetScreens"><arg name="screens" type="aa{sv}" direction="out"/></method>
    <method name="Probe">
      <arg name="endpoint_id" type="s" direction="in"/>
      <arg name="options" type="a{sv}" direction="in"/>
      <arg name="capabilities" type="a{sv}" direction="out"/>
    </method>
    <method name="Start">
      <arg name="endpoint_id" type="s" direction="in"/>
      <arg name="mode" type="s" direction="in"/>
      <arg name="options" type="a{sv}" direction="in"/>
      <arg name="cast_id" type="s" direction="out"/>
    </method>
    <method name="Control">
      <arg name="cast_id" type="s" direction="in"/>
      <arg name="action" type="s" direction="in"/>
      <arg name="arguments" type="a{sv}" direction="in"/>
    </method>
    <method name="Stop">
      <arg name="cast_id" type="s" direction="in"/>
      <arg name="reason" type="s" direction="in"/>
    </method>
    <method name="Forget"><arg name="endpoint_id" type="s" direction="in"/></method>
    <method name="SetReceiverSettings"><arg name="settings" type="a{sv}" direction="in"/></method>
    <signal name="ScreensChanged">
      <arg name="added_or_changed" type="aa{sv}"/>
      <arg name="removed_ids" type="as"/>
    </signal>
    <signal name="CastChanged">
      <arg name="cast_id" type="s"/>
      <arg name="state" type="s"/>
      <arg name="details" type="a{sv}"/>
    </signal>
  </interface>
</node>"""

# Beam mode -> luma-cast core source
CORE_SOURCES = {"mirror": "screen", "extend": "extend", "window": "app"}
# luma-cast core session State -> Beam1.Session state
CORE_STATES = {"connecting": "connecting", "pairing": "needs-code", "streaming": "active",
               "reconnecting": "connecting", "ended": "ended"}
# luma-cast end codes -> Beam end reasons (docs/beam/api.md)
END_REASONS = {"": "stopped", "no-answer": "unreachable", "code-rejected": "code-rejected",
               "declined": "declined", "receiver-busy": "busy", "lost-connection": "connection-lost",
               "unsupported-source": "unsupported"}

ROUTE_TYPES = dict(routecaps.TYPES, endpoint_id="s", name="s", kind="s", addresses="as",
                   available="b", modes_hint="as", code_kind="s", media_action="s")


def variant(key: str, value: Any) -> GLib.Variant:
    if isinstance(value, GLib.Variant):
        return value
    sig = ROUTE_TYPES.get(key)
    if sig:
        return GLib.Variant(sig, value)
    if isinstance(value, bool):
        return GLib.Variant("b", value)
    if isinstance(value, int):
        return GLib.Variant("x", value)
    if isinstance(value, float):
        return GLib.Variant("d", value)
    if isinstance(value, dict):
        return GLib.Variant("a{sv}", vardict(value))
    if isinstance(value, (list, tuple)):
        return GLib.Variant("as", [str(v) for v in value])
    return GLib.Variant("s", str(value))


def vardict(values: Dict[str, Any]) -> Dict[str, GLib.Variant]:
    return {k: variant(k, v) for k, v in values.items() if v is not None}


class RouteError(Exception):
    def __init__(self, name: str, message: str):
        super().__init__(message)
        self.name = ERROR_PREFIX + name


class Cast:
    """One Route.Start: a local media session or a luma-cast core session."""

    def __init__(self, cast_id: str, endpoint_id: str, mode: str):
        self.cast_id = cast_id
        self.endpoint_id = endpoint_id
        self.mode = mode
        self.state = "connecting"
        self.session = None            # backend session (media)
        self.core_path = ""            # core session object (streaming modes)
        self.subscription = 0


class RouteAdapter:
    def __init__(self, backend, route_name: Optional[str] = None):
        self.backend = backend
        self.name = route_name or backend.name
        self.bus_name = ROUTE_BUS_PREFIX + self.name
        self.connection: Optional[Gio.DBusConnection] = None
        self.discovering = False
        self.learned: Dict[str, List[str]] = {}   # identifiers a probe found, per endpoint
        self.casts: Dict[str, Cast] = {}
        self._ids = itertools.count(1)
        self._registration = 0

    # -- bus -------------------------------------------------------------------------------
    def export(self, connection: Gio.DBusConnection) -> None:
        self.connection = connection
        info = Gio.DBusNodeInfo.new_for_xml(ROUTE_XML).lookup_interface(ROUTE_IFACE)
        self._registration = connection.register_object(ROUTE_PATH, info, self._method_call,
                                                        self._get_property, None)
        connection.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
            GLib.Variant("(su)", (self.bus_name, 4)), GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE, -1, None, self._on_name_requested)

    def _on_name_requested(self, connection, result) -> None:
        try:
            (code,) = connection.call_finish(result).unpack()
        except GLib.Error as e:
            log.warning("could not request %s: %s", self.bus_name, e.message)
            return
        if code not in (1, 4):  # primary owner, already owner
            log.warning("%s is owned by another process; not serving the Beam route", self.bus_name)
        else:
            log.info("%s route on %s", self.name, self.bus_name)

    def caller_allowed(self, sender: str) -> bool:
        if self.backend.allow_any_caller or self.connection is None:
            return True
        try:
            reply = self.connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                GLib.Variant("(s)", (HOST_BUS_NAME,)), GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                1000, None)
        except GLib.Error:
            return False
        return reply.unpack()[0] == sender

    def _emit(self, signal: str, params: GLib.Variant) -> None:
        if self.connection:
            self.connection.emit_signal(None, ROUTE_PATH, ROUTE_IFACE, signal, params)

    def _get_property(self, _conn, _sender, _path, _iface, name):
        return {"Version": GLib.Variant("u", VERSION),
                "Available": GLib.Variant("b", self.backend.available),
                "UnavailableReason": GLib.Variant("s", self.backend.unavailable_reason)}.get(name)

    def availability_changed(self) -> None:
        if self.connection:
            self.connection.emit_signal(
                None, ROUTE_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (ROUTE_IFACE, {
                    "Available": GLib.Variant("b", self.backend.available),
                    "UnavailableReason": GLib.Variant("s", self.backend.unavailable_reason)}, [])))

    # -- screens ----------------------------------------------------------------------------
    def screen(self, endpoint_id: str) -> Dict[str, Any]:
        entry = routecaps.screen_entry(endpoint_id, self.backend.endpoints[endpoint_id])
        for identifier in self.learned.get(endpoint_id, ()):
            if identifier not in entry["identifiers"]:
                entry["identifiers"].append(identifier)
        return entry

    def screens(self) -> List[Dict[str, Any]]:
        if not self.backend.available:
            return []
        return [self.screen(eid) for eid in self.backend.endpoints]

    def endpoint_changed(self, endpoint_id: str) -> None:
        if self.discovering and self.backend.available and endpoint_id in self.backend.endpoints:
            self._emit("ScreensChanged", GLib.Variant("(aa{sv}as)", ([vardict(self.screen(endpoint_id))], [])))

    def endpoint_removed(self, endpoint_id: str) -> None:
        self.learned.pop(endpoint_id, None)
        if self.discovering:
            self._emit("ScreensChanged", GLib.Variant("(aa{sv}as)", ([], [endpoint_id])))

    # -- method calls -----------------------------------------------------------------------
    def _method_call(self, conn, sender, path, iface, method, params, invocation):
        if not self.caller_allowed(sender):
            invocation.return_dbus_error(ERROR_PREFIX + "PermissionDenied",
                                         "only luma-nearbyd may call routes")
            return
        try:
            args = params.unpack()
            if method == "StartDiscovery":
                self.discovering = True
                self.backend.discovery_client("route", True, dict(args[0]))
                invocation.return_value(None)
                if self.backend.endpoints:
                    self._emit("ScreensChanged", GLib.Variant("(aa{sv}as)", (
                        [vardict(s) for s in self.screens()], [])))
            elif method == "StopDiscovery":
                self.discovering = False
                self.backend.discovery_client("route", False)
                invocation.return_value(None)
            elif method == "GetScreens":
                invocation.return_value(GLib.Variant("(aa{sv})", ([vardict(s) for s in self.screens()],)))
            elif method == "Probe":
                self.probe(args[0], dict(args[1]), lambda caps: invocation.return_value(
                    GLib.Variant("(a{sv})", (vardict(caps),))))
            elif method == "Start":
                invocation.return_value(GLib.Variant("(s)", (self.start(args[0], args[1], dict(args[2])),)))
            elif method == "Control":
                self.control(args[0], args[1], dict(args[2]))
                invocation.return_value(None)
            elif method == "Stop":
                self.stop(args[0], args[1])
                invocation.return_value(None)
            elif method == "Forget":
                self.learned.pop(args[0], None)
                self.backend.on_forget_endpoint(args[0])
                invocation.return_value(None)
            elif method == "SetReceiverSettings":
                invocation.return_value(None)  # out route: nothing to advertise
            else:
                raise RouteError("NotSupported", method)
        except RouteError as e:
            invocation.return_dbus_error(e.name, str(e))
        except Exception as e:  # noqa: BLE001 - a route answers every call
            name = getattr(e, "name", "")
            if name.startswith("org.projectluma."):
                invocation.return_dbus_error(ERROR_PREFIX + name.rsplit(".", 1)[-1], str(e))
            else:
                log.exception("route %s failed", method)
                invocation.return_dbus_error(ERROR_PREFIX + "Failed", str(e))
        self.backend._arm_idle_exit()

    def probe(self, endpoint_id: str, options: Dict[str, Any], deliver: Callable[[Dict[str, Any]], None]) -> None:
        if endpoint_id not in self.backend.endpoints:
            raise RouteError("NotFound", f"unknown endpoint {endpoint_id}")

        def done(result: Dict[str, Any]) -> None:
            caps = routecaps.clean(result)
            if caps.get("ready", True) and "modes" not in caps:
                caps["modes"] = routecaps.modes_for_sources(
                    self.backend.endpoints.get(endpoint_id, {}).get("sources") or ())
            if "latency" not in caps and endpoint_id in self.backend.endpoints:
                caps["latency"] = routecaps.latency_for(self.backend.endpoints[endpoint_id])
            found = [i for i in caps.get("identifiers", []) if i.split(":", 1)[0] in routecaps.STRONG]
            known = self.learned.get(endpoint_id, [])
            new = [i for i in found if i not in known]
            if new:
                self.learned[endpoint_id] = known + new
                GLib.idle_add(lambda: (self.endpoint_changed(endpoint_id), False)[1])
            deliver(caps)
        self.backend.probe(endpoint_id, options, done)

    # -- casts -------------------------------------------------------------------------------
    def _changed(self, cast: Cast, state: str, **details: Any) -> None:
        if cast.state == "ended":
            return
        cast.state = state
        self._emit("CastChanged", GLib.Variant("(ssa{sv})", (cast.cast_id, state, vardict(details))))
        if state == "ended":
            self._finish(cast)

    def _finish(self, cast: Cast) -> None:
        if cast.subscription and self.connection:
            self.connection.signal_unsubscribe(cast.subscription)
            cast.subscription = 0
        def drop() -> bool:
            self.casts.pop(cast.cast_id, None)
            self.backend._arm_idle_exit()
            return False
        GLib.timeout_add_seconds(5, drop)

    def start(self, endpoint_id: str, mode: str, options: Dict[str, Any]) -> str:
        if not self.backend.available:
            raise RouteError("Unavailable", self.backend.unavailable_reason or "route unavailable")
        if endpoint_id not in self.backend.endpoints:
            raise RouteError("NotFound", f"unknown endpoint {endpoint_id}")
        cast = Cast(f"{self.name}-{next(self._ids)}", endpoint_id, mode)
        if mode == "media" and not getattr(self.backend, "media", True):
            raise RouteError("NotSupported", f"{self.name} cannot {mode}")
        if mode == "media":
            uri = str(options.get("uri") or "")
            if not uri:
                raise RouteError("InvalidArgs", "media casts need a uri")
            self.casts[cast.cast_id] = cast
            self._start_media(cast, options)
        elif mode in CORE_SOURCES:
            self.casts[cast.cast_id] = cast
            self._start_core(cast, options)
        else:
            raise RouteError("NotSupported", f"{self.name} cannot {mode}")
        return cast.cast_id

    # media: a backend session in this process
    def _start_media(self, cast: Cast, options: Dict[str, Any]) -> None:
        media = {"uri": str(options["uri"]), "autoplay": True}
        for key in ("mime-type", "title", "subtitle", "artwork-uri"):
            if options.get(key) or options.get(key.replace("-", "_")):
                media[key] = str(options.get(key) or options.get(key.replace("-", "_")))
        session = self.backend.connect(cast.endpoint_id, {"purpose": "media"})
        cast.session = session

        def observe(event: str, *args: Any) -> None:
            if event == "connected":
                self._changed(cast, "starting")
                try:
                    session.on_load_media(media)
                    self._changed(cast, "active")
                except Exception as e:  # noqa: BLE001
                    session.ended("backend-failed", str(e))
            elif event == "auth":
                prompt_id, kind = args[0], args[1]
                cast.prompt_id = prompt_id
                self._changed(cast, "needs-code", code_kind="pin" if kind != "password" else "password")
            elif event == "media-status" and cast.state == "active":
                self._changed(cast, "active", media_status=args[0])
            elif event == "ended":
                code, message = args
                self._changed(cast, "ended", reason=END_REASONS.get(code, "failed"), message=message)
        session.observer = observe

    # streaming: through the luma-cast core
    def _start_core(self, cast: Cast, options: Dict[str, Any]) -> None:
        # The core names endpoints by backend: ms-mice is an endpoint of the miracast backend.
        core = {"endpoint": GLib.Variant("s", f"{self.backend.name}/{cast.endpoint_id}"),
                "source": GLib.Variant("s", CORE_SOURCES[cast.mode]),
                "audio": GLib.Variant("s", "receiver" if options.get("audio", True) else "local")}
        if options.get("monitor"):
            core["connector"] = GLib.Variant("s", str(options["monitor"]))
        if cast.mode == "window" and options.get("window") is not None:
            core["window-ids"] = GLib.Variant("at", [int(options["window"])])
        if options.get("max_fps"):
            core["max-framerate"] = GLib.Variant("u", int(options["max_fps"]))

        def connected(conn, result) -> None:
            try:
                (path,) = conn.call_finish(result).unpack()
            except GLib.Error as e:
                self._changed(cast, "ended", reason="failed", message=e.message)
                return
            cast.core_path = path
            cast.subscription = conn.signal_subscribe(
                CAST_BUS_NAME, "org.freedesktop.DBus.Properties", "PropertiesChanged", path,
                CAST_SESSION_IFACE, Gio.DBusSignalFlags.NONE,
                lambda *a: self._core_properties(cast, a[5].unpack()[1]))
            conn.call(CAST_BUS_NAME, path, "org.freedesktop.DBus.Properties", "GetAll",
                      GLib.Variant("(s)", (CAST_SESSION_IFACE,)), GLib.VariantType("(a{sv})"),
                      Gio.DBusCallFlags.NONE, -1, None,
                      lambda c, r: self._core_properties(cast, c.call_finish(r).unpack()[0]))
        self.connection.call(CAST_BUS_NAME, CAST_PATH, CAST_IFACE, "Connect",
                             GLib.Variant("(sa{sv})", ("", core)), GLib.VariantType("(o)"),
                             Gio.DBusCallFlags.NONE, -1, None, connected)

    def _core_properties(self, cast: Cast, changed: Dict[str, Any]) -> None:
        state = changed.get("State")
        if state is None:
            return
        beam = CORE_STATES.get(state, "connecting")
        if beam == "ended":
            code = str(changed.get("ErrorCode", ""))
            self._changed(cast, "ended", reason=END_REASONS.get(code, "failed"),
                          message=str(changed.get("ErrorMessage", "")))
        elif beam == "needs-code":
            self._changed(cast, beam, code_kind="pin")
        elif beam != cast.state:
            self._changed(cast, beam)

    def _cast(self, cast_id: str) -> Cast:
        cast = self.casts.get(cast_id)
        if cast is None or cast.state == "ended":
            raise RouteError("NotFound", f"no cast {cast_id}")
        return cast

    def _core_call(self, cast: Cast, method: str, params: Optional[GLib.Variant]) -> None:
        if not cast.core_path:
            raise RouteError("NotReady", "the cast is still connecting")
        self.connection.call(CAST_BUS_NAME, cast.core_path, CAST_SESSION_IFACE, method, params, None,
                             Gio.DBusCallFlags.NONE, -1, None, None)

    def control(self, cast_id: str, action: str, arguments: Dict[str, Any]) -> None:
        cast = self._cast(cast_id)
        if action == "submit-code":
            code = str(arguments.get("code", ""))
            if cast.session is not None:
                cast.session.on_submit_auth(getattr(cast, "prompt_id", ""), {"code": code})
            else:
                self._core_call(cast, "SubmitCode", GLib.Variant("(s)", (code,)))
        elif action == "media" and cast.session is not None:
            args = {k: v for k, v in arguments.items() if k != "media_action"}
            cast.session.on_media_control(str(arguments.get("media_action", "")), args)
        elif action in ("pause", "resume") and cast.session is not None:
            cast.session.on_media_control("pause" if action == "pause" else "play", {})
            self._changed(cast, "paused" if action == "pause" else "active")
        else:
            raise RouteError("NotSupported", f"{action} is not supported on this cast")

    def stop(self, cast_id: str, reason: str) -> None:
        cast = self._cast(cast_id)
        if cast.session is not None:
            cast.session.on_stop()
        elif cast.core_path:
            self._core_call(cast, "Stop", None)
        else:
            self._changed(cast, "ended", reason=reason or "stopped")
