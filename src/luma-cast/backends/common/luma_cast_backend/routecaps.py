# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Beam route vocabulary shared by every luma-cast backend (docs/beam/routes.md).

Probe answers use the route capability keys (section 4); screen entries for
org.projectluma.Beam1.Route come from luma-cast endpoint info (section 2);
identifiers are lower-case `type:value` strings (section 3). Pure Python.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

MODES = ("mirror", "extend", "window", "stage", "media")
PAIRING = ("none", "pin", "code", "room-code", "homekit", "confirm", "password")
LATENCY = ("low", "normal", "high")
REASONS = ("unreachable", "refused", "unsupported", "timeout")
STRONG = ("mac", "p2p-mac", "uuid", "airplay-id", "serial", "nearby")

# Probe keys and their D-Bus types; keys outside routes.md section 4 are extensions
# the core reads (apps, luma_receiver, media_types, identifiers, probed, probe_ms).
TYPES = {
    "modes": "as", "video_codecs": "as", "max_width": "u", "max_height": "u", "max_fps": "u",
    "audio": "b", "audio_codecs": "as", "input": "as", "pairing": "s", "latency": "s", "hdr": "b",
    "ready": "b", "reason": "s", "message": "s",
    "apps": "as", "luma_receiver": "b", "media_types": "as", "identifiers": "as",
    "manufacturer": "s", "model": "s", "probed": "s", "probe_ms": "u",
}

# luma-cast endpoint `latency-class` -> route `latency`
_LATENCY_CLASS = {"realtime": "low", "buffered": "normal", "high": "high"}
_MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")


def mac(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower().replace("-", ":")
    if re.fullmatch(r"[0-9a-f]{12}", text):
        text = ":".join(text[i:i + 2] for i in range(0, 12, 2))
    return text if _MAC.match(text) and text != "00:00:00:00:00:00" else None


def identifiers(*, uuid: Any = None, macs: Iterable[Any] = (), p2p_macs: Iterable[Any] = (),
                serial: Optional[str] = None, manufacturer: Optional[str] = None,
                airplay_id: Any = None, hostname: Any = None, addresses: Iterable[Any] = ()) -> List[str]:
    """Every identifier known for a screen, strong first, no duplicates."""
    found: List[str] = []

    def add(kind: str, value: Any) -> None:
        text = str(value or "").strip().lower()
        if text and f"{kind}:{text}" not in found:
            found.append(f"{kind}:{text}")
    if uuid:
        add("uuid", str(uuid).lower().removeprefix("uuid:"))
    for value in macs:
        add("mac", mac(value))
    for value in p2p_macs:
        add("p2p-mac", mac(value))
    if airplay_id:
        add("airplay-id", mac(airplay_id) or airplay_id)
    if serial:
        add("serial", f"{(manufacturer or 'unknown').strip().lower()}/{serial}")
    if hostname:
        add("hostname", str(hostname).rstrip("."))
    for value in addresses:
        add("ip", value)
    return found


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple, set)) else [value]


def endpoint_identifiers(info: Dict[str, Any]) -> List[str]:
    """Identifiers from luma-cast endpoint info: its own `identifiers`, then the classic keys."""
    found = [str(i).lower() for i in _as_list(info.get("identifiers"))]
    for extra in identifiers(uuid=info.get("unique-id"), macs=_as_list(info.get("mac-addresses")),
                             p2p_macs=_as_list(info.get("p2p-mac-addresses")),
                             hostname=info.get("hostname"), addresses=_as_list(info.get("addresses"))):
        if extra not in found:
            found.append(extra)
    return found


def latency_for(info: Dict[str, Any]) -> str:
    if info.get("high-latency"):
        return "high"
    return _LATENCY_CLASS.get(str(info.get("latency-class") or info.get("mirror-class") or "realtime"), "normal")


def modes_for_sources(sources: Iterable[str]) -> List[str]:
    """luma-cast endpoint `sources` -> route modes (`app` = one app window)."""
    sources = set(sources)
    found = set()
    if sources & {"screen", "display"}:
        found.add("mirror")
    if "extend" in sources:
        found.add("extend")
    if "app" in sources:
        found.add("window")
    if "media" in sources:
        found.add("media")
    return [m for m in MODES if m in found]


def screen_entry(endpoint_id: str, info: Dict[str, Any]) -> Dict[str, Any]:
    """A Beam1.Route screen entry (routes.md section 2) for a luma-cast endpoint."""
    entry: Dict[str, Any] = {
        "endpoint_id": endpoint_id,
        "name": str(info.get("name") or endpoint_id),
        "kind": str(info.get("kind") or "other").replace("unknown", "other"),
        "identifiers": endpoint_identifiers(info),
        "addresses": [str(a) for a in _as_list(info.get("addresses"))],
        "available": True,
        "modes_hint": modes_for_sources(info.get("sources") or ()),
    }
    for key in ("model", "manufacturer"):
        if info.get(key):
            entry[key] = str(info[key])
    return entry


def clean(caps: Dict[str, Any]) -> Dict[str, Any]:
    """A probe answer restricted to known keys and values."""
    result = {k: v for k, v in caps.items() if k in TYPES and v is not None}
    if "modes" in result:
        result["modes"] = [m for m in MODES if m in set(result["modes"])]
    if result.get("pairing") not in (None, *PAIRING):
        result["pairing"] = "none"
    if result.get("latency") not in (None, *LATENCY):
        result["latency"] = "normal"
    if result.get("reason") and result["reason"] not in REASONS:
        result["reason"] = "unsupported"
    return result
