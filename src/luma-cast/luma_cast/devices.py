# SPDX-License-Identifier: MPL-2.0
"""One device list from every backend: merge, name, rank and remember.

Pure Python over plain dictionaries (no GObject), so the rules in
docs/architecture/luma-cast-backends.md ("Merge and ranking") are unit tested
directly. The service feeds endpoints in and reads Device views out.
"""
from __future__ import annotations

import hashlib
import locale
import re
import time
import unicodedata
from dataclasses import dataclass, field

from . import probe

PROTOCOL_SCORE = {
    "googlecast": 100,
    "airplay": 100,
    "luma": 100,
    "ms-mice": 70,
    "miracast": 60,
    "dlna": 20,
    "loopback": 90,
}
# Protocols that present the screen through a buffered player (AirPlay /play
# LL-HLS, about 1-2 s behind) rank below every real-time mirroring protocol.
BUFFERED_SCORE = 40
LATENCY_ORDER = ("realtime", "buffered", "high")
FAILURE_PENALTY = 50
FAILURE_WINDOW = 10 * 60
RECENT_WINDOW = 30 * 24 * 3600
KINDS = ("tv", "speaker-display", "computer", "conference-room", "projector", "unknown")
STREAM_SOURCES = ("screen", "extend", "display", "app")

# Trailing words receivers add to say which protocol they are, stripped before
# names are compared: "Living Room TV (AirPlay)", "Office Chromecast".
_PROTOCOL_WORDS = re.compile(
    r"[\s\-_.:]*[(\[]?\s*(airplay( ?2)?|chromecast( built-in)?|google ?cast|miracast|screen ?mirroring|"
    r"dlna|dmr|media ?renderer|wireless ?display|cast)\s*[)\]]?\s*$",
    re.IGNORECASE)


def normalize_name(name: str) -> str:
    value = unicodedata.normalize("NFKC", name or "").casefold().strip()
    for _ in range(3):
        stripped = _PROTOCOL_WORDS.sub("", value).strip()
        if stripped == value or not stripped:
            break
        value = stripped
    value = re.sub(r"[\W_]+", " ", value).strip()
    return value


def normalize_mac(mac: str) -> str | None:
    digits = re.sub(r"[^0-9a-fA-F]", "", mac or "")
    if len(digits) != 12:
        return None
    octets = [int(digits[i:i + 2], 16) for i in range(0, 12, 2)]
    octets[0] &= ~0x02  # a Wi-Fi Direct device address sets the locally administered bit
    return ":".join(f"{o:02x}" for o in octets)


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


@dataclass
class Endpoint:
    backend: str
    endpoint_id: str
    info: dict

    @property
    def protocol(self) -> str:
        return str(self.info.get("protocol") or self.backend)

    @property
    def key(self) -> tuple[str, str]:
        return (self.backend, self.endpoint_id)

    def strong_identities(self) -> set[str]:
        """Identifiers that name one physical receiver, and are worth remembering."""
        ids = set()
        for mac in _as_list(self.info.get("mac-addresses")):
            normalized = normalize_mac(str(mac))
            if normalized:
                ids.add("mac:" + normalized)
        unique = self.info.get("unique-id")
        if unique:
            ids.add("uid:" + str(unique).strip().lower())
        return ids

    def weak_identities(self) -> set[str]:
        """Identifiers that only hold while both are seen now (addresses change)."""
        ids = set()
        interface = str(self.info.get("interface") or "")
        for address in _as_list(self.info.get("addresses")):
            address = str(address).strip().lower()
            if address:
                ids.add(f"ip:{interface}:{address}")
        return ids

    def name_identity(self) -> str | None:
        name = normalize_name(str(self.info.get("name") or ""))
        if not name:
            return None
        manufacturer = normalize_name(str(self.info.get("manufacturer") or ""))
        return f"name:{name}|{manufacturer}"

    @property
    def latency_class(self) -> str:
        """realtime (mirroring), buffered (a player 1-2 s behind) or high (DLNA, seconds)."""
        if self.info.get("high-latency"):
            return "high"
        declared = str(self.info.get("latency-class") or self.info.get("mirror-class") or "")
        if declared == "buffered":
            return "buffered"
        if declared == "high":
            return "high"
        return "realtime"

    @property
    def score(self) -> int:
        base = PROTOCOL_SCORE.get(self.protocol, 10)
        if self.latency_class == "buffered":
            return min(base, BUFFERED_SCORE)
        if self.latency_class == "high":
            return min(base, PROTOCOL_SCORE["dlna"])
        return base

    def sources(self) -> list[str]:
        sources = _as_list(self.info.get("sources"))
        return [str(s) for s in sources] if sources else list(STREAM_SOURCES)


@dataclass
class Remembered:
    """What luma-cast keeps about a device between sessions (devices.json)."""
    id: str
    name: str = ""
    kind: str = "unknown"
    identities: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    pinned: bool = False
    last_used: float = 0.0
    last_choices: dict = field(default_factory=dict)
    last_protocol: str = ""
    failures: dict = field(default_factory=dict)  # protocol -> unix time of last failure

    def to_json(self) -> dict:
        return {
            "name": self.name, "kind": self.kind, "identities": sorted(set(self.identities)),
            "names": sorted(set(self.names)), "pinned": self.pinned, "last-used": self.last_used,
            "last-choices": self.last_choices, "last-protocol": self.last_protocol,
            "failures": self.failures,
        }

    @classmethod
    def from_json(cls, device_id: str, data: dict) -> "Remembered":
        return cls(
            id=device_id, name=str(data.get("name", "")), kind=str(data.get("kind", "unknown")),
            identities=list(data.get("identities", [])), names=list(data.get("names", [])),
            pinned=bool(data.get("pinned", False)), last_used=float(data.get("last-used", 0.0)),
            last_choices=dict(data.get("last-choices", {})),
            last_protocol=str(data.get("last-protocol", "")),
            failures={str(k): float(v) for k, v in dict(data.get("failures", {})).items()})

    @property
    def remembered(self) -> bool:
        return self.pinned or self.last_used > 0


@dataclass
class Device:
    id: str
    endpoints: list[Endpoint]
    memory: Remembered
    rank: int = 0
    casting: bool = False
    routes: list = field(default_factory=list)

    def _best_endpoints(self) -> list[Endpoint]:
        return sorted(self.endpoints, key=lambda e: (-e.score, e.protocol != "googlecast", e.protocol))

    @property
    def name(self) -> str:
        for endpoint in self._best_endpoints():
            name = str(endpoint.info.get("name") or "").strip()
            if name:
                return name
        return self.memory.name or "Screen"

    @property
    def kind(self) -> str:
        for endpoint in self._best_endpoints():
            kind = str(endpoint.info.get("kind") or "")
            if kind == "streaming-stick":
                return "tv"
            if kind in KINDS and kind != "unknown":
                return kind
        return self.memory.kind if self.memory.kind in KINDS else "unknown"

    @property
    def protocols(self) -> list[str]:
        seen = []
        for endpoint in self._best_endpoints():
            if endpoint.protocol not in seen:
                seen.append(endpoint.protocol)
        return seen

    @property
    def capabilities(self) -> list[str]:
        caps = []
        for endpoint in self.endpoints:
            for source in endpoint.sources():
                if source not in caps:
                    caps.append(source)
            if endpoint.info.get("audio") and "audio" not in caps:
                caps.append("audio")
        order = ["screen", "extend", "display", "app", "audio", "media"]
        return sorted(caps, key=lambda c: order.index(c) if c in order else len(order))

    @property
    def direct(self) -> bool:
        return bool(self.endpoints) and all(e.info.get("wifi-direct") for e in self.endpoints)

    @property
    def latency_class(self) -> str:
        stream = [e for e in self.endpoints if set(e.sources()) & set(STREAM_SOURCES)] or self.endpoints
        if not stream:
            return "realtime"
        return min((e.latency_class for e in stream), key=LATENCY_ORDER.index)

    @property
    def higher_delay(self) -> bool:
        return self.latency_class != "realtime"

    @property
    def busy(self) -> bool:
        return any(e.info.get("busy") for e in self.endpoints)

    def native_size(self) -> tuple[int, int]:
        for endpoint in self._best_endpoints():
            mode = endpoint.info.get("preferred-mode")
            if mode and len(mode) >= 2 and mode[0] and mode[1]:
                return int(mode[0]), int(mode[1])
        return 0, 0

    def section(self, now: float) -> str:
        if self.memory.pinned:
            return "pinned"
        if self.memory.last_used and now - self.memory.last_used < RECENT_WINDOW:
            return "recent"
        return "nearby"

    def to_dict(self, now: float) -> dict:
        width, height = self.native_size()
        best = self._best_endpoints()
        manufacturer = next((str(e.info["manufacturer"]) for e in best if e.info.get("manufacturer")), "")
        model = next((str(e.info["model"]) for e in best if e.info.get("model")), "")
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "recent": self.section(now) == "recent" or (
                bool(self.memory.last_used) and now - self.memory.last_used < RECENT_WINDOW),
            "last-used": int(self.memory.last_used * 1_000_000),
            "direct": self.direct,
            "higher-delay": self.higher_delay,
            "latency-class": self.latency_class,
            "capabilities": self.capabilities,
            "native-width": width,
            "native-height": height,
            "last-choices": dict(self.memory.last_choices),
            "pinned": self.memory.pinned,
            "rank": self.rank,
            "busy": self.busy,
            "casting": self.casting,
            "may-ask-for-code": any(e.info.get("may-ask-for-code") for e in self.endpoints),
            "manufacturer": manufacturer,
            "model": model,
            "protocols": self.protocols,
            "routes": self.routes,
            "modes": probe.modes_for(self.routes) if self.routes else [],
        }

    def choose_endpoint(self, source: str, now: float | None = None) -> Endpoint | None:
        """The endpoint to use for `source`, best protocol first."""
        now = time.time() if now is None else now
        candidates = [e for e in self.endpoints if source in e.sources()]
        if not candidates:
            return None

        def score(endpoint: Endpoint):
            value = endpoint.score
            failed = self.memory.failures.get(endpoint.protocol, 0.0)
            if failed and now - failed < FAILURE_WINDOW:
                value -= FAILURE_PENALTY
            if endpoint.info.get("busy"):
                value -= 5
            tie = (1 if endpoint.protocol == self.memory.last_protocol else 0,
                   1 if endpoint.protocol == "googlecast" else 0)
            return (value, tie)

        return max(candidates, key=score)


def device_id_for(identities: set[str]) -> str:
    seed = sorted(i for i in identities if not i.startswith("ip:"))[0] if identities else repr(time.time())
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _collate_key(name: str):
    try:
        return locale.strxfrm(name.casefold())
    except Exception:  # locale not configured in minimal environments
        return name.casefold()


class Registry:
    """Live endpoints merged into devices, with remembered history."""

    def __init__(self, remembered: dict[str, Remembered] | None = None) -> None:
        self.remembered: dict[str, Remembered] = dict(remembered or {})
        self.endpoints: dict[tuple[str, str], Endpoint] = {}
        self.devices: dict[str, Device] = {}
        self.casting_device: str | None = None
        self._transient: dict[str, Remembered] = {}
        # (endpoints) -> routes, best first; set by the service (probe.routes_for).
        self.route_provider = None

    # -- endpoints -----------------------------------------------------------------

    def add_endpoint(self, backend: str, endpoint_id: str, info: dict) -> None:
        self.endpoints[(backend, endpoint_id)] = Endpoint(backend, endpoint_id, dict(info))

    def remove_endpoint(self, backend: str, endpoint_id: str) -> None:
        self.endpoints.pop((backend, endpoint_id), None)

    def remove_backend(self, backend: str) -> None:
        for key in [k for k in self.endpoints if k[0] == backend]:
            del self.endpoints[key]

    # -- merge ---------------------------------------------------------------------

    def rebuild(self, now: float | None = None) -> tuple[dict[str, dict], list[str]]:
        """Recompute devices. Returns (changed dictionaries by id, removed ids)."""
        now = time.time() if now is None else now
        before = {device_id: device.to_dict(now) for device_id, device in self.devices.items()}
        groups = self._group()
        devices: dict[str, Device] = {}
        claimed: set[str] = set()
        for group in groups:
            device_id = self._identify(group, claimed)
            claimed.add(device_id)
            memory = (self.remembered.get(device_id) or self._transient.get(device_id)
                      or Remembered(id=device_id))
            self._transient[device_id] = memory
            device = Device(device_id, group, memory, casting=(device_id == self.casting_device),
                            routes=self.route_provider(group) if self.route_provider else [])
            memory.name = device.name
            memory.kind = device.kind
            if memory.remembered:
                self._learn(memory, group)
                self.remembered[device_id] = memory
            devices[device_id] = device
        ordered = sorted(devices.values(), key=lambda d: self._order_key(d, now))
        for index, device in enumerate(ordered):
            device.rank = index
        self.devices = {d.id: d for d in ordered}
        after = {device_id: device.to_dict(now) for device_id, device in self.devices.items()}
        changed = {i: d for i, d in after.items() if before.get(i) != d}
        removed = [i for i in before if i not in after]
        return changed, removed

    def _group(self) -> list[list[Endpoint]]:
        endpoints = list(self.endpoints.values())
        parent = list(range(len(endpoints)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        index_by_key: dict[str, int] = {}
        for i, endpoint in enumerate(endpoints):
            keys = endpoint.strong_identities() | endpoint.weak_identities()
            name = endpoint.name_identity()
            if name:
                keys.add(name)
            for key in keys:
                if key in index_by_key:
                    other = endpoints[index_by_key[key]]
                    # Never merge two endpoints of the same backend on a name alone:
                    # two identical "TV" receivers in one building are two devices.
                    if key.startswith("name:") and other.backend == endpoint.backend:
                        continue
                    if key.startswith("name:") and self._conflicting(other, endpoint):
                        continue
                    union(index_by_key[key], i)
                else:
                    index_by_key[key] = i
        # Remembered merges: endpoints whose strong ids were once one device.
        for memory in self.remembered.values():
            members = [i for i, e in enumerate(endpoints) if e.strong_identities() & set(memory.identities)]
            for i in members[1:]:
                union(members[0], i)
        groups: dict[int, list[Endpoint]] = {}
        for i, endpoint in enumerate(endpoints):
            groups.setdefault(find(i), []).append(endpoint)
        return [sorted(g, key=lambda e: e.key) for g in groups.values()]

    @staticmethod
    def _conflicting(a: Endpoint, b: Endpoint) -> bool:
        """Both report MAC addresses and none match: different hardware, same name."""
        macs_a = {normalize_mac(str(m)) for m in _as_list(a.info.get("mac-addresses"))} - {None}
        macs_b = {normalize_mac(str(m)) for m in _as_list(b.info.get("mac-addresses"))} - {None}
        return bool(macs_a and macs_b and not (macs_a & macs_b))

    def _identify(self, group: list[Endpoint], claimed: set[str]) -> str:
        strong = set().union(*(e.strong_identities() for e in group))
        names = {n for n in (e.name_identity() for e in group) if n}
        best = None
        for device_id, memory in self.remembered.items():
            if device_id in claimed:
                continue
            if strong & set(memory.identities):
                return device_id
            if best is None and not strong and names & set(memory.names):
                best = device_id
        if best:
            return best
        seed = strong or names or {f"endpoint:{group[0].backend}:{group[0].endpoint_id}"}
        device_id = device_id_for(seed)
        while device_id in claimed:
            device_id = hashlib.sha256(device_id.encode()).hexdigest()[:16]
        return device_id

    @staticmethod
    def _learn(memory: Remembered, group: list[Endpoint]) -> None:
        identities = set(memory.identities)
        names = set(memory.names)
        for endpoint in group:
            identities |= endpoint.strong_identities()
            name = endpoint.name_identity()
            if name:
                names.add(name)
        memory.identities = sorted(identities)
        memory.names = sorted(names)

    def _order_key(self, device: Device, now: float):
        section = device.section(now)
        if section == "pinned":
            return (0, 0.0, _collate_key(device.name), device.id)
        if section == "recent":
            return (1, -device.memory.last_used, _collate_key(device.name), device.id)
        return (2, 0.0, _collate_key(device.name), device.id)

    # -- history ---------------------------------------------------------------------

    def remember_cast(self, device_id: str, choices: dict, protocol: str, now: float | None = None) -> None:
        device = self.devices.get(device_id)
        memory = self.remembered.get(device_id) or (device.memory if device else Remembered(id=device_id))
        memory.last_used = time.time() if now is None else now
        memory.last_choices = {k: v for k, v in choices.items()
                               if k in ("source", "optimize", "audio", "app-id", "connector")}
        memory.last_protocol = protocol
        memory.failures.pop(protocol, None)
        if device:
            memory.name, memory.kind = device.name, device.kind
            self._learn(memory, device.endpoints)
            device.memory = memory
        self.remembered[device_id] = memory

    def remember_failure(self, device_id: str, protocol: str, now: float | None = None) -> None:
        device = self.devices.get(device_id)
        memory = self.remembered.get(device_id) or (device.memory if device else None)
        if memory is None:
            return
        memory.failures[protocol] = time.time() if now is None else now

    def set_pinned(self, device_id: str, pinned: bool) -> bool:
        device = self.devices.get(device_id)
        memory = self.remembered.get(device_id) or (device.memory if device else None)
        if memory is None:
            return False
        memory.pinned = pinned
        if device:
            memory.name, memory.kind = device.name, device.kind
            self._learn(memory, device.endpoints)
        if memory.remembered:
            self.remembered[device_id] = memory
        else:
            self.remembered.pop(device_id, None)
        return True

    def forget(self, device_id: str) -> Remembered | None:
        memory = self.remembered.pop(device_id, None)
        device = self.devices.get(device_id)
        if device:
            device.memory = Remembered(id=device_id, name=device.name, kind=device.kind)
        return memory

    def remembered_list(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        result = []
        for device_id, memory in self.remembered.items():
            if device_id in self.devices:
                entry = self.devices[device_id].to_dict(now)
                entry["present"] = True
            else:
                entry = {
                    "id": device_id, "name": memory.name or "Screen", "kind": memory.kind,
                    "recent": bool(memory.last_used) and now - memory.last_used < RECENT_WINDOW,
                    "last-used": int(memory.last_used * 1_000_000), "direct": False,
                    "higher-delay": False, "latency-class": "realtime", "capabilities": [], "native-width": 0, "native-height": 0,
                    "last-choices": dict(memory.last_choices), "pinned": memory.pinned,
                    "rank": 0, "busy": False, "casting": False, "may-ask-for-code": False,
                    "manufacturer": "", "model": "", "protocols": [], "present": False,
                }
            result.append(entry)
        result.sort(key=lambda d: (not d["pinned"], -d["last-used"], _collate_key(d["name"])))
        return result
