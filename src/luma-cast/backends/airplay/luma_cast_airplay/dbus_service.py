# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""The AirPlay backend's side of org.projectluma.Cast1.Backend.

Built on the shared helper `luma_cast_backend` (package
luma-cast-backend-common), which owns the bus name, object export, typed
dictionaries, the core-only caller rule and the idle exit. This module adds
AirPlay discovery and sessions whose pairing goes through the person, never
around them:

- When a receiver shows a code, the backend emits
  `AuthRequested(id, "enter", {digits})`.
- luma-cast turns that into the session's `CodeRequested` and the Shell's
  dialog, and the answer comes back as `SubmitAuth`.
- A wrong code asks again (`retry`) up to three times, then the session ends
  with `code-rejected`.
- Pairings are kept in the keyring (`keyring.py`), so the code is asked for
  once per receiver. `ForgetEndpoint` deletes them.

The protocol code (HomeKit pair-setup and pair-verify, the ChaCha20 control
channel, `/play`) is shared with `tools/airplay_probe.py`. It runs on an
asyncio loop in a worker thread; everything that touches D-Bus is marshalled
back to the GLib main loop.

Media sessions (options `purpose` = `media`, the Beam `media` mode) run on
pyatv (`atv.py`): HAP PIN pairing or transient pair-verify, `/play` for video
URLs and AirPlay 2 / RAOP for audio URLs, with MediaControl and MediaStatus.

Showing the screen is gated with the mirror path (LUMA_CAST_AIRPLAY_MIRROR=1,
off in shipped builds): the core's H.264 is repackaged as CMAF parts of a
low-latency HLS stream served to the receiver only and played with `POST /play`
(`presenter.py`, hand-written `session.py`). There is no FairPlay anywhere.

Environment for tests only (ignored unless LUMA_CAST_AIRPLAY_TESTING=1):

- `LUMA_CAST_AIRPLAY_ENDPOINTS`: a JSON list of `{"name", "address", "port", "txt": {...}}`, used instead of mDNS.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional

_LOGGER = logging.getLogger("luma-cast-airplay")

BUS_NAME = "org.projectluma.Cast1.Backend.AirPlay"
CODE_ATTEMPTS = 3
PROMPT_TIMEOUT_S = 120

TESTING = os.environ.get("LUMA_CAST_AIRPLAY_TESTING") == "1"
# Screen sources (the /play LL-HLS presenter and type-110 mirroring) stay behind the mirror gate.
MIRROR = os.environ.get("LUMA_CAST_AIRPLAY_MIRROR") == "1"
CREDENTIAL_PREFIX = "pyatv:"


def media_kind(mime: str, caps) -> str:
    """How a media URI is played: "audio" (AirPlay 2 / RAOP) or "video" (/play)."""
    if mime.startswith("audio/") and caps.supports_audio:
        return "audio"
    return "video"


def endpoint_info(receiver) -> dict:
    """Backend-contract endpoint dictionary for one discovered receiver."""
    from .info import identifiers_for

    caps = receiver.caps
    txt = receiver.txt
    model = receiver.model or ""
    kind = "computer" if model.lower().startswith(("mac", "imac")) else "tv"
    info = {
        "protocol": "airplay",
        "name": receiver.name,
        "unique-id": (txt.get("pi") or txt.get("deviceid") or receiver.id).lower(),
        "addresses": [receiver.host],
        "model": model,
        "manufacturer": txt.get("manufacturer", "Apple" if model.lower().startswith(("appletv", "audioaccessory")) else ""),
        "kind": kind,
        "sources": ["screen", "display", "app", "media"] if MIRROR else ["media"],
        "audio": bool(caps.can_play_audio),
        # /play and AirPlay 2 audio are players seconds behind (ADR-034).
        "high-latency": True,
        "latency-class": "high",
        "identifiers": identifiers_for({}, txt),
        # AirPlay 2 TVs may ask for a code even when they advertise transient pairing.
        "may-ask-for-code": True,
    }
    deviceid = txt.get("deviceid", "")
    if len(deviceid) == 17 and deviceid.count(":") == 5:
        info["mac-addresses"] = [deviceid.lower()]
    return info


class PromptCancelled(Exception):
    pass


def _make_classes():
    """Defined lazily so unit tests of the pure helpers above never need GLib."""
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import GLib

    from luma_cast_backend.service import Backend, BackendSession, DBusError

    def on_main(callback) -> None:
        GLib.idle_add(lambda: (callback(), False)[1])

    class AirPlaySession(BackendSession):
        def __init__(self, backend, number, endpoint_id, options):
            super().__init__(backend, number, endpoint_id, options)
            self.number = number
            self.receiver_record = backend.receivers.get(endpoint_id)
            self.play_session = None
            self.prompt_future: Optional[asyncio.Future] = None
            self.prompt_id = ""
            self.prompt_count = 0
            self.task = None
            self.presenter = None
            self.media_mode = options.get("purpose") == "media"
            self.credentials_text: Optional[str] = None
            self.player = None
            self.player_kind = ""

        # -- helper hooks (GLib thread) ---------------------------------------------------

        def on_connect(self) -> None:
            if self.media_mode:
                self.task = asyncio.run_coroutine_threadsafe(self._run_media(), self.backend.aloop)
            elif not MIRROR:
                self.ended("unsupported-source", "AirPlay carries media here; showing the screen is not enabled")
            else:
                self.task = asyncio.run_coroutine_threadsafe(self._run(), self.backend.aloop)

        def on_submit_auth(self, prompt_id: str, response: Dict[str, Any]) -> None:
            future = self.prompt_future
            if future is None or prompt_id != self.prompt_id:
                raise DBusError("NotFound", "no prompt is open")
            aloop = self.backend.aloop
            if response.get("cancel"):
                aloop.call_soon_threadsafe(lambda: future.done() or future.set_exception(PromptCancelled()))
            else:
                code = str(response.get("code", ""))
                aloop.call_soon_threadsafe(lambda: future.done() or future.set_result(code))

        def on_start_stream(self, stream: Dict[str, Any], fds: List[int]) -> None:
            from .presenter import Presenter

            frame_fd = fds[0] if fds and stream.get("transport") == "fd" else -1
            for fd in fds[1:]:
                os.close(fd)
            if frame_fd < 0:
                raise DBusError("InvalidArgument", "fd transport required")
            if str(stream.get("video", {}).get("codec", "")) != "h264":
                os.close(frame_fd)
                raise DBusError("NotSupported", "AirPlay presentation carries H.264 only")
            if self.play_session is None or self.play_session.conn is None:
                os.close(frame_fd)
                raise DBusError("Failed", "not connected to the receiver")
            receiver = self.receiver_record
            self.presenter = Presenter(
                frame_fd, self.backend.aloop, self.play_session.conn.local_ip, receiver.host,
                on_ready=self._present, on_error=lambda m: self._end_from_worker("backend-failed", m),
                on_keyframe_needed=lambda: on_main(self.keyframe_requested))
            try:
                self.presenter.start()
            except Exception as error:  # noqa: BLE001
                self.presenter.stop()
                self.presenter = None
                raise DBusError("Failed", f"cannot start the presentation: {error}")
            _LOGGER.info("session %d: presenting at %s for %s", self.number, self.presenter.origin.url().split("/")[2],
                         receiver.host)

        def _present(self, url: str) -> None:
            """First CMAF part is ready (asyncio thread): point the receiver's player at it."""
            async def play():
                try:
                    await self.play_session.play_url(url)
                except Exception as error:  # noqa: BLE001
                    self._end_from_worker("backend-failed", f"/play refused: {error}")
                    return
                _LOGGER.info("session %d: receiver accepted /play", self.number)
                on_main(lambda: self.set_state("streaming"))
                asyncio.ensure_future(self._report_stats())
            asyncio.ensure_future(play())

        async def _report_stats(self) -> None:
            while self.state == "streaming" and self.presenter is not None:
                await asyncio.sleep(1)
                if self.presenter is None:
                    return
                stats = self.presenter.stats()
                on_main(lambda s=stats: self.stats({"sent-bitrate": 0, "receiver-latency-ms": 1500,
                                                    "frames-dropped": 0}) if s else None)

        # -- media (Beam media mode, pyatv) ------------------------------------------------

        def on_load_media(self, media: Dict[str, Any]) -> None:
            from urllib.parse import urlparse

            if not self.media_mode or self.state not in ("connected", "streaming"):
                raise DBusError("Unavailable", "LoadMedia is only valid for a connected media session")
            uri = str(media.get("uri", ""))
            if urlparse(uri).scheme not in ("http", "https"):
                raise DBusError("InvalidArgs", "media URIs must be http or https")
            receiver = self.receiver_record
            mime = str(media.get("mime-type") or "")
            kind = media_kind(mime, receiver.caps)
            if kind == "video" and not receiver.caps.supports_hls_video and not receiver.caps.supports_audio:
                raise DBusError("NotSupported", "this receiver plays neither video nor audio URLs")
            title = str(media.get("title") or "")
            position = float(media.get("position", 0) or 0)
            _LOGGER.info("session %d: loading %s media (%s)", self.number, kind, mime or "unknown type")
            self._close_player()
            self.set_state("connected")
            self.media_status({"state": "buffering"})
            asyncio.run_coroutine_threadsafe(self._play_media(kind, uri, title, position), self.backend.aloop)

        async def _play_media(self, kind: str, uri: str, title: str, position: float) -> None:
            from . import atv

            receiver = self.receiver_record

            def status(update: Dict[str, Any]) -> None:
                def apply():
                    if self.state == "ended" or player is not self.player:
                        return
                    if update.get("state") == "playing" and self.state == "connected":
                        self.set_state("streaming")
                    self.media_status(update)
                on_main(apply)
            if kind == "audio":
                player = atv.AudioStream(receiver.host, receiver.name, receiver.port, receiver.txt,
                                         self.credentials_text, status)
                run = player.play(uri, title, self.backend.storage)
            else:
                player = atv.MediaPlayer(receiver.host, receiver.port, receiver.txt, self.credentials_text, status)
                run = player.play(uri, position)
            self.player, self.player_kind = player, kind
            try:
                await run
                _LOGGER.info("session %d: media finished", self.number)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - a failed load keeps the session
                _LOGGER.warning("session %d: playing media failed: %s: %s", self.number, type(error).__name__, error)
            if self.player is player:
                on_main(lambda: self.state != "ended" and self.media_status({"state": "idle"}))

        def on_media_control(self, action: str, arguments: Dict[str, Any]) -> None:
            player = self.player
            if player is None:
                raise DBusError("Unavailable", "nothing is playing")
            if action == "stop":
                self._close_player()
                self.media_status({"state": "idle"})
                return
            audio = self.player_kind == "audio"
            if action == "play":
                call = player.resume() if audio else player.set_rate(1.0)
            elif action == "pause":
                call = player.pause() if audio else player.set_rate(0.0)
            elif action == "seek" and not audio:
                call = player.seek(float(arguments.get("position", 0)))
            elif action == "volume" and audio:
                call = player.set_volume(float(arguments.get("level", 0.0)))
            else:
                raise DBusError("NotSupported", f"{action} is not available for AirPlay {self.player_kind}")
            _LOGGER.info("session %d: media %s %s", self.number, action, arguments or "")
            future = asyncio.run_coroutine_threadsafe(call, self.backend.aloop)
            future.add_done_callback(lambda f: f.exception() and _LOGGER.warning(
                "session %d: %s failed: %s", self.number, action, f.exception()))

        def _close_player(self) -> None:
            player, self.player = self.player, None
            if player is not None:
                self.backend.aloop.call_soon_threadsafe(player.close)

        def on_update_stream(self, stream: Dict[str, Any]) -> None:
            if str(stream.get("video", {}).get("codec", "h264")) != "h264":
                raise DBusError("NotSupported", "AirPlay presentation carries H.264 only")
            # Size or rate changes arrive in-band as a keyframe; the packager follows them.

        def on_stop(self) -> None:
            future = self.prompt_future
            if future is not None:
                self.backend.aloop.call_soon_threadsafe(
                    lambda: future.done() or future.set_exception(PromptCancelled()))
            self.ended("", "stopped")

        def ended(self, code: str, message: str) -> None:
            if self.state == "ended":
                return
            _LOGGER.info("session %d ended (%s): %s", self.number, code or "clean", message)
            if self.task is not None and not self.task.done():
                self.backend.aloop.call_soon_threadsafe(self.task.cancel)
            self._close_player()
            presenter, self.presenter = self.presenter, None
            if presenter is not None:
                threading.Thread(target=presenter.stop, name="airplay-present-stop", daemon=True).start()
            if self.play_session is not None:
                asyncio.run_coroutine_threadsafe(self.play_session.stop(), self.backend.aloop)
            super().ended(code, message)

        # -- protocol (asyncio thread) -----------------------------------------------------

        def _end_from_worker(self, code: str, message: str) -> None:
            on_main(lambda: self.ended(code, message))

        async def _ask_for_code(self, retry: bool) -> str:
            loop = asyncio.get_running_loop()
            self.prompt_count += 1
            prompt_id = f"code-{self.prompt_count}"
            self.prompt_id = prompt_id
            self.prompt_future = loop.create_future()
            on_main(lambda: self.auth_requested(prompt_id, "enter", {"digits": 4, "retry": retry}))
            try:
                return await asyncio.wait_for(self.prompt_future, PROMPT_TIMEOUT_S)
            except asyncio.TimeoutError:
                on_main(lambda: self.auth_cancelled(prompt_id, "timeout"))
                raise
            finally:
                self.prompt_future = None
                on_main(lambda: self.set_state("connecting") if self.state == "waiting" else None)

        async def _run_media(self) -> None:
            """Pair (PIN, stored or transient) and check the receiver accepts us; media loads later."""
            from . import atv
            from .info import pairing_for
            from .features import parse_flags

            receiver = self.receiver_record
            if receiver is None:
                self._end_from_worker("no-answer", "the receiver is no longer present")
                return
            store = self.backend.credentials
            stored = store.load(self.endpoint_id) or ""
            credentials = stored[len(CREDENTIAL_PREFIX):] if stored.startswith(CREDENTIAL_PREFIX) else None
            if stored and credentials is None:
                store.forget(self.endpoint_id)  # written by the earlier hand-written pairing
            flags = parse_flags(receiver.txt.get("flags", receiver.txt.get("sf", "0x0")))
            needs_pin = pairing_for(flags) != "none"
            paired = False
            while True:
                try:
                    if credentials is None and needs_pin:
                        raise atv.NeedsPairing("the receiver asks for a code")
                    await atv.verify(receiver.host, receiver.port, receiver.txt, credentials)
                    break
                except atv.NeedsPairing as error:
                    if credentials is not None:
                        _LOGGER.info("%s: stored pairing refused (%s); asking for a new code", receiver.name, error)
                        store.forget(self.endpoint_id)
                        credentials, needs_pin = None, True
                        continue
                    if paired:
                        self._end_from_worker("backend-failed", f"the receiver refused the new pairing: {error}")
                        return
                    if not needs_pin:
                        _LOGGER.info("%s: transient pairing refused (%s); asking for a code", receiver.name, error)
                        needs_pin = True
                        continue
                    config = atv.make_config(receiver.host, receiver.name, receiver.port, receiver.txt)
                    try:
                        credentials = await atv.pair_with_pin(config, self.backend.storage, self._ask_for_code,
                                                              CODE_ATTEMPTS)
                    except PromptCancelled:
                        self._end_from_worker("", "pairing cancelled")
                        return
                    except asyncio.TimeoutError:
                        self._end_from_worker("no-answer", "no code entered or no answer from the receiver")
                        return
                    except atv.WrongCode as wrong:
                        self._end_from_worker("code-rejected", str(wrong))
                        return
                    store.save(self.endpoint_id, CREDENTIAL_PREFIX + credentials)
                    paired, needs_pin = True, False
                except (OSError, ConnectionError, asyncio.TimeoutError) as error:
                    self._end_from_worker("no-answer", f"cannot reach {receiver.host}: {error}")
                    return
                except Exception as error:  # noqa: BLE001 - every failure must end the session cleanly
                    _LOGGER.exception("session %d failed", self.number)
                    self._end_from_worker("backend-failed", f"{type(error).__name__}: {error}")
                    return
            self.credentials_text = credentials
            details = {"name": receiver.name, "render-latency-ms": 2000}
            on_main(lambda: self.state != "ended" and self.connected(details))

        async def _connect_once(self, credentials, retry: bool):
            from .session import PlaySession

            receiver = self.receiver_record
            session = PlaySession(host=receiver.host, port=receiver.port, caps=receiver.caps)
            session.credentials = credentials
            await asyncio.wait_for(session.connect(), 10)
            await session.pair(pin_prompt=lambda: self._ask_for_code(retry))
            return session

        async def _run(self) -> None:
            from .pairing import Credentials, PairingError

            if self.receiver_record is None:
                self._end_from_worker("no-answer", "the receiver is no longer present")
                return
            store = self.backend.credentials
            stored = store.load(self.endpoint_id)
            credentials = None
            if stored:
                try:
                    credentials = Credentials.from_hex(stored)
                except ValueError:
                    store.forget(self.endpoint_id)
            wrong_codes = 0
            retry = False
            while True:
                try:
                    session = await self._connect_once(credentials, retry)
                    break
                except PromptCancelled:
                    self._end_from_worker("", "pairing cancelled")
                    return
                except asyncio.TimeoutError:
                    self._end_from_worker("no-answer", "no code entered or no answer from the receiver")
                    return
                except PairingError as error:
                    if credentials is not None and error.step.startswith("pair-verify"):
                        # The receiver forgot us (reset, or removed on the TV): pair again once.
                        _LOGGER.info("%s: stored pairing refused (%s); asking for a new code",
                                     self.receiver_record.name, error)
                        store.forget(self.endpoint_id)
                        credentials = None
                        continue
                    if error.wrong_code:
                        wrong_codes += 1
                        if wrong_codes >= CODE_ATTEMPTS:
                            self._end_from_worker("code-rejected", f"{CODE_ATTEMPTS} wrong codes")
                            return
                        retry = True
                        continue
                    self._end_from_worker("backend-failed", f"pairing failed: {error}")
                    return
                except (OSError, ConnectionError) as error:
                    self._end_from_worker("no-answer", f"cannot reach {self.receiver_record.host}: {error}")
                    return
                except Exception as error:  # noqa: BLE001 - every failure must end the session cleanly
                    _LOGGER.exception("session %d failed", self.number)
                    self._end_from_worker("backend-failed", f"{type(error).__name__}: {error}")
                    return
            self.play_session = session
            if session.credentials is not None:
                store.save(self.endpoint_id, session.credentials.to_hex())
            receiver = {
                "video-codecs": ["h264"],
                "h264-profiles": ["high", "main", "constrained-baseline"],
                "h264-max-level": "4.2",
                "preferred-mode": (1920, 1080, 30.0),
                "max-framerate": 30.0,
                "min-bitrate": 1_000_000,
                "max-bitrate": 12_000_000,
                "render-latency-ms": 1500,
                "name": self.receiver_record.name,
            }

            def report():
                if self.state == "ended":
                    asyncio.run_coroutine_threadsafe(session.stop(), self.backend.aloop)
                else:
                    self.connected(receiver)
            on_main(report)

    class AirPlayBackend(Backend):
        name = "airplay"
        bus_name = BUS_NAME
        protocols = ("airplay",)
        session_class = AirPlaySession

        def __init__(self, loop, **kwargs):
            super().__init__(loop, **kwargs)
            from .keyring import CredentialStore

            self.credentials = CredentialStore()
            self.receivers: Dict[str, object] = {}
            self.discovery = None
            self.static = False
            self._storage = None
            self.aloop = asyncio.new_event_loop()
            threading.Thread(target=self.aloop.run_forever, name="airplay-protocol", daemon=True).start()
            if TESTING:
                from .discovery import receiver_from_txt

                for entry in json.loads(os.environ.get("LUMA_CAST_AIRPLAY_ENDPOINTS", "[]") or "[]"):
                    receiver = receiver_from_txt(entry["name"], entry["address"], int(entry["port"]),
                                                 entry.get("txt", {}))
                    self._found_main(receiver)
                    self.static = True

        @property
        def storage(self):
            """pyatv settings storage (in memory; pairings live in the keyring)."""
            if self._storage is None:
                from pyatv.storage.memory_storage import MemoryStorage

                self._storage = MemoryStorage()
            return self._storage

        def capabilities(self) -> Dict[str, Any]:
            return {"transports": ["fd"] if MIRROR else [], "video-codecs": ["h264"] if MIRROR else [],
                    "audio-codecs": ["pcm"], "media": True, "needs-wifi-direct": False}

        def on_probe(self, endpoint_id: str, options: Dict[str, Any], reply) -> None:
            from luma_cast_backend import netprobe

            from . import info

            receiver = self.receivers.get(endpoint_id)
            if receiver is None:
                reply({"ready": False, "reason": "unreachable"})
                return
            timeout_ms = int(options.get("timeout_ms") or options.get("timeout-ms") or 3000)
            timeout = max(0.3, timeout_ms / 1000 - 0.2)
            netprobe.probe_reply(lambda: info.probe(receiver.host, receiver.port, timeout, mirror=MIRROR), reply)

        def _found_main(self, receiver) -> None:
            self.receivers[receiver.id] = receiver
            self.set_endpoint(receiver.id, endpoint_info(receiver))

        def _lost_main(self, receiver_id: str) -> None:
            if any(s.endpoint_id == receiver_id and s.state != "ended" for s in self.sessions.values()):
                return
            self.receivers.pop(receiver_id, None)
            self.remove_endpoint(receiver_id)

        def on_start_discovery(self, options: Dict[str, Any]) -> None:
            if self.discovery is not None or self.static:
                return
            from .discovery import AirPlayDiscovery

            try:
                self.discovery = AirPlayDiscovery(lambda r: on_main(lambda: self._found_main(r)),
                                                  lambda rid: on_main(lambda: self._lost_main(rid)))
                self.discovery.start()
                self.set_available(True)
            except Exception as error:  # noqa: BLE001
                _LOGGER.warning("mDNS unavailable: %s", error)
                self.discovery = None
                self.set_available(False, "no-mdns")

        def on_stop_discovery(self) -> None:
            if self.discovery is not None:
                discovery, self.discovery = self.discovery, None
                threading.Thread(target=discovery.stop, daemon=True).start()

        def on_forget_endpoint(self, endpoint_id: str) -> None:
            self.credentials.forget(endpoint_id)

    return AirPlayBackend


def run_service() -> int:
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import GLib
    except (ImportError, ValueError) as exc:
        _LOGGER.error("GLib/Gio not available: %s", exc)
        return 1
    import signal

    backend_class = _make_classes()
    loop = GLib.MainLoop()
    backend = backend_class(loop, idle_exit=os.environ.get("LUMA_CAST_NO_IDLE_EXIT") != "1")
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (loop.quit(), False)[1])
    backend.run()
    loop.run()
    for session in list(backend.sessions.values()):
        session.on_stop()
    return 0
