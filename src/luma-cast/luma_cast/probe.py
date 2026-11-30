# SPDX-License-Identifier: MPL-2.0
"""Per-screen capability probes: what each route to a screen can do (ADR-060 section 2).

Pure Python, no GObject. A backend answers Probe() with what it queried from
the receiver; the core starts from what the endpoint advertised (baseline) and
lays the probe on top, caches the result per endpoint and summarises the routes
of a merged device. Contract: docs/architecture/luma-cast-backends.md, section 2a,
whose keys are the Beam route capability keys (docs/beam/routes.md section 4).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

TTL_SECONDS = 24 * 60 * 60
FAILED_TTL_SECONDS = 60
PROBE_TIMEOUT_MS = 3000

# D-Bus types of a route: the Beam route capability keys (docs/beam/routes.md section 4)
# plus luma-cast's extensions; keys outside this table are dropped.
PROBE_TYPES = {
    "protocol": "s", "modes": "as", "video_codecs": "as", "max_width": "u", "max_height": "u",
    "max_fps": "u", "audio": "b", "audio_codecs": "as", "input": "as", "pairing": "s", "latency": "s",
    "hdr": "b", "ready": "b", "reason": "s", "apps": "as", "luma_receiver": "b", "media_types": "as",
    "identifiers": "as", "manufacturer": "s", "model": "s", "probed": "s", "probe_ms": "u",
}
PAIRING = ("none", "pin", "code", "room-code", "homekit", "confirm", "password")
LATENCY_CLASS = {"realtime": "low", "buffered": "normal", "high": "high"}
ROUTE_ORDER = ("luma", "googlecast", "miracast", "ms-mice", "airplay", "dial", "roku", "airplay-media", "dlna")
MODES = ("mirror", "extend", "window", "stage", "media")


def _list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple, set)) else [value]


def identifiers_of(info: dict) -> list[str]:
    """`type:value` identifiers (routes.md section 3) from endpoint info."""
    found = [str(i).lower() for i in _list(info.get("identifiers"))]

    def add(kind: str, value) -> None:
        text = str(value or "").strip().lower()
        if text and f"{kind}:{text}" not in found:
            found.append(f"{kind}:{text}")
    add("uuid", str(info.get("unique-id") or "").removeprefix("uuid:"))
    for mac in _list(info.get("mac-addresses")):
        add("mac", mac)
    add("hostname", str(info.get("hostname") or "").rstrip("."))
    for address in _list(info.get("addresses")):
        add("ip", address)
    return found


def baseline(protocol: str, info: dict, backend_capabilities: dict | None = None) -> dict:
    """What the endpoint's discovery record already says, without a round trip."""
    caps = backend_capabilities or {}
    sources = set(str(s) for s in info.get("sources") or ("screen", "extend", "display", "app"))
    modes = []
    if sources & {"screen", "display"}:
        modes.append("mirror")
    if "extend" in sources:
        modes.append("extend")
    if "app" in sources:  # luma-cast's "app" source is one app window
        modes.append("window")
    if "media" in sources or caps.get("media"):
        modes.append("media")
    latency = "high" if info.get("high-latency") else LATENCY_CLASS.get(
        str(info.get("latency-class") or info.get("mirror-class") or "realtime"), "normal")
    result = {
        "protocol": protocol,
        "modes": modes,
        "audio": bool(info.get("audio")),
        "pairing": "pin" if info.get("may-ask-for-code") else "none",
        "latency": latency,
        "ready": True,
        "probed": "advertised",
        "identifiers": identifiers_of(info),
    }
    if {"mirror", "extend", "window"} & set(modes) and caps.get("video-codecs"):
        result["video_codecs"] = list(caps["video-codecs"])
    if caps.get("audio-codecs"):
        result["audio_codecs"] = list(caps["audio-codecs"])
    mode = info.get("preferred-mode")
    if mode and len(mode) >= 2 and mode[0] and mode[1]:
        result["max_width"], result["max_height"] = int(mode[0]), int(mode[1])
        if len(mode) >= 3 and mode[2]:
            result["max_fps"] = int(round(float(mode[2])))
    for key in ("model", "manufacturer"):
        if info.get(key):
            result[key] = str(info[key])
    return result


def overlay(base: dict, probed: dict) -> dict:
    """The baseline with the backend's probe answer on top; unknown keys dropped.

    A failed probe (ready false) keeps the advertised capabilities and records why."""
    result = dict(base)
    failed = probed.get("ready") is False
    for key, value in probed.items():
        if key not in PROBE_TYPES or value is None:
            continue
        if failed and key not in ("ready", "reason", "probe_ms"):
            continue
        if key == "identifiers":
            value = list(dict.fromkeys([*result.get("identifiers", []), *(str(v).lower() for v in value)]))
        result[key] = value
    if result.get("pairing") not in PAIRING:
        result["pairing"] = "none"
    if "modes" in result:
        result["modes"] = [m for m in MODES if m in set(result["modes"])]
    if probed and not failed:
        result["probed"] = str(probed.get("probed") or "queried")
    return result


class ProbeCache:
    """Probe results per (backend, endpoint id), kept across restarts for TTL_SECONDS."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.entries: dict[tuple[str, str], dict] = {}

    @classmethod
    def default(cls) -> "ProbeCache":
        from .state import state_dir  # noqa: PLC0415 - state imports devices, which imports this
        cache = cls(state_dir() / "probes.json")
        cache.load()
        return cache

    def load(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        try:
            data = json.loads(self.path.read_text()) if self.path else {}
        except (OSError, ValueError):
            data = {}
        for key, entry in data.items() if isinstance(data, dict) else ():
            backend, _, endpoint_id = key.partition("/")
            if isinstance(entry, dict) and not self._expired(entry, now):
                self.entries[(backend, endpoint_id)] = entry

    def save(self) -> None:
        if not self.path:
            return
        from .state import atomic_write  # noqa: PLC0415
        atomic_write(self.path, json.dumps({f"{b}/{e}": v for (b, e), v in self.entries.items()},
                                           indent=1, sort_keys=True))

    @staticmethod
    def _expired(entry: dict, now: float) -> bool:
        ttl = FAILED_TTL_SECONDS if entry.get("result", {}).get("ready") is False else TTL_SECONDS
        return now - float(entry.get("at", 0)) > ttl

    def fresh(self, backend: str, endpoint_id: str, fingerprint: str, now: float | None = None) -> dict | None:
        """The cached result, if it is young and the endpoint still looks the same."""
        now = time.time() if now is None else now
        entry = self.entries.get((backend, endpoint_id))
        if not entry or self._expired(entry, now) or entry.get("fingerprint") != fingerprint:
            return None
        return entry["result"]

    def put(self, backend: str, endpoint_id: str, fingerprint: str, result: dict,
            now: float | None = None) -> None:
        self.entries[(backend, endpoint_id)] = {
            "at": time.time() if now is None else now, "fingerprint": fingerprint, "result": result}

    def get(self, backend: str, endpoint_id: str) -> dict | None:
        entry = self.entries.get((backend, endpoint_id))
        return entry["result"] if entry else None

    def forget(self, backend: str, endpoint_id: str) -> None:
        self.entries.pop((backend, endpoint_id), None)


def fingerprint(info: dict) -> str:
    """Changes when the endpoint moves or is replaced, which invalidates its probe."""
    parts = [str(info.get(k) or "") for k in ("unique-id", "hostname", "model")]
    parts += sorted(str(a) for a in info.get("addresses") or ())
    return "|".join(parts)


def route_rank(route: dict) -> tuple:
    """ADR-060 order: Beam, native mirroring, a Luma receiver app, buffered mirroring, media only."""
    modes = set(route.get("modes") or ())
    if route.get("protocol") == "luma":
        tier = 0
    elif "mirror" in modes and route.get("latency", "low") == "low":
        tier = 1
    elif route.get("luma_receiver"):
        tier = 2
    elif "mirror" in modes:
        tier = 3
    else:
        tier = 4
    protocol = str(route.get("protocol"))
    return (tier, ROUTE_ORDER.index(protocol) if protocol in ROUTE_ORDER else len(ROUTE_ORDER))


def routes_for(endpoints: list, cache: ProbeCache, capabilities: dict[str, dict]) -> list[dict]:
    """One route per endpoint of a device, best first (endpoints: devices.Endpoint)."""
    routes = []
    for endpoint in endpoints:
        base = baseline(endpoint.protocol, endpoint.info, capabilities.get(endpoint.backend))
        probed = cache.get(endpoint.backend, endpoint.endpoint_id)
        route = overlay(base, probed) if probed else base
        route["backend"] = endpoint.backend
        route["endpoint"] = endpoint.endpoint_id
        routes.append(route)
    return sorted(routes, key=route_rank)


def modes_for(routes: list[dict]) -> list[str]:
    """Modes the screen offers through any route, in panel order."""
    found = {m for r in routes for m in r.get("modes") or ()}
    return [m for m in MODES if m in found]


def route_variant_types() -> dict:
    return dict(PROBE_TYPES, backend="s", endpoint="s")
