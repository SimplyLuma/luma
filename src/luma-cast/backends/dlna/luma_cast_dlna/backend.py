# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""The DLNA fallback backend: org.projectluma.Cast1.Backend for UPnP/DLNA media renderers.

DLNA has no screen mirroring. Luma sends a live MPEG-TS stream the renderer
plays like a video, several seconds behind, so every endpoint is marked
`high-latency` and the core ranks DLNA below every other protocol for a
device. It also plays media URLs (LoadMedia). Contract:
docs/architecture/luma-cast-backends.md.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, Optional

from gi.repository import GLib

from luma_cast_backend import netprobe
from luma_cast_backend.service import Backend, BackendSession, DBusError

from . import ssdp, stream as ts, upnp

log = logging.getLogger("luma-cast-dlna")

BUS_NAME = "org.projectluma.Cast1.Backend.DLNA"
FETCH_TIMEOUT_S = 25        # renderer accepted the URL but never fetched it
STALL_TIMEOUT_S = 15        # renderer stopped fetching while it should be playing
STREAM_POLL_S = 2
MEDIA_POLL_S = 1
SOAP_FAILURES_LOST = 3
EXPIRY_GRACE_S = 60
RENDER_LATENCY_MS = 2500    # typical renderer buffering before the first picture
STREAM_SOURCES = ["screen", "extend", "display", "app", "media"]


def run_async(function: Callable[[], Any], done: Callable[[Any, Optional[BaseException]], None]) -> None:
    """Run blocking network work on a thread; deliver the result on the main loop."""
    def worker():
        try:
            result, error = function(), None
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            result, error = None, exc

        def deliver():
            done(result, error)
            return False
        GLib.idle_add(deliver)
    threading.Thread(target=worker, name="dlna-worker", daemon=True).start()


def endpoint_info(renderer: upnp.Renderer) -> Dict[str, Any]:
    streamable = renderer.video and renderer.mpeg_ts
    return {
        "protocol": "dlna",
        "name": renderer.name,
        "unique-id": renderer.endpoint_uuid,
        "addresses": [renderer.host],
        "manufacturer": renderer.manufacturer or None,
        "model": renderer.model or None,
        "kind": "tv" if renderer.video else "unknown",
        "sources": STREAM_SOURCES if streamable else ["media"],
        "audio": True,
        "busy": False,
        "wifi-direct": False,
        "high-latency": True,
        "latency-class": "high",
        "may-ask-for-code": False,
    }


def end_code_for(error: BaseException, connecting: bool) -> str:
    if isinstance(error, upnp.UpnpError):
        return "unsupported-source" if error.code in upnp.UNSUPPORTED_ERRORS else "backend-failed"
    if isinstance(error, (OSError, TimeoutError)):
        return "no-answer" if connecting else "lost-connection"
    return "backend-failed"


class DlnaSession(BackendSession):
    backend: "DlnaBackend"

    def __init__(self, backend, number, endpoint_id, options):
        super().__init__(backend, number, endpoint_id, options)
        self.renderer: Optional[upnp.Renderer] = None
        self.stream: Optional[ts.TsStream] = None
        self.media_mode = options.get("purpose") == "media"
        self._timers: Dict[str, int] = {}
        self._polling = False
        self._soap_failures = 0
        self._streaming = False
        self._playing_seen = False
        self._no_client_since: Optional[float] = None
        self._last_bytes = 0
        self._last_stats = time.monotonic()
        self._volume: Optional[float] = None

    # -- helpers -----------------------------------------------------------------------------------

    def _timer(self, name: str, seconds: float, callback: Callable[[], bool]) -> None:
        self._cancel(name)
        self._timers[name] = GLib.timeout_add(int(seconds * 1000), callback)

    def _cancel(self, name: str) -> None:
        source = self._timers.pop(name, 0)
        if source:
            GLib.source_remove(source)

    def _service(self, name: str) -> upnp.Service:
        if self.renderer is None or name not in self.renderer.services:
            raise DBusError("NotSupported", f"the renderer has no {name} service")
        return self.renderer.services[name]

    def _label(self) -> str:
        return f"session {self.endpoint_id} ({self.renderer.name if self.renderer else '?'})"

    # -- connect ----------------------------------------------------------------------------------

    def on_connect(self) -> None:
        location = self.backend.locations.get(self.endpoint_id)
        if not location:
            self.ended("no-answer", "the renderer's description URL is unknown")
            return
        log.info("session %s: connecting (%s) to %s", self.endpoint_id, "media" if self.media_mode else "stream",
                 location)
        run_async(lambda: upnp.describe(location), self._described)

    def _described(self, renderer: Optional[upnp.Renderer], error: Optional[BaseException]) -> None:
        if self.state == "ended":
            return
        if error is not None or renderer is None:
            self.ended(end_code_for(error, True) if error else "no-answer",
                       f"the renderer did not answer: {error}")
            return
        if not renderer.is_renderer:
            self.ended("unsupported-source", "the device is not a media renderer with AVTransport")
            return
        if not self.media_mode and not (renderer.video and renderer.mpeg_ts):
            self.ended("unsupported-source", "the renderer does not list MPEG-TS video, so it cannot show a screen")
            return
        self.renderer = renderer
        audio_codecs = ["aac"] + (["pcm"] if ts.aac_encoder() else [])
        receiver: Dict[str, Any] = {"name": renderer.name, "render-latency-ms": RENDER_LATENCY_MS}
        if not self.media_mode:
            receiver.update({
                "video-codecs": ["h264"],
                "h264-profiles": ["constrained-baseline", "main", "high"],
                "h264-max-level": "4.1",
                "modes": [(1920, 1080, 30.0), (1280, 720, 30.0)],
                "preferred-mode": (1920, 1080, 30.0),
                "max-framerate": 30.0,
                "min-bitrate": 1_000_000,
                "max-bitrate": 8_000_000,
                "audio-codecs": audio_codecs,
                "audio-rates": [48000],
                "audio-channels": 2,
            })
        log.info("%s: connected; formats %s", self._label(),
                 ", ".join(renderer.sink_protocols[:8]) or "not listed")
        self.connected(receiver)

    # -- screen stream ------------------------------------------------------------------------------

    def on_start_stream(self, stream: Dict[str, Any], fds) -> None:
        if self.media_mode or self.renderer is None:
            raise DBusError("Unavailable", "StartStream is only valid for a connected stream session")
        if self.stream is not None:
            raise DBusError("Unavailable", "StartStream was already called")
        if stream.get("transport") != "fd" or "fd" not in stream:
            raise DBusError("NotSupported", "the DLNA backend takes the fd transport")
        video = dict(stream.get("video") or {})
        if video.get("codec") != "h264":
            raise DBusError("NotSupported", f"DLNA streams carry H.264, not {video.get('codec')}")
        audio = stream.get("audio") if self.options.get("want-audio", True) else None
        self.stream = ts.TsStream(int(stream["fd"]), video, dict(audio) if audio else None, self.renderer.host,
                                  on_first_request=self._first_request,
                                  on_keyframe_needed=self.keyframe_requested,
                                  on_error=lambda message: self.ended("backend-failed", message),
                                  on_end_of_stream=lambda: None)
        self.stream.start()
        title = str(self.options.get("sender-name") or "Luma") + " screen"
        didl = upnp.didl_lite(self.stream.url, ts.MIME_TYPE, title, "object.item.videoItem.videoBroadcast",
                              ts.DLNA_FEATURES)
        url = self.stream.url
        avt = self._service("AVTransport")
        log.info("%s: asking the renderer to play the live stream (%sx%s)", self._label(),
                 video.get("width"), video.get("height"))

        def play():
            try:
                upnp.soap(avt, "Stop", [("InstanceID", 0)])
            except (upnp.UpnpError, OSError):
                pass  # nothing was playing
            upnp.soap(avt, "SetAVTransportURI", [("InstanceID", 0), ("CurrentURI", url),
                                                 ("CurrentURIMetaData", didl)])
            upnp.soap(avt, "Play", [("InstanceID", 0), ("Speed", "1")])
        run_async(play, self._play_started)
        self._timer("fetch", FETCH_TIMEOUT_S, self._fetch_timeout)
        self._timer("stats", 1, self._stats_tick)

    def _play_started(self, _result, error: Optional[BaseException]) -> None:
        if self.state == "ended":
            return
        if error is not None:
            self.ended(end_code_for(error, not self._streaming), f"the renderer refused the stream: {error}")
            return
        log.info("%s: the renderer accepted Play", self._label())
        self._timer("poll", STREAM_POLL_S, self._poll)

    def _first_request(self) -> None:
        if self.state == "ended":
            return
        self._cancel("fetch")
        self._streaming = True
        log.info("%s: the renderer is fetching the stream", self._label())
        self.set_state("streaming")

    def _fetch_timeout(self) -> bool:
        self._timers.pop("fetch", None)
        self.ended("no-answer", f"the renderer accepted the stream but did not fetch it within {FETCH_TIMEOUT_S} s")
        return False

    def _stats_tick(self) -> bool:
        if self.stream is None or self.state == "ended":
            return False
        now = time.monotonic()
        muxed = self.stream.bytes_muxed
        bps = int((muxed - self._last_bytes) * 8 / max(now - self._last_stats, 0.001))
        self._last_bytes, self._last_stats = muxed, now
        if self._streaming:
            self.stats({"sent-bitrate": bps, "receiver-latency-ms": RENDER_LATENCY_MS,
                        "frames-dropped": int(self.stream.frames_dropped)})
            if self.stream.client_count == 0:
                self._no_client_since = self._no_client_since or now
                if now - self._no_client_since > STALL_TIMEOUT_S:
                    self.ended("lost-connection", "the renderer stopped fetching the stream")
                    return False
            else:
                self._no_client_since = None
        return True

    def _poll(self) -> bool:
        self._timers.pop("poll", None)
        if self.state == "ended" or self.renderer is None:
            return False
        if self._polling:
            self._timer("poll", STREAM_POLL_S, self._poll)
            return False
        self._polling = True
        avt = self._service("AVTransport")
        want_position = self.media_mode

        def query():
            info = upnp.soap(avt, "GetTransportInfo", [("InstanceID", 0)], timeout=4)
            if want_position:
                info.update(upnp.soap(avt, "GetPositionInfo", [("InstanceID", 0)], timeout=4))
            return info
        run_async(query, self._polled)
        return False

    def _polled(self, info: Optional[Dict[str, str]], error: Optional[BaseException]) -> None:
        self._polling = False
        if self.state == "ended":
            return
        if error is not None or info is None:
            self._soap_failures += 1
            log.info("%s: status query failed (%d): %s", self._label(), self._soap_failures, error)
            if self._soap_failures >= SOAP_FAILURES_LOST:
                self.ended("lost-connection", f"the renderer stopped answering: {error}")
                return
        else:
            self._soap_failures = 0
            state = info.get("CurrentTransportState", "")
            if self.media_mode:
                self._report_media(info)
            else:
                if state in ("PLAYING", "TRANSITIONING"):
                    self._playing_seen = True
                elif self._playing_seen and state in ("STOPPED", "NO_MEDIA_PRESENT") and \
                        (self.stream is None or self.stream.client_count == 0):
                    log.info("%s: the renderer stopped on its own (%s)", self._label(), state)
                    self.ended("", "the renderer stopped playing")
                    return
        self._timer("poll", MEDIA_POLL_S if self.media_mode else STREAM_POLL_S, self._poll)

    def update_stream_format(self, stream: Dict[str, Any]) -> None:
        log.info("%s: format change %s; H.264 parameters travel in-band", self._label(), stream.get("video"))
        self.keyframe_requested()

    def on_update_stream(self, stream: Dict[str, Any]) -> None:
        self.update_stream_format(stream)

    # -- media --------------------------------------------------------------------------------------

    def on_load_media(self, media: Dict[str, Any]) -> None:
        if not self.media_mode or self.renderer is None:
            raise DBusError("Unavailable", "LoadMedia is only valid for a connected media session")
        uri = str(media.get("uri", ""))
        if urllib.parse.urlparse(uri).scheme not in ("http", "https"):
            raise DBusError("InvalidArgs", "media URIs must be http or https")
        mime = str(media.get("mime-type") or "video/mp4")
        title = str(media.get("title") or "Luma")
        position = int(media.get("position", 0) or 0)
        autoplay = bool(media.get("autoplay", True))
        avt = self._service("AVTransport")
        didl = upnp.didl_lite(uri, mime, title, upnp.upnp_class_for(mime))
        log.info("%s: loading %s (%s)", self._label(), mime, title)

        def load():
            upnp.soap(avt, "SetAVTransportURI", [("InstanceID", 0), ("CurrentURI", uri),
                                                 ("CurrentURIMetaData", didl)])
            if autoplay:
                upnp.soap(avt, "Play", [("InstanceID", 0), ("Speed", "1")])
            if position > 0:
                upnp.soap(avt, "Seek", [("InstanceID", 0), ("Unit", "REL_TIME"),
                                        ("Target", upnp.format_time(position))])
        self.set_state("connected")
        self.media_status({"state": "buffering"})
        run_async(load, self._media_loaded)

    def _media_loaded(self, _result, error: Optional[BaseException]) -> None:
        if self.state == "ended":
            return
        if error is not None:
            code = end_code_for(error, False)
            if code == "unsupported-source":
                self.ended(code, f"the renderer cannot play this media: {error}")
                return
            log.warning("%s: loading media failed: %s", self._label(), error)
            self.media_status({"state": "idle"})
            return
        self.set_state("streaming")
        self._timer("poll", MEDIA_POLL_S, self._poll)

    def _report_media(self, info: Dict[str, str]) -> None:
        state = {"PLAYING": "playing", "PAUSED_PLAYBACK": "paused", "TRANSITIONING": "buffering"}.get(
            info.get("CurrentTransportState", ""), "idle")
        status: Dict[str, Any] = {"state": state}
        position = upnp.parse_time(info.get("RelTime", ""))
        duration = upnp.parse_time(info.get("TrackDuration", ""))
        if position is not None:
            status["position"] = position
        if duration is not None:
            status["duration"] = duration
        if self._volume is not None:
            status["volume"] = self._volume
        self.media_status(status)

    def on_media_control(self, action: str, arguments: Dict[str, Any]) -> None:
        if self.renderer is None:
            raise DBusError("Unavailable", "not connected")
        avt = self._service("AVTransport")
        if action == "play":
            call = lambda: upnp.soap(avt, "Play", [("InstanceID", 0), ("Speed", "1")])  # noqa: E731
        elif action == "pause":
            call = lambda: upnp.soap(avt, "Pause", [("InstanceID", 0)])  # noqa: E731
        elif action == "stop":
            call = lambda: upnp.soap(avt, "Stop", [("InstanceID", 0)])  # noqa: E731
        elif action == "seek":
            target = upnp.format_time(int(arguments.get("position", 0)))
            call = lambda: upnp.soap(avt, "Seek", [("InstanceID", 0), ("Unit", "REL_TIME"),  # noqa: E731
                                                   ("Target", target)])
        elif action == "volume":
            level = max(0.0, min(1.0, float(arguments.get("level", 0.0))))
            rc = self._service("RenderingControl")
            self._volume = level
            call = lambda: upnp.soap(rc, "SetVolume", [("InstanceID", 0), ("Channel", "Master"),  # noqa: E731
                                                       ("DesiredVolume", int(round(level * 100)))])
        else:
            raise DBusError("NotSupported", f"unknown media action {action}")
        log.info("%s: media %s %s", self._label(), action, arguments or "")
        run_async(call, lambda _r, e: e and log.warning("%s: %s failed: %s", self._label(), action, e))

    # -- end ----------------------------------------------------------------------------------------

    def on_submit_auth(self, prompt_id: str, response: Dict[str, Any]) -> None:
        raise DBusError("NotFound", "DLNA renderers never ask for a code")

    def on_stop(self) -> None:
        avt = self.renderer.services.get("AVTransport") if self.renderer else None
        if avt is not None:
            run_async(lambda: upnp.soap(avt, "Stop", [("InstanceID", 0)], timeout=3),
                      lambda _r, e: e and log.info("%s: Stop on the renderer failed: %s", self._label(), e))
        self.ended("", "")

    def ended(self, code: str, message: str) -> None:
        if self.state == "ended":
            return
        for name in list(self._timers):
            self._cancel(name)
        if self.stream is not None:
            self.stream.close()
        if code:
            log.warning("%s: ended with %s: %s", self._label(), code, message)
        else:
            log.info("%s: ended%s", self._label(), f": {message}" if message else "")
        super().ended(code, message)


class DlnaBackend(Backend):
    name = "dlna"
    bus_name = BUS_NAME
    protocols = ("dlna",)
    session_class = DlnaSession

    def __init__(self, loop: GLib.MainLoop, **kwargs):
        super().__init__(loop, **kwargs)
        self.locations: Dict[str, str] = {}
        self._expiry: Dict[str, float] = {}
        self._pending: set[str] = set()
        self._static = [s for s in os.environ.get("LUMA_CAST_DLNA_STATIC_LOCATIONS", "").split(";") if s]
        self._ssdp_enabled = os.environ.get("LUMA_CAST_DLNA_NO_SSDP") != "1"
        self.browser = ssdp.Browser(self._on_alive, self._on_byebye)
        GLib.timeout_add_seconds(30, self._expire)

    def capabilities(self) -> Dict[str, Any]:
        return {
            "transports": ["fd"],
            "video-codecs": ["h264"],
            "audio-codecs": ["aac"] + (["pcm"] if ts.aac_encoder() else []),
            "media": True,
            "needs-wifi-direct": False,
        }

    def on_start_discovery(self, options: Dict[str, Any]) -> None:
        if self._ssdp_enabled:
            try:
                self.browser.start(bool(options.get("active", True)))
            except OSError as error:
                log.warning("SSDP discovery could not start: %s", error)
                self.set_available(False, "no-network")
        for location in self._static:
            self._on_alive("", location, 0, None)

    def on_stop_discovery(self) -> None:
        self.browser.stop()

    def _in_session(self, endpoint_id: str) -> bool:
        return any(s.endpoint_id == endpoint_id and s.state != "ended" for s in self.sessions.values())

    def _on_alive(self, uuid: str, location: str, max_age: int, sender: Optional[str]) -> None:
        parsed = urllib.parse.urlparse(location)
        if sender is not None and (parsed.hostname or "").lower() != sender.lower():
            log.warning("ignoring a renderer announcement from %s pointing at %s", sender, parsed.hostname)
            return
        expires = time.monotonic() + max_age + EXPIRY_GRACE_S if max_age else float("inf")
        endpoint_id = f"dlna:{uuid}" if uuid else None
        if endpoint_id and self.locations.get(endpoint_id) == location:
            self._expiry[endpoint_id] = expires
            return
        if location in self._pending:
            return
        self._pending.add(location)
        run_async(lambda: upnp.describe(location), lambda r, e: self._described(location, expires, r, e))

    def _described(self, location: str, expires: float, renderer: Optional[upnp.Renderer],
                   error: Optional[BaseException]) -> None:
        self._pending.discard(location)
        if error is not None or renderer is None:
            log.info("could not read the description at %s: %s", location, error)
            return
        if not renderer.is_renderer:
            log.debug("%s at %s is not a media renderer", renderer.name, location)
            return
        endpoint_id = f"dlna:{renderer.endpoint_uuid}"
        new = endpoint_id not in self.endpoints
        self.locations[endpoint_id] = location
        self._expiry[endpoint_id] = expires
        info = endpoint_info(renderer)
        self.set_endpoint(endpoint_id, info)
        if new:
            log.info("renderer %s: %s (%s %s) at %s, sources %s", endpoint_id, renderer.name,
                     renderer.manufacturer, renderer.model, renderer.host, ",".join(info["sources"]))

    def _on_byebye(self, uuid: str) -> None:
        endpoint_id = f"dlna:{uuid}"
        if endpoint_id in self.endpoints and not self._in_session(endpoint_id):
            self._forget_presence(endpoint_id)

    def _forget_presence(self, endpoint_id: str) -> None:
        self._expiry.pop(endpoint_id, None)
        self.locations.pop(endpoint_id, None)
        self.remove_endpoint(endpoint_id)
        log.info("renderer %s is gone", endpoint_id)

    def _expire(self) -> bool:
        now = time.monotonic()
        for endpoint_id, deadline in list(self._expiry.items()):
            if deadline < now and not self._in_session(endpoint_id):
                self._forget_presence(endpoint_id)
        return True

    def on_probe(self, endpoint_id: str, options: Dict[str, Any], reply) -> None:
        location = self.locations.get(endpoint_id)
        if not location:
            reply({"ready": False, "reason": "unreachable"})
            return
        timeout_ms = int(options.get("timeout_ms") or options.get("timeout-ms") or 3000)
        timeout = max(0.3, timeout_ms / 1000 - 0.2) / 2

        def query():
            try:
                return upnp.probe_from_renderer(upnp.describe(location, timeout=timeout))
            except (upnp.UpnpError, upnp.UnsafeDocument, ET.ParseError) as error:
                return {"ready": False, "reason": "unsupported", "message": str(error)}
            except OSError:
                return {"ready": False, "reason": "unreachable"}
        netprobe.probe_reply(query, reply)

    def on_forget_endpoint(self, endpoint_id: str) -> None:
        # DLNA stores no pairing; nothing to delete.
        log.info("forget %s: nothing stored", endpoint_id)
