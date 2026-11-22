# SPDX-License-Identifier: Apache-2.0
"""Sign-ins of Flatpak apps (ADR-054 §4.1): the secret portal's per-app secret.

A sandboxed app that stores passwords through libsecret keeps them in its
own encrypted file (``data/keyrings/default.keyring`` in its data folder),
locked with a secret the portal keeps for it in the host keyring under the
attribute ``app_id``. The file travels with the folder; this module carries
the portal's item in the "keychain" zone, so the file opens on the other
device. Values are only ever held in memory and in the encrypted record.
"""
from __future__ import annotations

import base64
import hashlib

ZONE = "keychain"
MAX_ITEMS = 8


def _secret():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret
    return Secret


def read(app: str) -> list[dict[str, object]]:
    try:
        Secret = _secret()
        service = Secret.Service.get_sync(Secret.ServiceFlags.OPEN_SESSION | Secret.ServiceFlags.LOAD_COLLECTIONS, None)
        items = service.search_sync(None, {"app_id": app}, Secret.SearchFlags.ALL | Secret.SearchFlags.UNLOCK | Secret.SearchFlags.LOAD_SECRETS, None)
    except Exception:  # noqa: BLE001 - no keyring: nothing to carry
        return []
    out = []
    for item in items[:MAX_ITEMS]:
        value = item.get_secret()
        if value is None:
            continue
        attributes = dict(item.get_attributes())
        if attributes.get("app_id") != app:
            continue
        out.append({"label": item.get_label(), "attributes": attributes, "content_type": value.get_content_type() or "text/plain",
                    "secret": base64.b64encode(bytes(value.get())).decode()})
    return sorted(out, key=lambda entry: sorted(dict(entry["attributes"]).items()))


def write(entries: list[dict[str, object]]) -> None:
    Secret = _secret()
    service = Secret.Service.get_sync(Secret.ServiceFlags.OPEN_SESSION | Secret.ServiceFlags.LOAD_COLLECTIONS, None)
    collection = Secret.Collection.for_alias_sync(service, Secret.COLLECTION_DEFAULT, Secret.CollectionFlags.NONE, None)
    if collection is None:
        raise RuntimeError("The keyring has no default collection.")
    if collection.get_locked():
        service.unlock_sync([collection], None)
    for entry in entries:
        value = Secret.Value.new(base64.b64decode(str(entry["secret"])), -1, str(entry.get("content_type") or "text/plain"))
        Secret.Item.create_sync(collection, None, str(entry["label"]), dict(entry["attributes"]), value, Secret.ItemCreateFlags.REPLACE, None)


def fingerprint(entries: list[dict[str, object]]) -> str:
    return hashlib.sha256(repr(entries).encode()).hexdigest()


def changed(engine, app: str) -> bool:
    entries = read(app)
    _version, record = engine.get(ZONE, f"portal:{app}")
    return bool(entries) and (record or {}).get("items") != entries


def publish(engine, app: str) -> None:
    entries = read(app)
    if not entries:
        return
    _version, record = engine.get(ZONE, f"portal:{app}")
    if (record or {}).get("items") != entries:
        engine.save(ZONE, f"portal:{app}", {"items": entries})


def restore(engine, app: str, prefer_local: bool = False) -> None:
    if engine.zone(ZONE, create=False) is not None:
        engine.fetch(ZONE)
    _version, record = engine.get(ZONE, f"portal:{app}")
    if not record or not record.get("items"):
        return
    if prefer_local and read(app):
        return
    if read(app) != record["items"]:
        write(record["items"])
