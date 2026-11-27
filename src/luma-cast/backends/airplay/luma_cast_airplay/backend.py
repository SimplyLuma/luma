# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Backend controller: turns discovery + sessions into the core-facing model.

This is transport-agnostic on purpose. The core wires it either through the
D-Bus skeleton in :mod:`luma_cast_airplay.dbus_service` (once the core publishes
its backend interface) or drives it directly in tests. It owns the device table,
the credential store and the live session, and raises prompts through a callback
the core supplies (so PIN entry goes through the core dialog, never here).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Dict, List, Optional

from .discovery import AirPlayDiscovery, Receiver
from .features import PairingKind
from .keyring import CredentialStore
from .mirror import MirrorNotAvailable, enabled as mirror_enabled, require_available
from .pairing import Credentials
from .session import PlaySession

_LOGGER = logging.getLogger("luma-cast-airplay")

PromptFn = Callable[[str, dict], Awaitable[str]]


class AirPlayBackend:
    def __init__(self, prompt: Optional[PromptFn] = None) -> None:
        self._devices: Dict[str, Receiver] = {}
        self._discovery: Optional[AirPlayDiscovery] = None
        self._store = CredentialStore()
        self._prompt = prompt
        self._session: Optional[PlaySession] = None
        self.on_device_found: Optional[Callable[[Receiver], None]] = None
        self.on_device_lost: Optional[Callable[[str], None]] = None

    @property
    def protocol(self) -> str:
        return "airplay"

    @property
    def mirror_class(self) -> str:
        # We advertise "buffered" (LL-HLS presentation) unless the gated
        # full-mirror path is built AND enabled.
        return "mirror" if mirror_enabled() else "buffered"

    # -- discovery -----------------------------------------------------
    def start_discovery(self) -> None:
        if self._discovery is not None:
            return
        self._discovery = AirPlayDiscovery(self._added, self._removed)
        self._discovery.start()

    def stop_discovery(self) -> None:
        if self._discovery is not None:
            self._discovery.stop()
            self._discovery = None

    def _added(self, receiver: Receiver) -> None:
        self._devices[receiver.id] = receiver
        _LOGGER.info(
            "AirPlay device: %s (%s) screen=%s hls=%s pairing=%s",
            receiver.name, receiver.model, receiver.caps.supports_screen,
            receiver.caps.supports_hls_video, receiver.caps.pairing,
        )
        if self.on_device_found:
            self.on_device_found(receiver)

    def _removed(self, device_id: str) -> None:
        self._devices.pop(device_id, None)
        if self.on_device_lost:
            self.on_device_lost(device_id)

    def device_props(self, receiver: Receiver) -> dict:
        c = receiver.caps
        return {
            "id": receiver.id,
            "name": receiver.name,
            "host": receiver.host,
            "port": receiver.port,
            "model": receiver.model,
            "protocol": "airplay",
            "mirror-class": self.mirror_class,
            "audio": c.can_play_audio,
            "hls": c.supports_hls_video,
            "pairing": c.pairing,
            "needs-pin": c.pin_required,
            "needs-password": c.password_required,
        }

    def devices(self) -> List[Receiver]:
        return list(self._devices.values())

    # -- casting -------------------------------------------------------
    async def cast(self, device_id: str, options: dict) -> PlaySession:
        receiver = self._devices.get(device_id)
        if receiver is None:
            raise KeyError(f"unknown device {device_id}")
        source = options.get("source", "screen")

        if source in ("screen", "extend") and mirror_enabled():
            # The gated true-mirror path refuses until counsel clears it.
            require_available()

        session = PlaySession(
            host=receiver.host, port=receiver.port, caps=receiver.caps
        )
        cred_hex = self._store.load(device_id)
        if cred_hex:
            session.credentials = Credentials.from_hex(cred_hex)

        await session.connect()

        async def pin_prompt() -> str:
            if self._prompt is None:
                raise RuntimeError("no prompt handler wired by core")
            return await self._prompt("pin", {"device": receiver.name})

        await session.pair(pin_prompt=pin_prompt)
        if (
            receiver.caps.pairing == PairingKind.HAP
            and session.credentials is not None
        ):
            self._store.save(device_id, session.credentials.to_hex())

        if source == "media":
            await session.play_url(options["uri"], options.get("position", 0.0))
        else:
            # screen/extend presentation via LL-HLS origin URL supplied by core
            await session.play_url(options["hls-url"])

        self._session = session
        return session

    async def stop(self) -> None:
        if self._session is not None:
            await self._session.stop()
            self._session = None
