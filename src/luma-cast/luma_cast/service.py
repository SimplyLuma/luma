# SPDX-License-Identifier: MPL-2.0
"""luma-cast: the org.projectluma.Cast1 session service (ADR-034)."""
from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import time

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from . import encoders, guard, probe
from .backends import BackendManager
from .dbus import CastError, ExportedObject, caller_is_sandboxed, load_node_info
from .devices import Registry
from .session import Session
from .state import DeviceStore

BUS_NAME = "org.projectluma.Cast1"
PATH = "/org/projectluma/Cast1"
IFACE = "org.projectluma.Cast1"
SCHEMA = "org.projectluma.cast"
IDLE_EXIT_SECONDS = 60
DISCOVERY_MAX_SECONDS = 180

SOURCES = ("screen", "extend", "display", "app")
DEVICE_TYPES = {
    "id": "s", "name": "s", "kind": "s", "recent": "b", "last-used": "x", "direct": "b", "higher-delay": "b", "latency-class": "s",
    "capabilities": "as", "native-width": "i", "native-height": "i", "last-choices": "a{sv}", "pinned": "b",
    "rank": "u", "busy": "b", "casting": "b", "may-ask-for-code": "b", "manufacturer": "s", "model": "s",
    "protocols": "as", "present": "b", "routes": "aa{sv}", "modes": "as",
}
ROUTE_TYPES = probe.route_variant_types()
CHOICE_TYPES = {"source": "s", "optimize": "s", "audio": "s", "app-id": "s", "connector": "s"}


def device_variant(device: dict) -> dict:
    result = {}
    for key, value in device.items():
        signature = DEVICE_TYPES.get(key)
        if signature is None:
            continue
        if signature == "a{sv}":
            value = {k: GLib.Variant(CHOICE_TYPES[k], str(v)) for k, v in value.items() if k in CHOICE_TYPES}
        elif signature == "aa{sv}":
            value = [route_variant(route) for route in value]
        elif signature == "u":
            value = max(0, int(value))
        elif signature in ("i", "x"):
            value = int(value)
        result[key] = GLib.Variant(signature, value)
    return result


def route_variant(route: dict) -> dict:
    result = {}
    for key, value in route.items():
        signature = ROUTE_TYPES.get(key)
        if signature == "as":
            value = [str(v) for v in value]
        elif signature == "u":
            value = max(0, int(value))
        elif signature == "d":
            value = float(value)
        elif signature == "b":
            value = bool(value)
        elif signature == "s":
            value = str(value)
        else:
            continue
        result[key] = GLib.Variant(signature, value)
    return result


class Service:
    def __init__(self, connection: Gio.DBusConnection, loop: GLib.MainLoop, idle_exit: bool = True) -> None:
        self.connection = connection
        self.loop = loop
        self.idle_exit = idle_exit
        self.node_info = load_node_info("org.projectluma.Cast1.xml")
        self.store = DeviceStore()
        self.registry = Registry(self.store.load())
        self.settings = self._settings()
        self.sessions: dict[int, Session] = {}
        self.session: Session | None = None
        self.next_session = 1
        self.discovery_clients: dict[str, int] = {}
        self._discovery_watches: dict[str, int] = {}
        self._discovery_timeouts: dict[str, int] = {}
        self._devices_dirty = 0
        self._idle_timer = 0
        self._sandbox_cache: dict[str, bool] = {}
        self.probes = probe.ProbeCache.default()
        self._probing: set[tuple[str, str]] = set()
        self._probes_dirty = 0
        self.registry.route_provider = self._routes
        self.backends = BackendManager(
            connection, on_endpoint_added=self._on_endpoint_added, on_endpoint_removed=self._on_endpoint_removed,
            on_backend_lost=self._on_backend_lost, on_backends_changed=self._on_backends_changed)
        self.exported = ExportedObject(
            connection, PATH, self.node_info, [IFACE],
            {"StartDiscovery": self._start_discovery, "StopDiscovery": self._stop_discovery,
             "GetDevices": self._get_devices, "Connect": self._connect, "ForgetDevice": self._forget,
             "SetPinned": self._set_pinned, "GetRememberedDevices": self._get_remembered,
             "CastMedia": self._cast_media},
            self._get_property)
        self._watch_lock()
        self._schedule_idle_exit()

    # -- helpers ----------------------------------------------------------------------------------

    def _settings(self):
        source = Gio.SettingsSchemaSource.get_default()
        if source is not None and source.lookup(SCHEMA, True) is not None:
            return Gio.Settings.new(SCHEMA)
        return None

    def settings_bool(self, key: str, default: bool) -> bool:
        return self.settings.get_boolean(key) if self.settings else default

    def settings_uint(self, key: str, default: int) -> int:
        return self.settings.get_uint(key) if self.settings else default

    def settings_string(self, key: str, default: str) -> str:
        return self.settings.get_string(key) if self.settings else default

    def audio_offset_ms(self, _device_id: str) -> int:
        return 0

    def sender_name(self) -> str:
        try:
            reply = Gio.bus_get_sync(Gio.BusType.SYSTEM, None).call_sync(
                "org.freedesktop.hostname1", "/org/freedesktop/hostname1", "org.freedesktop.DBus.Properties",
                "Get", GLib.Variant("(ss)", ("org.freedesktop.hostname1", "PrettyHostname")),
                GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 1000, None)
            pretty = reply.unpack()[0]
            if pretty:
                return pretty
        except GLib.Error:
            pass
        return socket.gethostname().split(".")[0]

    def is_sandboxed(self, sender: str) -> bool:
        if sender not in self._sandbox_cache:
            self._sandbox_cache[sender] = caller_is_sandboxed(self.connection, sender)
        return self._sandbox_cache[sender]

    def save_state(self) -> None:
        try:
            self.store.save(self.registry.remembered)
        except OSError as error:
            print(f"luma-cast: could not save devices: {error}", file=sys.stderr)

    def _get_property(self, _interface, name):
        V = GLib.Variant
        if name == "Discovering":
            return V("b", bool(self.discovery_clients))
        if name == "Session":
            return V("o", self.session.path if self.session and self.session.state != "ended" else "/")
        if name == "WifiDirectAvailable":
            return V("b", self.wifi_direct_available())
        if name == "Version":
            return V("u", 1)
        if name == "Capabilities":
            return V("as", self.capabilities())
        return None

    def wifi_direct_available(self) -> bool:
        if not self.settings_bool("allow-wifi-direct", True):
            return False
        # A running Miracast backend reports whether the Wi-Fi Direct device is usable
        # (wifi-direct-available); before it has started, assume the hardware can.
        return any("miracast" in b.descriptor.protocols and b.state != "missing" and
                   bool(b.capabilities.get("wifi-direct-available", b.capabilities.get("available", True)))
                   for b in self.backends.backends.values())

    def _on_backends_changed(self) -> None:
        exported = getattr(self, "exported", None)
        if exported is None:
            return
        value = self.wifi_direct_available()
        if value != getattr(self, "_last_wifi_direct_available", None):
            self._last_wifi_direct_available = value
            exported.properties_changed(IFACE, ["WifiDirectAvailable"])

    def capabilities(self) -> list[str]:
        caps = ["screen", "extend", "app"]
        try:
            from .displays import DisplayConfig
            state = DisplayConfig(self.connection).state()
            if len([m for m in state.monitors.values() if not m.virtual]) > 1:
                caps.append("display")
        except Exception:
            pass
        caps += ["audio", "media"]
        if encoders.hardware_available():
            caps.append("hardware-encoding")
        return caps

    # -- discovery -------------------------------------------------------------------------------------

    def _start_discovery(self, invocation):
        sender = invocation.get_sender()
        first = not self.discovery_clients
        self.discovery_clients[sender] = self.discovery_clients.get(sender, 0) + 1
        if sender not in self._discovery_watches:
            self._discovery_watches[sender] = Gio.bus_watch_name_on_connection(
                self.connection, sender, Gio.BusNameWatcherFlags.NONE, None,
                lambda *a, s=sender: self._drop_discovery_client(s))
        old = self._discovery_timeouts.pop(sender, 0)
        if old:
            GLib.source_remove(old)
        self._discovery_timeouts[sender] = GLib.timeout_add_seconds(
            DISCOVERY_MAX_SECONDS, lambda s=sender: (self._drop_discovery_client(s), False)[1])
        if first:
            self.backends.start_discovery({"active": True, "wifi-direct": self.settings_bool("allow-wifi-direct", True)})
            self.exported.properties_changed(IFACE, ["Discovering"])
        self._schedule_idle_exit()

    def _stop_discovery(self, invocation):
        sender = invocation.get_sender()
        count = self.discovery_clients.get(sender, 0) - 1
        if count > 0:
            self.discovery_clients[sender] = count
        else:
            self._drop_discovery_client(sender)

    def _drop_discovery_client(self, sender: str) -> None:
        self.discovery_clients.pop(sender, None)
        watch = self._discovery_watches.pop(sender, 0)
        if watch:
            Gio.bus_unwatch_name(watch)
        timeout = self._discovery_timeouts.pop(sender, 0)
        if timeout:
            GLib.source_remove(timeout)
        if not self.discovery_clients:
            if self.session is None or self.session.state == "ended":
                self.backends.stop_discovery()
            self.exported.properties_changed(IFACE, ["Discovering"])
            self._schedule_idle_exit()

    def _on_endpoint_added(self, backend: str, endpoint_id: str, info: dict) -> None:
        self.registry.add_endpoint(backend, endpoint_id, info)
        self._probe(backend, endpoint_id, info)
        self._devices_changed()

    # -- capability probes (ADR-060 section 2) ---------------------------------------------

    def _routes(self, endpoints) -> list[dict]:
        capabilities = {name: b.capabilities for name, b in self.backends.backends.items()}
        return probe.routes_for(endpoints, self.probes, capabilities)

    def _probe(self, backend: str, endpoint_id: str, info: dict) -> None:
        mark = probe.fingerprint(info)
        key = (backend, endpoint_id)
        if key in self._probing or self.probes.fresh(backend, endpoint_id, mark) is not None:
            return
        self._probing.add(key)
        started = time.monotonic()

        def done(result, error):
            self._probing.discard(key)
            elapsed = int((time.monotonic() - started) * 1000)
            if result is None:
                # A backend without Probe (version 1 before probes) is described by its
                # discovery record alone; that is an answer, not a failure.
                result = {"probed": "advertised"} if error in ("UnknownMethod", "NotSupported") \
                    else {"ready": False, "reason": "unreachable", "message": error or "Failed"}
            result.setdefault("probe_ms", elapsed)
            self.probes.put(backend, endpoint_id, mark, result)
            self._save_probes()
            self._devices_changed()
        self.backends.probe(backend, endpoint_id, {"timeout_ms": probe.PROBE_TIMEOUT_MS}, done)

    def _save_probes(self) -> None:
        if not self._probes_dirty:
            self._probes_dirty = GLib.timeout_add_seconds(2, self._write_probes)

    def _write_probes(self) -> bool:
        self._probes_dirty = 0
        try:
            self.probes.save()
        except OSError:
            pass
        return False

    def _on_endpoint_removed(self, backend: str, endpoint_id: str | None) -> None:
        if endpoint_id is None:
            self.registry.remove_backend(backend)
        else:
            self.registry.remove_endpoint(backend, endpoint_id)
        self._devices_changed()

    def _devices_changed(self) -> None:
        if not self._devices_dirty:
            self._devices_dirty = GLib.timeout_add(60, self._emit_devices_changed)

    def _emit_devices_changed(self) -> bool:
        self._devices_dirty = 0
        changed, removed = self.registry.rebuild()
        if changed or removed:
            self.exported.emit(IFACE, "DevicesChanged", "(aa{sv}as)",
                               ([device_variant(d) for d in changed.values()], removed))
        return False

    def _get_devices(self, invocation):
        if self._devices_dirty:
            GLib.source_remove(self._devices_dirty)
            self._emit_devices_changed()
        now = time.time()
        return ([device_variant(d.to_dict(now)) for d in self.registry.devices.values()],)

    def _get_remembered(self, invocation):
        if self.is_sandboxed(invocation.get_sender()):
            raise CastError("PermissionDenied", "Remembered devices are for Settings.")
        return ([device_variant(d) for d in self.registry.remembered_list()],)

    def _forget(self, invocation, device_id):
        if self.is_sandboxed(invocation.get_sender()):
            raise CastError("PermissionDenied", "Only Settings can forget devices.")
        memory = self.registry.forget(device_id)
        device = self.registry.devices.get(device_id)
        if memory is None and device is None:
            raise CastError("NotFound", f"No device {device_id}.")
        for endpoint in (device.endpoints if device else []):
            self.backends.forget(endpoint.backend, endpoint.endpoint_id)
            self.probes.forget(endpoint.backend, endpoint.endpoint_id)
        self.save_state()
        self._devices_changed()

    def _set_pinned(self, invocation, device_id, pinned):
        if self.is_sandboxed(invocation.get_sender()):
            raise CastError("PermissionDenied", "Only Settings can pin devices.")
        if not self.registry.set_pinned(device_id, bool(pinned)):
            raise CastError("NotFound", f"No device {device_id}.")
        self.save_state()
        self._devices_changed()

    # -- sessions ----------------------------------------------------------------------------------

    def parse_options(self, options: dict, partial: bool = False) -> dict:
        parsed = {}
        for key, value in options.items():
            if key in ("source", "connector", "app-id", "optimize", "audio", "endpoint"):
                parsed[key] = str(value)
            elif key == "window-ids":
                parsed[key] = [int(v) for v in value]
            elif key == "cursor":
                parsed[key] = bool(value)
            elif key == "max-framerate":
                parsed[key] = int(value)
            elif key == "resolution":
                parsed[key] = (int(value[0]), int(value[1]))
        if "source" in parsed and parsed["source"] not in SOURCES:
            raise CastError("InvalidArgument", f"Unknown source {parsed['source']!r}.")
        for key in ("optimize", "audio"):
            if key in parsed and parsed[key] not in ("receiver", "local"):
                raise CastError("InvalidArgument", f"{key} must be 'receiver' or 'local'.")
        return parsed

    def _connect(self, invocation, device_id, options):
        sender = invocation.get_sender()
        if self.is_sandboxed(sender):
            raise CastError("PermissionDenied", "Sandboxed apps share the screen through the ScreenCast portal.")
        if self._devices_dirty:
            GLib.source_remove(self._devices_dirty)
            self._emit_devices_changed()
        parsed = self.parse_options(options)
        device = self.registry.devices.get(device_id)
        if device is None and parsed.get("endpoint"):
            # A Beam route (luma-nearbyd picked it) names its own endpoint: "<backend>/<endpoint id>".
            device = self.device_for_endpoint(parsed["endpoint"])
        if device is None:
            raise CastError("NotFound", f"No screen with id {device_id} is available.")
        merged = {"source": "screen", "optimize": "local",
                  "audio": self.settings_string("default-audio", "receiver"), "cursor": True}
        remembered = {k: v for k, v in device.memory.last_choices.items() if k in CHOICE_TYPES}
        if "source" in parsed and parsed["source"] != remembered.get("source"):
            # A different kind of share: the remembered monitor or app belongs to the old one.
            remembered.pop("connector", None)
            remembered.pop("app-id", None)
        merged.update(remembered)
        if "window-ids" in parsed or "app-id" in parsed:
            merged.pop("app-id", None)
        merged.update(parsed)
        if "connector" not in parsed and merged.get("connector") and not self._connector_present(merged["connector"]):
            merged.pop("connector")
        if merged["source"] == "app" and not (merged.get("app-id") or merged.get("window-ids")):
            raise CastError("InvalidArgument", "Sharing an app needs app-id or window-ids.")
        if merged["source"] not in device.capabilities:
            raise CastError("NotSupported", f"{device.name} can't show {merged['source']}.")
        if self.session is not None and self.session.state != "ended":
            self.session.end("")
        session = Session(self, self.next_session, device, merged, sender)
        self.next_session += 1
        self.sessions[session.number] = session
        self.session = session
        self.registry.casting_device = device.id
        self._devices_changed()
        self.exported.properties_changed(IFACE, ["Session"])
        GLib.idle_add(lambda: (session.begin(), False)[1])
        self._schedule_idle_exit()
        return (session.path,)

    def device_for_endpoint(self, endpoint: str):
        backend, _, endpoint_id = endpoint.partition("/")
        for device in self.registry.devices.values():
            if any(e.backend == backend and e.endpoint_id == endpoint_id for e in device.endpoints):
                return device
        return None

    def _connector_present(self, connector: str) -> bool:
        try:
            from .displays import DisplayConfig
            return connector in DisplayConfig(self.connection).state().monitors
        except Exception:
            return True

    def _cast_media(self, invocation, device_id, media):
        raise CastError("NotSupported", "Media casting arrives with the first media-capable backend.")

    def session_state_changed(self, session: Session) -> None:
        if session.state == "ended" and session is self.session:
            self.registry.casting_device = None
            self._devices_changed()
            self.exported.properties_changed(IFACE, ["Session"])
            if not self.discovery_clients:
                self.backends.stop_discovery()
            self._schedule_idle_exit()

    def session_removed(self, session: Session) -> None:
        self.sessions.pop(session.number, None)
        if self.session is session:
            self.session = None
        self._schedule_idle_exit()

    def _on_backend_lost(self, backend_name: str) -> bool:
        lost = False
        for session in list(self.sessions.values()):
            if session.endpoint and session.endpoint.backend == backend_name and session.state != "ended":
                lost = True
                session.backend_lost()
        return lost

    def end_all(self, code: str) -> None:
        for session in list(self.sessions.values()):
            session.end(code)

    # -- lock and lifetime -------------------------------------------------------------------------------

    def _watch_lock(self) -> None:
        self.connection.signal_subscribe(
            None, "org.gnome.ScreenSaver", "ActiveChanged", "/org/gnome/ScreenSaver", None,
            Gio.DBusSignalFlags.NONE, lambda c, s, p, i, n, params: params.unpack()[0] and self._locked("screensaver"))
        try:
            system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            session_id = os.environ.get("XDG_SESSION_ID")
            path = f"/org/freedesktop/login1/session/{session_id}" if session_id else None
            system.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Session", "Lock", path, None,
                                    Gio.DBusSignalFlags.NONE, lambda *a: self._locked("logind"))
            self._system = system
        except GLib.Error:
            self._system = None

    def _locked(self, source: str) -> None:
        if any(s.state != "ended" for s in self.sessions.values()):
            print(f"luma-cast: screen locked ({source}); ending casts", flush=True)
            self.end_all("locked")

    def _schedule_idle_exit(self) -> None:
        if not self.idle_exit:
            return
        if self._idle_timer:
            GLib.source_remove(self._idle_timer)
            self._idle_timer = 0
        busy = self.discovery_clients or any(s.state != "ended" for s in self.sessions.values())
        if not busy:
            self._idle_timer = GLib.timeout_add_seconds(IDLE_EXIT_SECONDS, self._idle_quit)

    def _idle_quit(self) -> bool:
        self._idle_timer = 0
        if not self.discovery_clients and not any(s.state != "ended" for s in self.sessions.values()):
            print("luma-cast: idle; exiting", flush=True)
            self.loop.quit()
        return False

    def shutdown(self) -> None:
        self.end_all("")
        self.save_state()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-cast-service")
    parser.add_argument("--restore-displays", action="store_true",
                        help="restore a display configuration left by a crashed service, then exit")
    parser.add_argument("--no-idle-exit", action="store_true")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args(argv)
    if args.restore_displays:
        guard.restore_now("unit stopped")
        return 0
    guard.restore_now("service started")
    loop = GLib.MainLoop()
    holder = {}

    def acquired(connection, _name):
        print("luma-cast: ready on org.projectluma.Cast1", flush=True)

    def bus_acquired(connection, _name):
        holder["service"] = Service(connection, loop, idle_exit=not args.no_idle_exit
                                    and not os.environ.get("LUMA_CAST_NO_IDLE_EXIT"))

    def lost(_connection, _name):
        print("luma-cast: could not own org.projectluma.Cast1 (another instance runs)", file=sys.stderr, flush=True)
        loop.quit()

    flags = Gio.BusNameOwnerFlags.DO_NOT_QUEUE
    if args.replace:
        flags |= Gio.BusNameOwnerFlags.REPLACE | Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT
    owner = Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, flags, bus_acquired, acquired, lost)

    def on_signal():
        loop.quit()
        return False
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGTERM, on_signal)
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, signal.SIGINT, on_signal)
    loop.run()
    service = holder.get("service")
    if service is not None:
        service.shutdown()
    Gio.bus_unown_name(owner)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
