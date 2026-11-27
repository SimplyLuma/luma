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

The screen is presented through the counsel-safe `/play` route
(`presenter.py`). The core's H.264 is repackaged as CMAF parts of a
low-latency HLS stream, served from this computer to the receiver only, and
the receiver's player is pointed at it with `POST /play`. There is no FairPlay
and no mirroring protocol. The package is held out of images pending counsel
either way.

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


def endpoint_info(receiver) -> dict:
    """Backend-contract endpoint dictionary for one discovered receiver."""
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
        "sources": ["screen", "display", "app"],
        "audio": bool(caps.can_play_audio),
        # /play presentation is a player about 1-2 s behind (ADR-034).
        "latency-class": "buffered",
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

        # -- helper hooks (GLib thread) ---------------------------------------------------

        def on_connect(self) -> None:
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
            self.aloop = asyncio.new_event_loop()
            threading.Thread(target=self.aloop.run_forever, name="airplay-protocol", daemon=True).start()
            if TESTING:
                from .discovery import receiver_from_txt

                for entry in json.loads(os.environ.get("LUMA_CAST_AIRPLAY_ENDPOINTS", "[]") or "[]"):
                    receiver = receiver_from_txt(entry["name"], entry["address"], int(entry["port"]),
                                                 entry.get("txt", {}))
                    self._found_main(receiver)
                    self.static = True

        def capabilities(self) -> Dict[str, Any]:
            return {"transports": ["fd"], "video-codecs": ["h264"], "audio-codecs": [], "media": False,
                    "needs-wifi-direct": False}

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
