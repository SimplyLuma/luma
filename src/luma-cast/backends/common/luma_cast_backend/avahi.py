# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""DNS-SD browsing through the system Avahi daemon's D-Bus API.

Backends never open their own mDNS sockets: Avahi already owns port 5353 on
Luma, caches records and knows the interfaces.
"""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass, field
from typing import Callable, Dict, Optional, Tuple

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

log = logging.getLogger("luma-cast-backend.avahi")

AVAHI = "org.freedesktop.Avahi"
SERVER_IFACE = "org.freedesktop.Avahi.Server"
BROWSER_IFACE = "org.freedesktop.Avahi.ServiceBrowser"
PROTO_UNSPEC = -1
IF_UNSPEC = -1

Key = Tuple[int, int, str]  # interface index, protocol, instance name


@dataclass
class Service:
    interface: int
    protocol: int
    name: str
    type: str
    domain: str
    host: str
    address: str
    port: int
    txt: Dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> Key:
        return (self.interface, self.protocol, self.name)

    @property
    def interface_name(self) -> str:
        try:
            return socket.if_indextoname(self.interface)
        except OSError:
            return ""


def parse_txt(records) -> Dict[str, str]:
    txt: Dict[str, str] = {}
    for raw in records:
        item = bytes(raw).decode("utf-8", errors="replace")
        key, sep, value = item.partition("=")
        if key and key.lower() not in txt:
            txt[key.lower()] = value if sep else ""
    return txt


class Browser:
    """Browse one service type; resolve every instance on every interface."""

    def __init__(self, service_type: str, *,
                 on_resolved: Callable[[Service], None],
                 on_removed: Callable[[Key], None],
                 on_availability: Callable[[bool], None] = lambda _a: None):
        self.service_type = service_type
        self.on_resolved = on_resolved
        self.on_removed = on_removed
        self.on_availability = on_availability
        self.bus: Optional[Gio.DBusConnection] = None
        self.browser_path: Optional[str] = None
        self._subs = []
        self._watch = 0
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._watch = Gio.bus_watch_name(Gio.BusType.SYSTEM, AVAHI, Gio.BusNameWatcherFlags.NONE,
                                         self._appeared, self._vanished)

    def stop(self) -> None:
        self._running = False
        if self._watch:
            Gio.bus_unwatch_name(self._watch)
            self._watch = 0
        self._free_browser()

    def _free_browser(self) -> None:
        if self.bus:
            for sub in self._subs:
                self.bus.signal_unsubscribe(sub)
            self._subs = []
            if self.browser_path:
                self.bus.call(AVAHI, self.browser_path, BROWSER_IFACE, "Free", None, None,
                              Gio.DBusCallFlags.NONE, -1, None, None, None)
        self.browser_path = None

    def _appeared(self, connection, _name, _owner):
        self.bus = connection
        self.on_availability(True)

        def prepared(conn, result, _data):
            try:
                path = conn.call_finish(result).unpack()[0]
            except GLib.Error as e:
                log.warning("Avahi ServiceBrowserPrepare failed: %s", e.message)
                self.on_availability(False)
                return
            self.browser_path = path
            for sig in ("ItemNew", "ItemRemove", "Failure"):
                self._subs.append(conn.signal_subscribe(
                    AVAHI, BROWSER_IFACE, sig, path, None, Gio.DBusSignalFlags.NONE,
                    self._signal, None))
            conn.call(AVAHI, path, BROWSER_IFACE, "Start", None, None,
                      Gio.DBusCallFlags.NONE, -1, None, None, None)

        connection.call(AVAHI, "/", SERVER_IFACE, "ServiceBrowserPrepare",
                        GLib.Variant("(iissu)", (IF_UNSPEC, PROTO_UNSPEC, self.service_type,
                                                 "", 0)),
                        GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, -1, None,
                        prepared, None)

    def _vanished(self, _connection, _name):
        self._free_browser()
        self.bus = None
        self.on_availability(False)

    def _signal(self, conn, _sender, _path, _iface, signal, params, _data):
        if signal == "Failure":
            log.warning("Avahi browser failure: %s", params.unpack()[0])
            return
        interface, protocol, name, stype, domain, _flags = params.unpack()
        if signal == "ItemRemove":
            self.on_removed((interface, protocol, name))
            return

        def resolved(c, result, _d):
            try:
                (iface, proto, rname, rtype, rdomain, host, _aproto, address, port, txt,
                 _flags) = c.call_finish(result).unpack()
            except GLib.Error as e:
                log.info("could not resolve %s: %s", name, e.message)
                return
            self.on_resolved(Service(iface, proto, rname, rtype, rdomain, host, address, port,
                                     parse_txt(txt)))

        conn.call(AVAHI, "/", SERVER_IFACE, "ResolveService",
                  GLib.Variant("(iisssiu)", (interface, protocol, name, stype, domain,
                                             PROTO_UNSPEC, 0)),
                  GLib.VariantType("(iissssisqaayu)"), Gio.DBusCallFlags.NONE, 10000, None,
                  resolved, None)
