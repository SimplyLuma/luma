# SPDX-License-Identifier: MPL-2.0
"""Per-screen capability probes: what each route to a screen can do (ADR-060 section 2).

Pure Python, no GObject. A backend answers Probe() with what it queried from
the receiver; the core starts from what the endpoint advertised (baseline) and
lays the probe on top, caches the result per endpoint and summarises the routes
of a merged device. Contract: docs/architecture/luma-cast-backends.md, section 2a.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

TTL_SECONDS = 10 * 60
FAILED_TTL_SECONDS = 60
PROBE_TIMEOUT_MS = 2000

# D-Bus types of the probe dictionary; keys outside this table are dropped.
PROBE_TYPES = {
    "protocol": "s", "mirror": "b", "extend": "b", "media": "b", "app": "b", "audio": "b", "input": "b",
    "video-codecs": "as", "audio-codecs": "as", "media-types": "as", "max-width": "u", "max-height": "u",
    "max-framerate": "d", "pairing": "s", "luma-receiver": "b", "apps": "as", "latency-class": "s",
    "unique-id": "s", "mac-addresses": "as", "addresses": "as", "hostname": "s", "model": "s",
    "manufacturer": "s", "probe-ms": "u", "probed": "s", "error": "s",
}
PAIRING = ("none", "pin", "confirm", "password")
ROUTE_ORDER = ("luma", "googlecast", "miracast", "ms-mice", "airplay", "dial", "roku", "airplay-media", "dlna")
MODES = ("mirror", "extend", "app", "media")


def baseline(protocol: str, info: dict, backend_capabilities: dict | None = None) -> dict:
    """What the endpoint's discovery record already says, without a round trip."""
    caps = backend_capabilities or {}
    sources = [str(s) for s in info.get("sources") or ("screen", "extend", "display", "app")]
    stream = bool({"screen", "display", "app"} & set(sources))
    result = {
        "protocol": protocol,
        "mirror": stream,
        "extend": "extend" in sources,
        "media": "media" in sources or bool(caps.get("media")),
        "app": False,
        "audio": bool(info.get("audio")),
        "input": False,
        "pairing": "pin" if info.get("may-ask-for-code") else "none",
        "latency-class": "high" if info.get("high-latency") else str(
            info.get("latency-class") or info.get("mirror-class") or "realtime"),
        "probed": "advertised",
    }
    if stream and caps.get("video-codecs"):
        result["video-codecs"] = list(caps["video-codecs"])
    if caps.get("audio-codecs"):
        result["audio-codecs"] = list(caps["audio-codecs"])
    mode = info.get("preferred-mode")
    if mode and len(mode) >= 2 and mode[0] and mode[1]:
        result["max-width"], result["max-height"] = int(mode[0]), int(mode[1])
    for key in ("unique-id", "mac-addresses", "addresses", "hostname", "model", "manufacturer"):
        if info.get(key):
            result[key] = list(info[key]) if isinstance(info[key], (list, tuple)) else info[key]
    return result


def overlay(base: dict, probed: dict) -> dict:
    """The baseline with the backend's probe answer on top; unknown keys dropped."""
    result = dict(base)
    for key, value in probed.items():
        if key in PROBE_TYPES and value is not None:
            result[key] = value
    if result.get("pairing") not in PAIRING:
        result["pairing"] = "none"
    if not probed.get("error") and probed:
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
        ttl = FAILED_TTL_SECONDS if entry.get("result", {}).get("error") else TTL_SECONDS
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
    """ADR-060 order: Beam, native mirroring, a Luma receiver app, media only."""
    if route.get("protocol") == "luma":
        tier = 0
    elif route.get("mirror") and route.get("latency-class", "realtime") == "realtime":
        tier = 1
    elif route.get("app") and route.get("luma-receiver"):
        tier = 2
    elif route.get("mirror"):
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
        routes.append(route)
    return sorted(routes, key=route_rank)


def modes_for(routes: list[dict]) -> list[str]:
    """Modes the screen offers through any route, in panel order."""
    found = {m for r in routes for m in MODES if r.get(m)}
    return [m for m in MODES if m in found]


def route_variant_types() -> dict:
    return dict(PROBE_TYPES, backend="s")
