# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""SSDP discovery of UPnP/DLNA media renderers (UPnP Device Architecture 1.1, section 1).

Only discovery: M-SEARCH queries while a person has the menu open, and the
renderers' own NOTIFY announcements. Everything a renderer sends is untrusted.
"""

from __future__ import annotations

import logging
import re
import socket
import struct
from typing import Callable, Dict, Optional, Tuple

from gi.repository import GLib

log = logging.getLogger("luma-cast-dlna.ssdp")

GROUP = ("239.255.255.250", 1900)
RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
AVTRANSPORT = "urn:schemas-upnp-org:service:AVTransport:1"
SEARCH_TARGETS = (RENDERER, AVTRANSPORT)
USER_AGENT = "Linux UPnP/1.1 LumaCast/0.1"
MAX_DATAGRAM = 8192

AliveCallback = Callable[[str, str, int, str], None]
ByebyeCallback = Callable[[str], None]


def parse_message(data: bytes) -> Tuple[str, Dict[str, str]]:
    """Split an SSDP datagram into its start line and lower-cased headers."""
    text = data.decode("utf-8", "replace")
    lines = text.split("\r\n") if "\r\n" in text else text.split("\n")
    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return lines[0].strip(), headers


def max_age(headers: Dict[str, str]) -> int:
    match = re.search(r"max-age\s*=\s*(\d+)", headers.get("cache-control", ""), re.IGNORECASE)
    return min(int(match.group(1)), 86400) if match else 1800


def usn_uuid(usn: str) -> Optional[str]:
    """'uuid:abcd-…::urn:…' -> 'abcd-…' (lower case)."""
    match = re.match(r"\s*uuid:([0-9A-Za-z._\-]{1,100})", usn)
    return match.group(1).lower() if match else None


def matches_target(target: str) -> bool:
    """Any version of the renderer device or AVTransport service type."""
    target = target.strip()
    return any(target.startswith(t.rsplit(":", 1)[0] + ":") for t in SEARCH_TARGETS)


def search_message(target: str) -> bytes:
    return ("M-SEARCH * HTTP/1.1\r\n"
            f"HOST: {GROUP[0]}:{GROUP[1]}\r\n"
            "MAN: \"ssdp:discover\"\r\n"
            "MX: 2\r\n"
            f"ST: {target}\r\n"
            f"USER-AGENT: {USER_AGENT}\r\n\r\n").encode("ascii")


class Browser:
    """Finds renderers; calls on_alive(uuid, location, max_age, sender_ip) and on_byebye(uuid)."""

    def __init__(self, on_alive: AliveCallback, on_byebye: ByebyeCallback):
        self.on_alive = on_alive
        self.on_byebye = on_byebye
        self._search_sock: Optional[socket.socket] = None
        self._notify_sock: Optional[socket.socket] = None
        self._watches: list[int] = []
        self._repeat = 0

    @property
    def running(self) -> bool:
        return self._search_sock is not None

    def start(self, active: bool = True) -> None:
        if self._search_sock is None:
            self._open()
        if active:
            self.search()
            if self._repeat:
                GLib.source_remove(self._repeat)
            # UDP is lossy; a second query shortly after catches slow renderers.
            self._repeat = GLib.timeout_add(1500, self._search_again)

    def _search_again(self) -> bool:
        self._repeat = 0
        self.search()
        return False

    def _open(self) -> None:
        search = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        search.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        search.bind(("", 0))
        search.setblocking(False)
        self._search_sock = search
        self._watches.append(GLib.io_add_watch(search.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN,
                                               self._readable, search))
        try:
            notify = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            notify.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                notify.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            notify.bind(("", GROUP[1]))
            membership = struct.pack("4s4s", socket.inet_aton(GROUP[0]), socket.inet_aton("0.0.0.0"))
            notify.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
            notify.setblocking(False)
            self._notify_sock = notify
            self._watches.append(GLib.io_add_watch(notify.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN,
                                                   self._readable, notify))
        except OSError as error:
            # Another UPnP stack may own the port without SO_REUSEPORT; searching still works.
            log.info("not listening for SSDP announcements: %s", error)
        log.info("SSDP discovery started")

    def search(self) -> None:
        if self._search_sock is None:
            return
        for target in SEARCH_TARGETS:
            try:
                self._search_sock.sendto(search_message(target), GROUP)
            except OSError as error:
                log.info("SSDP search for %s failed: %s", target, error)

    def _readable(self, _fd, _condition, sock: socket.socket) -> bool:
        while True:
            try:
                data, address = sock.recvfrom(MAX_DATAGRAM)
            except (BlockingIOError, InterruptedError):
                break
            except OSError as error:
                log.warning("SSDP socket error: %s", error)
                break
            try:
                self.handle(data, address[0])
            except Exception:  # noqa: BLE001 - one bad datagram must not stop discovery
                log.exception("ignoring a malformed SSDP message from %s", address[0])
        return True

    def handle(self, data: bytes, sender: str) -> None:
        start, headers = parse_message(data)
        if start.upper().startswith("HTTP/1.1 200") or start.upper().startswith("HTTP/1.0 200"):
            target, kind = headers.get("st", ""), "alive"
        elif start.upper().startswith("NOTIFY"):
            target = headers.get("nt", "")
            nts = headers.get("nts", "").lower()
            kind = {"ssdp:alive": "alive", "ssdp:byebye": "byebye"}.get(nts)
        else:
            return
        if kind is None or not matches_target(target):
            return
        uuid = usn_uuid(headers.get("usn", ""))
        if not uuid:
            return
        if kind == "byebye":
            log.info("renderer %s said goodbye", uuid)
            self.on_byebye(uuid)
        elif headers.get("location"):
            self.on_alive(uuid, headers["location"], max_age(headers), sender)

    def stop(self) -> None:
        for watch in self._watches:
            GLib.source_remove(watch)
        self._watches = []
        if self._repeat:
            GLib.source_remove(self._repeat)
            self._repeat = 0
        for sock in (self._search_sock, self._notify_sock):
            if sock is not None:
                sock.close()
        self._search_sock = self._notify_sock = None
        log.info("SSDP discovery stopped")
