# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""A Beam route over the luma-cast core, for backends only the core may call.

Some backends (luma-cast-miracast, in C) accept calls from the owner of
org.projectluma.Cast1 alone, so they cannot serve org.projectluma.Beam1.Route
themselves. CoreRoute stands in for such a backend under RouteAdapter: its
screens are the core's routes of one backend and protocol (GetDevices,
DevicesChanged, the route `endpoint` key), probes answer with the core's route
(discovery record plus the core's cached probe), discovery is the core's
StartDiscovery, and mirror, extend and window casts are core Connect calls with
the `endpoint` option, as for every other route. Media casts are not offered.

  python3 -m luma_cast_backend.coreroute --backend miracast --protocol ms-mice
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from typing import Any, Dict, Optional, Set

from gi.repository import Gio, GLib

from . import routecaps
from .route import CAST_BUS_NAME, CAST_IFACE, CAST_PATH, RouteAdapter

log = logging.getLogger("luma-cast-backend")

IDLE_EXIT_SECONDS = 60
# The core drops a discovery client after 180 s; ask again before that.
DISCOVERY_REFRESH_SECONDS = 150
# Route mode -> luma-cast endpoint source (routecaps.modes_for_sources reads them back)
MODE_SOURCES = {"mirror": "screen", "extend": "extend", "window": "app", "media": "media"}
# Protocols whose availability follows the core's Wi-Fi Direct device
WIFI_DIRECT = {"miracast"}
SCREEN_KEYS = ("name", "kind", "manufacturer", "model")


def endpoint_info(device: Dict[str, Any], route: Dict[str, Any]) -> Dict[str, Any]:
    """Endpoint info (routecaps.screen_entry input) for one core route of a device."""
    info = {k: device[k] for k in SCREEN_KEYS if device.get(k)}
    for key in ("manufacturer", "model"):
        if route.get(key):
            info[key] = route[key]
    info["identifiers"] = [str(i) for i in route.get("identifiers") or ()]
    info["sources"] = [MODE_SOURCES[m] for m in route.get("modes") or () if m in MODE_SOURCES]
    return info


def probe_answer(route: Dict[str, Any]) -> Dict[str, Any]:
    """The core's route as a probe answer (routes.md section 4 keys)."""
    return {k: v for k, v in route.items() if k in routecaps.TYPES}


class CoreRoute:
    """The backend side RouteAdapter drives, fed by the luma-cast core."""

    media = False  # RouteAdapter refuses media casts

    def __init__(self, loop: GLib.MainLoop, backend: str, protocol: str, *,
                 allow_any_caller: bool = False, idle_exit: bool = True):
        self.loop = loop
        self.name = backend          # core endpoint names are "<backend>/<endpoint id>"
        self.protocol = protocol
        self.allow_any_caller = allow_any_caller or bool(os.environ.get("LUMA_CAST_BACKEND_ALLOW_ANY_CALLER"))
        self.idle_exit = idle_exit
        self.connection: Optional[Gio.DBusConnection] = None
        self.available = True
        self.unavailable_reason = ""
        self.endpoints: Dict[str, Dict[str, Any]] = {}
        self.routes: Dict[str, Dict[str, Any]] = {}
        self.by_device: Dict[str, Set[str]] = {}
        self.discovering = False
        self._clients: Set[str] = set()
        self._core_starts = 0
        self._refresh = 0
        self._idle_source = 0
        self._watch = 0
        self.route = RouteAdapter(self, route_name=protocol)

    # -- core ------------------------------------------------------------------------------
    def attach(self, connection: Gio.DBusConnection) -> None:
        self.connection = connection
        connection.signal_subscribe(CAST_BUS_NAME, CAST_IFACE, "DevicesChanged", CAST_PATH, None,
                                    Gio.DBusSignalFlags.NONE, self._on_devices_changed)
        connection.signal_subscribe(CAST_BUS_NAME, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                    CAST_PATH, CAST_IFACE, Gio.DBusSignalFlags.NONE, self._on_core_properties)
        self._watch = Gio.bus_watch_name_on_connection(connection, CAST_BUS_NAME, Gio.BusNameWatcherFlags.NONE,
                                                       None, self._on_core_vanished)
        self.route.export(connection)
        self.refresh()
        self._arm_idle_exit()

    def _call(self, method: str, params: Optional[GLib.Variant], reply_type: Optional[str], done=None,
              path: str = CAST_PATH, iface: str = CAST_IFACE) -> None:
        def finished(conn, result):
            try:
                value = conn.call_finish(result)
            except GLib.Error as e:
                log.info("luma-cast %s: %s", method, e.message)
                if done:
                    done(None, e)
                return
            if done:
                done(value.unpack() if value is not None else None, None)
        self.connection.call(CAST_BUS_NAME, path, iface, method, params,
                             GLib.VariantType(reply_type) if reply_type else None,
                             Gio.DBusCallFlags.NONE, -1, None, finished)

    def refresh(self) -> None:
        """Read the core's devices (and, for Wi-Fi Direct, whether it can be used)."""
        def devices(value, error):
            if error is not None:
                self._set_available(False, "luma-cast is not available")
                return
            self._replace_all(value[0])
            if self.protocol not in WIFI_DIRECT:
                self._set_available(True)
        self._call("GetDevices", None, "(aa{sv})", devices)
        if self.protocol in WIFI_DIRECT:
            self._call("Get", GLib.Variant("(ss)", (CAST_IFACE, "WifiDirectAvailable")), "(v)",
                       lambda value, error: error is None and self._wifi_direct(bool(value[0])),
                       iface="org.freedesktop.DBus.Properties")

    def _wifi_direct(self, usable: bool) -> None:
        self._set_available(usable, "" if usable else "no Wi-Fi Direct device")

    def _set_available(self, available: bool, reason: str = "") -> None:
        if (available, reason) == (self.available, self.unavailable_reason):
            return
        self.available, self.unavailable_reason = available, reason
        self.route.availability_changed()

    def _on_core_properties(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        _iface_name, changed, _invalid = params.unpack()
        if "WifiDirectAvailable" in changed and self.protocol in WIFI_DIRECT:
            self._wifi_direct(bool(changed["WifiDirectAvailable"]))

    def _on_core_vanished(self, _conn, _name) -> None:
        # The core exits when idle; its devices are gone with it until discovery starts it again.
        for device_id in list(self.by_device):
            self._drop_device(device_id)
        self._core_starts = 0
        if self.discovering:
            self._start_core_discovery()

    def _on_devices_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        changed, removed = params.unpack()
        for device in changed:
            self._set_device(device)
        for device_id in removed:
            self._drop_device(device_id)

    def _replace_all(self, devices) -> None:
        seen = set()
        for device in devices:
            seen.add(str(device.get("id", "")))
            self._set_device(device)
        for device_id in set(self.by_device) - seen:
            self._drop_device(device_id)

    def _set_device(self, device: Dict[str, Any]) -> None:
        device_id = str(device.get("id", ""))
        present = set()
        for route in device.get("routes") or ():
            eid = str(route.get("endpoint") or "")
            if not eid or route.get("backend") != self.name or route.get("protocol") != self.protocol:
                continue
            present.add(eid)
            self.routes[eid] = dict(route)
            info = endpoint_info(device, route)
            if self.endpoints.get(eid) != info:
                self.endpoints[eid] = info
                self.route.endpoint_changed(eid)
        for eid in self.by_device.get(device_id, set()) - present:
            self._drop_endpoint(eid)
        if present:
            self.by_device[device_id] = present
        else:
            self.by_device.pop(device_id, None)

    def _drop_device(self, device_id: str) -> None:
        for eid in self.by_device.pop(device_id, set()):
            self._drop_endpoint(eid)

    def _drop_endpoint(self, eid: str) -> None:
        self.routes.pop(eid, None)
        if self.endpoints.pop(eid, None) is not None:
            self.route.endpoint_removed(eid)

    # -- discovery -------------------------------------------------------------------------
    def discovery_client(self, client: str, active: bool, options: Optional[Dict[str, Any]] = None) -> None:
        if active:
            self._clients.add(client)
        else:
            self._clients.discard(client)
        was, self.discovering = self.discovering, bool(self._clients)
        if self.discovering and not was:
            self._start_core_discovery()
            self._refresh = GLib.timeout_add_seconds(DISCOVERY_REFRESH_SECONDS, self._refresh_discovery)
        elif was and not self.discovering:
            if self._refresh:
                GLib.source_remove(self._refresh)
                self._refresh = 0
            for _ in range(self._core_starts):  # the core counts each StartDiscovery of a sender
                self._call("StopDiscovery", None, None)
            self._core_starts = 0

    def _start_core_discovery(self) -> None:
        self._core_starts += 1
        self._call("StartDiscovery", None, None, lambda value, error: error is None and self.refresh())

    def _refresh_discovery(self) -> bool:
        if not self.discovering:
            self._refresh = 0
            return False
        self._start_core_discovery()
        return True

    # -- the rest of the backend side RouteAdapter uses ------------------------------------
    def probe(self, endpoint_id: str, options: Dict[str, Any], deliver) -> None:
        route = self.routes.get(endpoint_id)
        deliver(probe_answer(route) if route else {"ready": False, "reason": "unreachable"})

    def connect(self, endpoint_id: str, options: Dict[str, Any]):
        raise RuntimeError(f"{self.protocol} has no media casts")

    def on_forget_endpoint(self, endpoint_id: str) -> None:
        pass  # forgetting a remembered screen is the core's (Settings') call

    def _arm_idle_exit(self) -> None:
        if not self.idle_exit:
            return
        if self._idle_source:
            GLib.source_remove(self._idle_source)
            self._idle_source = 0

        def busy() -> bool:
            return self.discovering or any(c.state != "ended" for c in self.route.casts.values())
        if busy():
            return

        def fire() -> bool:
            self._idle_source = 0
            if not busy():
                log.info("idle for %d s, exiting", IDLE_EXIT_SECONDS)
                self.loop.quit()
            return False
        self._idle_source = GLib.timeout_add_seconds(IDLE_EXIT_SECONDS, fire)


def main(argv=None, *, backend: Optional[str] = None, protocol: Optional[str] = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-cast-route", description=__doc__.split("\n\n")[0])
    parser.add_argument("--backend", default=backend, required=backend is None)
    parser.add_argument("--protocol", default=protocol, required=protocol is None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if os.environ.get("LUMA_CAST_DEBUG") == "1" else logging.INFO,
                        stream=sys.stderr, format="%(name)s: %(levelname)s: %(message)s")
    loop = GLib.MainLoop()
    route = CoreRoute(loop, args.backend, args.protocol,
                      idle_exit=os.environ.get("LUMA_CAST_ROUTE_NO_IDLE_EXIT") != "1")
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (loop.quit(), False)[1])
    route.attach(Gio.bus_get_sync(Gio.BusType.SESSION, None))
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
