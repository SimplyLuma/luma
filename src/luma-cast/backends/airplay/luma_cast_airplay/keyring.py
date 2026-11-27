# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Store AirPlay HomeKit credentials in the Secret Service keyring.

Per ADR-034, pairing secrets live in the keyring, never in
``devices.json``. Each device's credential is stored under a distinct attribute
set so it survives restarts and reboots. Falls back to an in-memory store when
no Secret Service is available (e.g. on a headless build host during tests).
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

_LOGGER = logging.getLogger("luma-cast-airplay")

_SCHEMA = "org.projectluma.cast.airplay"


class CredentialStore:
    def __init__(self) -> None:
        self._mem: Dict[str, str] = {}
        self._collection = None
        try:
            import secretstorage  # type: ignore

            self._bus = secretstorage.dbus_init()
            self._collection = secretstorage.get_default_collection(self._bus)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.info("Secret Service unavailable, using in-memory store: %s", exc)

    def save(self, device_id: str, credential_hex: str) -> None:
        if self._collection is not None:
            try:
                attrs = {"schema": _SCHEMA, "device": device_id}
                for item in self._collection.search_items(attrs):
                    item.delete()
                self._collection.create_item(
                    f"Luma Cast AirPlay: {device_id}", attrs,
                    credential_hex.encode(), replace=True,
                )
                return
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("keyring save failed, using memory: %s", exc)
        self._mem[device_id] = credential_hex

    def load(self, device_id: str) -> Optional[str]:
        if self._collection is not None:
            try:
                attrs = {"schema": _SCHEMA, "device": device_id}
                for item in self._collection.search_items(attrs):
                    return item.get_secret().decode()
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("keyring load failed: %s", exc)
        return self._mem.get(device_id)

    def forget(self, device_id: str) -> None:
        self._mem.pop(device_id, None)
        if self._collection is not None:
            try:
                attrs = {"schema": _SCHEMA, "device": device_id}
                for item in self._collection.search_items(attrs):
                    item.delete()
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("keyring forget failed: %s", exc)
