# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""mDNS discovery of AirPlay receivers via python-zeroconf.

Emits one :class:`Receiver` per ``_airplay._tcp`` service, with its decoded
:class:`~luma_cast_airplay.features.Capabilities`. The core service merges these
with Google Cast / Miracast entries for the same physical screen; this backend
only reports AirPlay-visible devices.

Discovery is passive: it listens, it never connects or pairs. The backend
process only opens a connection when the core asks it to cast.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from .features import Capabilities, capabilities_from_txt

_LOGGER = logging.getLogger("luma-cast-airplay")

AIRPLAY_SERVICE = "_airplay._tcp.local."


@dataclass
class Receiver:
    id: str  # stable id derived from pk/deviceid
    name: str
    host: str
    port: int
    model: str
    txt: Dict[str, str]
    caps: Capabilities

    @property
    def deviceid(self) -> str:
        return self.txt.get("deviceid", "")


def _decode_txt(raw: Dict[bytes, Optional[bytes]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, value in raw.items():
        k = key.decode("utf-8", "replace")
        out[k] = value.decode("utf-8", "replace") if value is not None else ""
    return out


def receiver_from_txt(name: str, host: str, port: int, txt: Dict[str, str]) -> Receiver:
    ident = txt.get("pk") or txt.get("deviceid") or name
    dev_id = ident.replace(":", "").lower()[:16].ljust(16, "0")
    return Receiver(
        id=dev_id,
        name=name,
        host=host,
        port=port,
        model=txt.get("model", ""),
        txt=txt,
        caps=capabilities_from_txt(txt),
    )


class AirPlayDiscovery:
    """Thin wrapper over zeroconf. Callbacks: on_add(Receiver), on_remove(id)."""

    def __init__(self, on_add: Callable[[Receiver], None],
                 on_remove: Callable[[str], None]) -> None:
        self._on_add = on_add
        self._on_remove = on_remove
        self._zc = None
        self._browser = None
        self._by_name: Dict[str, str] = {}

    def start(self) -> None:
        from zeroconf import ServiceBrowser, Zeroconf  # lazy import

        self._zc = Zeroconf()
        self._browser = ServiceBrowser(self._zc, AIRPLAY_SERVICE, handlers=[self._handler])

    def stop(self) -> None:
        if self._zc is not None:
            self._zc.close()

    def _handler(self, zeroconf, service_type, name, state_change) -> None:
        from zeroconf import ServiceStateChange

        if state_change is ServiceStateChange.Removed:
            dev_id = self._by_name.pop(name, None)
            if dev_id:
                self._on_remove(dev_id)
            return

        info = zeroconf.get_service_info(service_type, name, timeout=2000)
        if info is None:
            return
        addresses = info.parsed_addresses()
        if not addresses:
            return
        txt = _decode_txt(info.properties)
        friendly = name.split("._airplay._tcp")[0]
        receiver = receiver_from_txt(friendly, addresses[0], info.port, txt)
        self._by_name[name] = receiver.id
        self._on_add(receiver)


def parse_avahi_browse(lines: List[str]) -> List[Receiver]:
    """Parse ``avahi-browse -r -t -p _airplay._tcp`` output (for the probe/tests).

    Resolved lines look like ``=;iface;IPv4;name;_airplay._tcp;local;host;ip;port;"k=v" ...``.
    """
    receivers: List[Receiver] = []
    for line in lines:
        if not line.startswith("="):
            continue
        parts = line.rstrip("\n").split(";")
        if len(parts) < 10 or parts[2] != "IPv4":
            continue
        name = _unescape(parts[3])
        host, ip, port = parts[6], parts[7], int(parts[8])
        txt: Dict[str, str] = {}
        for token in _split_txt(";".join(parts[9:])):
            if "=" in token:
                key, _, value = token.partition("=")
                txt[key] = value
        receivers.append(receiver_from_txt(name, ip, port, txt))
    return receivers


def _unescape(text: str) -> str:
    import re

    return re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1))), text)


def _split_txt(blob: str) -> List[str]:
    import re

    return re.findall(r'"([^"]*)"', blob)
