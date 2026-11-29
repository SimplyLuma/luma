# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""AirPlay media and audio through pyatv (python3-pyatv, MIT, pinned 0.18.0).

pyatv does the protocol work: HAP pair-setup with the receiver's PIN, transient
and HAP pair-verify, the encrypted control channel, AirPlay /play and AirPlay 2 /
RAOP audio. This module adds what Luma needs around it:

- an honest sender identity: pyatv's AirPlay 2 SETUP and /play bodies name an
  iPhone model and OS; `install_identity()` rewrites those keys to Luma's own
  values before anything is sent (ADR-060: never present another vendor's
  hardware identity). Protocol version strings (User-Agent, sourceVersion) stay.
- `MediaPlayer`: /play with playback status, pause/resume/seek, for one URL.
- `AudioStream`: AirPlay 2 / RAOP audio from an http(s) URL with status, pause,
  resume and volume.

Everything here runs on the backend's asyncio loop; callers marshal results back
to GLib. Nothing in this module talks to D-Bus.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import plistlib
import socket
from typing import Any, Awaitable, Callable, Dict, Optional

_LOGGER = logging.getLogger("luma-cast-airplay")

POLL_S = 1.0
# /playback-info answers without a duration this many times after start: nothing is playing.
START_POLLS = 8


class NeedsPairing(Exception):
    """pair-verify failed: the receiver wants a (new) PIN pairing."""


class WrongCode(Exception):
    pass


def _os_version() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VERSION_ID="):
                    return line.split("=", 1)[1].strip().strip('"') or "0"
    except OSError:
        pass
    return "0"


def sender_device_id() -> str:
    """A stable, locally administered address naming this computer to receivers.

    Derived from /etc/machine-id with an application key, as machine-id(5) asks;
    never a real or vendor MAC address.
    """
    try:
        with open("/etc/machine-id", "rb") as handle:
            seed = handle.read().strip()
    except OSError:
        seed = socket.gethostname().encode()
    digest = hashlib.sha256(b"luma-cast-airplay sender id\0" + seed).digest()
    return ":".join(f"{b:02X}" for b in (0x02,) + tuple(digest[:5]))


def sender_identity() -> Dict[str, str]:
    name = socket.gethostname().split(".")[0] or "Luma"
    version = _os_version()
    device_id = sender_device_id()
    return {
        "name": name, "model": "Luma", "osName": "Luma", "osVersion": version, "osBuildVersion": version,
        "deviceID": device_id, "macAddress": device_id, "SenderMACAddress": device_id,
        "clientBundleID": "org.projectluma.Beam", "clientProcName": "luma-cast-airplay",
    }


IDENTITY_KEYS = frozenset(sender_identity())


def rewrite_body(body: Any, identity: Optional[Dict[str, str]] = None) -> Any:
    """A binary-plist request body with every sender identity key set to Luma's values."""
    if not isinstance(body, (bytes, bytearray)) or not bytes(body[:8]) == b"bplist00":
        return body
    try:
        data = plistlib.loads(bytes(body))
    except Exception:  # noqa: BLE001 - not ours to judge; send unchanged
        return body
    if not isinstance(data, dict) or not IDENTITY_KEYS & set(data):
        return body
    identity = identity or sender_identity()
    for key in IDENTITY_KEYS & set(data):
        data[key] = identity[key]
    return plistlib.dumps(data, fmt=plistlib.FMT_BINARY)


def install_identity() -> None:
    """Route every pyatv HTTP/RTSP request body through rewrite_body() (idempotent)."""
    from pyatv.support import http

    current = http.HttpConnection.send_and_receive
    if getattr(current, "_luma_identity", False):
        return

    async def send_and_receive(self, method, uri, protocol="HTTP/1.1", user_agent=http.USER_AGENT,
                               content_type=None, headers=None, body=None, allow_error=False, timeout=10):
        return await current(self, method, uri, protocol, user_agent, content_type, headers,
                             rewrite_body(body), allow_error, timeout)
    send_and_receive._luma_identity = True
    http.HttpConnection.send_and_receive = send_and_receive


async def apply_settings(storage, config) -> None:
    from pyatv.settings import MrpTunnel

    identity = sender_identity()
    settings = await storage.get_settings(config)
    settings.info.name = identity["name"]
    settings.info.model = identity["model"]
    settings.info.os_name = identity["osName"]
    settings.info.os_version = identity["osVersion"]
    settings.info.os_build = identity["osBuildVersion"]
    settings.info.mac = identity["deviceID"]
    settings.info.device_id = identity["deviceID"]
    # The MRP tunnel is Apple TV remote control; Beam media does not need it.
    settings.protocols.airplay.mrp_tunnel = MrpTunnel.Disable


def make_config(host: str, name: str, port: int, txt: Dict[str, str], credentials: Optional[str] = None,
                protocol=None):
    from pyatv import conf
    from pyatv.const import Protocol

    config = conf.AppleTV(ipaddress.ip_address(host), name)
    identifier = txt.get("deviceid") or txt.get("pi") or name
    config.add_service(conf.ManualService(identifier, protocol or Protocol.AirPlay, port, dict(txt),
                                          credentials=credentials))
    return config


def _service(host: str, port: int, txt: Dict[str, str], credentials: Optional[str]):
    return make_config(host, "receiver", port, txt, credentials).main_service()


async def verify(host: str, port: int, txt: Dict[str, str], credentials: Optional[str], timeout: float = 10) -> None:
    """Pair-verify (stored HAP credentials, or transient when none) on a fresh connection, then close it."""
    from pyatv import exceptions
    from pyatv.protocols.airplay.auth import extract_credentials, verify_connection
    from pyatv.support.http import http_connect

    install_identity()
    connection = await asyncio.wait_for(http_connect(host, port), timeout)
    try:
        await asyncio.wait_for(verify_connection(extract_credentials(_service(host, port, txt, credentials)),
                                                 connection), timeout)
    except (exceptions.AuthenticationError, exceptions.PairingError, exceptions.HttpError,
            exceptions.InvalidResponseError, exceptions.ProtocolError) as error:
        raise NeedsPairing(str(error)) from error
    finally:
        connection.close()


async def pair_with_pin(config, storage, ask_code: Callable[[bool], Awaitable[str]], attempts: int) -> str:
    """HAP pair-setup: the receiver shows a PIN, ask_code(retry) returns it. Returns pyatv credentials."""
    import pyatv
    from pyatv import exceptions
    from pyatv.const import Protocol

    install_identity()
    await apply_settings(storage, config)
    handler = await pyatv.pair(config, Protocol.AirPlay, asyncio.get_running_loop(), storage=storage,
                               name=sender_identity()["name"])
    try:
        for attempt in range(attempts):
            if handler.http is not None:
                handler.http.close()
            await handler.begin()
            code = "".join(ch for ch in await ask_code(attempt > 0) if ch.isdigit())
            if not code:
                continue
            handler.pin(int(code))
            try:
                await handler.finish()
            except exceptions.PairingError as error:
                _LOGGER.info("pairing attempt %d refused: %s", attempt + 1, error)
                continue
            if handler.has_paired and handler.service.credentials:
                return str(handler.service.credentials)
        raise WrongCode(f"{attempts} wrong codes")
    finally:
        await handler.close()


def parse_playback_info(info: Dict[str, Any], started: bool) -> Dict[str, Any]:
    """/playback-info -> a luma-cast MediaStatus dictionary (seconds as int)."""
    status: Dict[str, Any] = {}
    if "duration" in info:
        rate = float(info.get("rate", 0) or 0)
        status["state"] = "playing" if rate > 0 else "paused"
        if not info.get("readyToPlay", True) or info.get("playbackBufferEmpty"):
            status["state"] = "buffering"
        status["duration"] = int(float(info.get("duration") or 0))
        status["position"] = int(float(info.get("position") or 0))
    else:
        status["state"] = "buffering" if not started else "idle"
    return status


class MediaPlayer:
    """/play of one URL, with status and transport controls on the same control channel."""

    def __init__(self, host: str, port: int, txt: Dict[str, str], credentials: Optional[str],
                 on_status: Callable[[Dict[str, Any]], None]):
        self.host, self.port, self.txt, self.credentials = host, port, txt, credentials
        self.on_status = on_status
        self.connection = None
        self.rtsp = None
        self.v2 = True
        self.task: Optional[asyncio.Future] = None

    async def play(self, url: str, position: float = 0) -> None:
        """Runs until playback ends or stop(); raises pyatv errors."""
        from pyatv.protocols.airplay.auth import extract_credentials
        from pyatv.protocols.airplay.player import AirPlayPlayer
        from pyatv.protocols.airplay.utils import AirPlayMajorVersion, get_protocol_version
        from pyatv.protocols.raop.protocols import StreamContext, airplayv1, airplayv2
        from pyatv.settings import AirPlayVersion
        from pyatv.support.http import http_connect
        from pyatv.support.rtsp import RtspSession

        install_identity()
        owner = self
        service = _service(self.host, self.port, self.txt, self.credentials)
        self.connection = await http_connect(self.host, self.port)
        self.rtsp = RtspSession(self.connection)
        context = StreamContext()
        context.credentials = extract_credentials(service)
        self.v2 = get_protocol_version(service, AirPlayVersion.Auto) != AirPlayMajorVersion.AirPlayV1
        protocol = (airplayv2.AirPlayV2 if self.v2 else airplayv1.AirPlayV1)(context, self.rtsp)

        class Player(AirPlayPlayer):
            async def _wait_for_media_to_end(self) -> None:
                await owner._watch()
        try:
            await Player(self.rtsp, protocol).play_url(url, position)
        finally:
            self.close()

    async def _watch(self) -> None:
        from pyatv import exceptions
        from pyatv.support.http import decode_bplist_from_body

        started, empty = False, 0
        while self.connection is not None:
            try:
                response = await self.connection.get("/playback-info")
            except (RuntimeError, exceptions.ConnectionLostError):
                return
            info = decode_bplist_from_body(response) if response.body else {}
            if "error" in info:
                error = info["error"]
                raise exceptions.PlaybackError(f"receiver error {error.get('code')} ({error.get('domain')})")
            if "duration" in info:
                started, empty = True, 0
            else:
                empty += 1
                if empty > (2 if started else START_POLLS):
                    return
            self.on_status(parse_playback_info(info, started))
            await asyncio.sleep(POLL_S)

    async def _command(self, uri: str) -> None:
        if self.connection is None:
            raise ConnectionError("not playing")
        if self.v2:
            await self.rtsp.exchange("POST", uri=uri)
        else:
            await self.connection.post(uri)

    async def set_rate(self, rate: float) -> None:
        await self._command(f"/rate?value={rate:.6f}")

    async def seek(self, seconds: float) -> None:
        await self._command(f"/scrub?position={max(0.0, seconds):.6f}")

    def close(self) -> None:
        connection, self.connection = self.connection, None
        if connection is not None:
            connection.close()


class AudioStream:
    """AirPlay 2 / RAOP audio from an http(s) URL through pyatv's stream_file()."""

    def __init__(self, host: str, name: str, port: int, txt: Dict[str, str], credentials: Optional[str],
                 on_status: Callable[[Dict[str, Any]], None]):
        self.host, self.name, self.port, self.txt, self.credentials = host, name, port, txt, credentials
        self.on_status = on_status
        self.atv = None

    async def _config(self, storage):
        import pyatv
        from pyatv.const import Protocol

        # The RAOP service's own TXT (codecs, encryption) comes from a unicast query to the receiver.
        try:
            found = await pyatv.scan(asyncio.get_running_loop(), hosts=[self.host], protocol={Protocol.RAOP},
                                     timeout=3, storage=storage)
        except Exception as error:  # noqa: BLE001
            _LOGGER.info("unicast RAOP scan of %s failed: %s", self.host, error)
            found = []
        for config in found:
            service = config.get_service(Protocol.RAOP)
            if service is not None:
                service.credentials = self.credentials
                return config
        return make_config(self.host, self.name, self.port, self.txt, self.credentials, Protocol.RAOP)

    async def play(self, url: str, title: str, storage) -> None:
        """Runs until the stream ends or stop()."""
        import pyatv
        from pyatv.interface import MediaMetadata

        install_identity()
        config = await self._config(storage)
        await apply_settings(storage, config)
        self.atv = await pyatv.connect(config, asyncio.get_running_loop(), storage=storage)
        watcher = asyncio.ensure_future(self._watch())
        try:
            await self.atv.stream.stream_file(url, metadata=MediaMetadata(title=title or None),
                                              override_missing_metadata=True)
        finally:
            watcher.cancel()
            self.close()

    async def _watch(self) -> None:
        from pyatv.const import DeviceState

        states = {DeviceState.Playing: "playing", DeviceState.Paused: "paused", DeviceState.Loading: "buffering",
                  DeviceState.Seeking: "buffering"}
        while self.atv is not None:
            try:
                playing = await self.atv.metadata.playing()
                status: Dict[str, Any] = {"state": states.get(playing.device_state, "idle")}
                if playing.total_time:
                    status["duration"] = int(playing.total_time)
                if playing.position is not None:
                    status["position"] = int(playing.position)
                status["volume"] = max(0.0, min(1.0, float(self.atv.audio.volume) / 100))
                self.on_status(status)
            except Exception as error:  # noqa: BLE001 - status is best effort
                _LOGGER.debug("RAOP status: %s", error)
            await asyncio.sleep(POLL_S)

    async def pause(self) -> None:
        await self.atv.remote_control.pause()

    async def resume(self) -> None:
        await self.atv.remote_control.play()

    async def set_volume(self, level: float) -> None:
        await self.atv.audio.set_volume(max(0.0, min(1.0, level)) * 100)

    def close(self) -> None:
        atv, self.atv = self.atv, None
        if atv is not None:
            atv.close()
