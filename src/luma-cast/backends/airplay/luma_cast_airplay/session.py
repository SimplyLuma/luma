# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""The AirPlay sender session: pair, then present the screen via /play HLS.

This drives the clean, no-FairPlay presentation path end to end:

1. connect the control channel, ``GET /info``;
2. pair (transient / HAP) and, for HAP, verify credentials, enabling the
   ChaCha20 control channel;
3. ``POST /play`` with a ``Content-Location`` pointing at our LL-HLS origin (or
   a plain http(s) media URL for ``cast_media``);
4. keep the session alive and poll ``/playback-info`` for state and stats.

Full type-110 mirroring is intentionally *not* here; see ``mirror.py``.
"""

from __future__ import annotations

import asyncio
import logging
import plistlib
import uuid
from dataclasses import dataclass, field
from typing import Dict, Optional

from . import tlv8
from .features import Capabilities, PairingKind
from .pairing import (
    Credentials,
    HapPairSetup,
    HapPairVerify,
    TransientPairing,
    hkdf,
)
from .rtsp import RtspConnection

_LOGGER = logging.getLogger("luma-cast-airplay")

PLAY_HEADERS = {
    "User-Agent": "Luma-Cast/1.0",
    "Content-Type": "application/x-apple-binary-plist",
    "X-Apple-ProtocolVersion": "1",
}


class SessionError(Exception):
    pass


@dataclass
class PlaySession:
    """One presentation/media session over an AirPlay control channel."""

    host: str
    port: int
    caps: Capabilities
    conn: Optional[RtspConnection] = None
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()).upper())
    credentials: Optional[Credentials] = None
    state: str = "idle"

    async def connect(self) -> dict:
        self.conn = await RtspConnection.connect(self.host, self.port)
        resp = await self.conn.get(
            "/info", headers={"Content-Type": "application/x-apple-binary-plist"}
        )
        return resp.plist() if resp.code == 200 else {}

    async def pair(self, pin_prompt=None) -> None:
        """Authenticate and, for real AirPlay 2 receivers, turn on control-channel
        encryption. ``pin_prompt`` is an async callable returning the on-screen
        code; used for the HAP/PIN path, unused for transient.

        If a receiver advertises transient but actually needs a code, the
        transient attempt raises and we fall back to PIN pairing.
        """
        assert self.conn is not None
        if self.caps.pairing == PairingKind.TRANSIENT:
            try:
                tp = TransientPairing(self._post_control)
                await tp.run()
                self.conn.enable_encryption(tp.control())
                self.state = "paired"
                return
            except Exception as exc:  # noqa: BLE001
                if pin_prompt is None:
                    raise
                # Receiver wants an on-screen code despite advertising transient.
                await self._pair_pin(pin_prompt)
                return
        if self.caps.pairing == PairingKind.HAP:
            await self._pair_pin(pin_prompt)
            return
        # PairingKind.NONE / LEGACY: /play may work without control encryption.
        self.state = "paired"

    async def _pair_pin(self, pin_prompt) -> None:
        if self.credentials is None:
            if pin_prompt is None:
                raise SessionError("this receiver needs the on-screen code (no prompt wired)")
            setup = HapPairSetup(self._post_control)
            await setup.start()
            pin = await pin_prompt()
            self.credentials = await setup.finish(pin)
        verify = HapPairVerify(self._post_control, self.credentials)
        await verify.run()
        self.conn.enable_encryption(verify.control())
        self.state = "paired"

    async def _post_control(self, path: str, body: bytes, headers: Dict[str, str]) -> bytes:
        resp = await self.conn.post(path, body=body, headers=headers, protocol="HTTP/1.1")
        if resp.code != 200:
            raise SessionError(f"{path} -> {resp.code} {resp.message}")
        return resp.body

    async def play_url(self, content_location: str, start_position: float = 0.0) -> None:
        assert self.conn is not None
        body = {
            "Content-Location": content_location,
            "Start-Position-Seconds": start_position,
            "uuid": self.session_id,
            "streamType": 1,
            "mediaType": "file",
            "rate": 1.0,
            "volume": 1.0,
        }
        headers = dict(PLAY_HEADERS, **{"X-Apple-Session-ID": self.session_id})
        resp = await self.conn.post(
            "/play", body=plistlib.dumps(body, fmt=plistlib.FMT_BINARY), headers=headers,
        )
        if resp.code >= 400:
            raise SessionError(f"/play -> {resp.code} {resp.message}")
        self.state = "playing"

    async def playback_info(self) -> dict:
        assert self.conn is not None
        resp = await self.conn.get(
            "/playback-info",
            headers={"X-Apple-Session-ID": self.session_id},
        )
        try:
            return plistlib.loads(resp.body) if resp.body else {}
        except Exception:  # noqa: BLE001
            return {}

    async def stop(self) -> None:
        if self.conn is None:
            return
        try:
            await self.conn.post(
                "/stop", headers={"X-Apple-Session-ID": self.session_id}
            )
        except Exception:  # noqa: BLE001
            pass
        self.conn.close()
        self.state = "stopped"
