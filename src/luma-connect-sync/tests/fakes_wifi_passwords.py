# SPDX-License-Identifier: Apache-2.0
"""Stand-ins for NetworkManager and the person's keyring, with the behaviour Wi-Fi and password sync rely on."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid as uuidlib

from luma_connect_sync import wifi
from luma_connect_sync.passwords import NM_SCHEMA, SCHEMA, identity

SECRET_KEYS = {(setting, key) for setting, key in wifi.SECRETS}


class FakeNetworkManager:
    """Profiles as GetSettings shows them, secrets apart as GetSecrets gives them."""

    def __init__(self, allow_system: bool = True) -> None:
        self.profiles: dict[str, dict] = {}
        self.active: set[str] = set()
        self.allow_system = allow_system
        self.writes: list[tuple[str, str]] = []
        self.running = True
        self.unreadable = False
        self.said: dict | None = None
        self._n = 0

    def make(self, ssid: str, *, psk: str | None = "hunter22", key_mgmt: str = "wpa-psk", conn_id: str | None = None,
             extra: dict | None = None, secrets: dict | None = None, flags: int = 0) -> str:
        settings = {"connection": {"id": conn_id or ssid, "uuid": str(uuidlib.uuid4()), "type": wifi.WIRELESS, "timestamp": 1},
                    wifi.WIRELESS: {"ssid": ssid.encode(), "mode": "infrastructure"},
                    "ipv4": {"method": "auto"}, "ipv6": {"method": "auto"}}
        stored: dict = {}
        if key_mgmt:
            settings[wifi.SECURITY] = {"key-mgmt": key_mgmt}
            if psk is not None:
                stored = {wifi.SECURITY: {"psk": psk}}
        for setting, values in (extra or {}).items():
            settings.setdefault(setting, {}).update(values)
        for setting, values in (secrets or {}).items():
            stored.setdefault(setting, {}).update(values)
        self._n += 1
        path = f"/org/freedesktop/NetworkManager/Settings/{self._n}"
        self.profiles[path] = {"settings": settings, "secrets": stored, "flags": flags}
        return path

    def by_ssid(self, ssid: str) -> list[dict]:
        return [{"path": p, **v} for p, v in self.profiles.items() if v["settings"][wifi.WIRELESS]["ssid"] == ssid.encode()]

    def one(self, ssid: str) -> dict:
        found = self.by_ssid(ssid)
        assert len(found) == 1, (ssid, len(found))
        return found[0]

    # -- the backend
    def available(self) -> bool:
        return self.running

    def connections(self) -> list[dict]:
        self.whole = not self.unreadable
        if self.unreadable:
            return []
        return [{"path": path, "uuid": v["settings"]["connection"]["uuid"], "settings": copy.deepcopy(v["settings"]),
                 "flags": v["flags"], "filename": ""} for path, v in self.profiles.items()]

    def secrets(self, path: str, setting: str) -> dict:
        if path not in self.profiles:
            raise wifi.BackendError("no such profile")
        return copy.deepcopy(self.profiles[path]["secrets"].get(setting, {}))

    def mark(self) -> dict | None:
        if self.unreadable or not self.running:
            raise wifi.BackendError("it is starting")
        return copy.deepcopy(self.said)

    def put_mark(self, said: dict | None) -> None:
        self.said = copy.deepcopy(said)

    def active_uuids(self) -> set[str]:
        return set(self.active)

    def add(self, settings: dict) -> None:
        if not self.allow_system and not settings.get("connection", {}).get("permissions"):
            raise wifi.BackendError("Insufficient privileges", "permission")
        for (setting, key) in [(s, k) for s, values in settings.items() for k in values]:
            assert (setting, key) in wifi.TYPES, f"{setting}.{key} would not be written"
        settings = copy.deepcopy(settings)
        stored: dict = {}
        for setting, key in SECRET_KEYS:
            if key in settings.get(setting, {}):
                stored.setdefault(setting, {})[key] = settings[setting].pop(key)
        self._n += 1
        path = f"/org/freedesktop/NetworkManager/Settings/{self._n}"
        self.profiles[path] = {"settings": settings, "secrets": stored, "flags": 0}
        self.writes.append(("add", path))

    def update(self, path: str, changes: dict, secrets: dict) -> None:
        profile = self.profiles[path]
        for setting, values in changes.items():
            for key, value in values.items():
                assert (setting, key) in wifi.TYPES
                if value is None:
                    profile["settings"].get(setting, {}).pop(key, None)
                else:
                    profile["settings"].setdefault(setting, {})[key] = copy.deepcopy(value)
        for setting, values in secrets.items():
            profile["secrets"].setdefault(setting, {}).update(values)
        self.writes.append(("update", path))

    def delete(self, path: str) -> None:
        assert self.profiles[path]["settings"]["connection"]["uuid"] not in self.active, "the network in use was deleted"
        del self.profiles[path]
        self.writes.append(("delete", path))

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps([(p, wifi._plain_tree(v["settings"]), v["secrets"]) for p, v in sorted(self.profiles.items())],
                                         sort_keys=True).encode()).hexdigest()


class FakeKeyring:
    """The default collection: items with attributes, label and a text secret. Searches match a subset of attributes."""

    def __init__(self) -> None:
        self.items: list[dict] = []
        self.locked = False
        self.said: dict[str, dict] = {}
        self.writes = 0
        self._clock = 0

    def add(self, label: str, attributes: dict, secret: str, kind: str = "text/plain") -> None:
        self._clock += 1
        self.items.append({"label": label, "attributes": dict(attributes), "secret": secret, "type": kind, "modified": self._clock})

    def find(self, attributes: dict) -> list[dict]:
        return [i for i in self.items if all(i["attributes"].get(k) == v for k, v in attributes.items())]

    # -- the backend
    def available(self) -> bool:
        return not self.locked

    def search(self, attributes: dict) -> list[dict]:
        if self.locked:
            return []
        return [copy.deepcopy(i) for i in self.find(attributes)]

    def stamps(self, attributes: dict) -> list:
        return sorted([sorted(i["attributes"].items()), i["modified"]] for i in self.find(attributes))

    def store(self, label: str, attributes: dict, secret: str, kind: str = "text/plain") -> None:
        assert not self.locked
        self.writes += 1
        self._clock += 1
        for item in self.items:
            if identity(item["attributes"]) == identity(attributes):
                item.update({"label": label, "attributes": dict(attributes), "secret": secret, "type": kind, "modified": self._clock})
                return
        self.add(label, attributes, secret, kind)

    def delete(self, attributes: dict) -> bool:
        self.writes += 1
        self.items = [i for i in self.items if identity(i["attributes"]) != identity(attributes)]
        return True

    def mark(self, kind: str) -> dict | None:
        assert not self.locked
        return copy.deepcopy(self.said.get(kind))

    def put_mark(self, kind: str, said: dict | None) -> None:
        assert not self.locked
        self.said[kind] = copy.deepcopy(said)
        if said is None:
            del self.said[kind]

    def nm_secret(self, uuid: str, setting: str, key: str) -> str | None:
        found = self.find({SCHEMA: NM_SCHEMA, "connection-uuid": uuid, "setting-name": setting, "setting-key": key})
        return found[0]["secret"] if found else None

    def store_nm_secret(self, uuid: str, connection: str, setting: str, key: str, secret: str) -> None:
        self.store(f"Network secret for {connection}/{setting}/{key}",
                   {SCHEMA: NM_SCHEMA, "connection-uuid": uuid, "setting-name": setting, "setting-key": key}, secret)
