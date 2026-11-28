# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Live MPEG-TS over HTTP for DLNA renderers, fed by the core's LCF1 frames.

The core encodes H.264 (and AAC or PCM sound) and writes LCF1 messages to a
socket (docs/architecture/luma-cast-backends.md, section 5.1). This module
muxes them into MPEG-TS with GStreamer and serves the result on a random,
unguessable URL that only the renderer's address may fetch.
"""

from __future__ import annotations

import http.server
import logging
import os
import queue
import secrets
import socket
import socketserver
import threading
import time
from typing import Callable, List, Optional

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

from luma_cast_backend import lcf1  # noqa: E402

log = logging.getLogger("luma-cast-dlna.stream")

MIME_TYPE = "video/mp2t"
# DLNA.ORG_OP=00: no seeking; FLAGS: streaming transfer mode, connection stalling, DLNA 1.5.
DLNA_FEATURES = "DLNA.ORG_OP=00;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"
CLIENT_QUEUE_CHUNKS = 2048  # 188*7-byte chunks: about 2.7 MiB, a few seconds at 8 Mbit/s
AAC_ENCODERS = ("fdkaacenc", "avenc_aac", "voaacenc", "faac")


def aac_encoder() -> Optional[str]:
    Gst.init(None)
    for name in AAC_ENCODERS:
        if Gst.ElementFactory.find(name):
            return name
    return None


def local_address_for(host: str) -> str:
    """The local address the kernel would use to reach the renderer."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        probe.connect((host, 9))
        return probe.getsockname()[0]


class _Client:
    def __init__(self, address: str):
        self.address = address
        self.queue: "queue.Queue[Optional[bytes]]" = queue.Queue(maxsize=CLIENT_QUEUE_CHUNKS)
        self.sent = 0
        self.overflows = 0
        self.connected_at = time.monotonic()


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "LumaCast/0.1"
    sys_version = ""

    def log_message(self, fmt, *args):  # noqa: D401 - route through logging
        log.debug("http %s: " + fmt, self.client_address[0], *args)

    def _stream(self) -> Optional["TsStream"]:
        stream: TsStream = self.server.stream  # type: ignore[attr-defined]
        if self.path.split("?", 1)[0] != stream.path:
            log.warning("refusing %s %s from %s: unknown path", self.command, self.path[:80], self.client_address[0])
            self.send_error(404)
            return None
        if self.client_address[0] not in stream.allowed_hosts:
            log.warning("refusing %s from %s: only the renderer %s may fetch the stream",
                        self.command, self.client_address[0], ", ".join(sorted(stream.allowed_hosts)))
            self.send_error(403)
            return None
        return stream

    def _headers(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", MIME_TYPE)
        self.send_header("transferMode.dlna.org", "Streaming")
        self.send_header("contentFeatures.dlna.org", DLNA_FEATURES)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_HEAD(self):  # noqa: N802
        stream = self._stream()
        if stream:
            log.info("renderer %s asked for the stream headers", self.client_address[0])
            self._headers()

    def do_GET(self):  # noqa: N802
        stream = self._stream()
        if not stream:
            return
        self._headers()
        client = stream.add_client(self.client_address[0])
        self.close_connection = True
        try:
            while not stream.closed:
                try:
                    chunk = client.queue.get(timeout=1.0)
                except queue.Empty:
                    continue
                if chunk is None:
                    break
                self.wfile.write(chunk)
                client.sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError) as error:
            log.info("renderer %s stopped reading: %s", client.address, error)
        finally:
            stream.remove_client(client)


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    stream: "TsStream"


class TsStream:
    """One live MPEG-TS stream for one renderer."""

    def __init__(self, fd: int, video: dict, audio: Optional[dict], renderer_host: str, *,
                 on_first_request: Callable[[], None],
                 on_keyframe_needed: Callable[[], None],
                 on_error: Callable[[str], None],
                 on_end_of_stream: Callable[[], None]):
        Gst.init(None)
        self.fd = fd
        self.video = video
        self.audio = audio
        self.renderer_host = renderer_host
        self.allowed_hosts = {renderer_host}
        self.on_first_request = on_first_request
        self.on_keyframe_needed = on_keyframe_needed
        self.on_error = on_error
        self.on_end_of_stream = on_end_of_stream
        self.path = f"/luma-cast/{secrets.token_urlsafe(18)}.ts"
        self.closed = False
        self.clients: List[_Client] = []
        self.requests = 0
        self.bytes_muxed = 0
        self.frames_in = 0
        self.frames_dropped = 0
        self._lock = threading.Lock()
        self._base_pts: Optional[int] = None
        self._have_keyframe = False
        self._pipeline: Optional[Gst.Pipeline] = None
        self._server: Optional[_Server] = None
        self._bind_host = local_address_for(renderer_host)
        if self._bind_host in ("127.0.0.1", "::1"):
            self.allowed_hosts.add(self._bind_host)

    # -- setup ------------------------------------------------------------------------------------

    @property
    def url(self) -> str:
        assert self._server is not None
        host = f"[{self._bind_host}]" if ":" in self._bind_host else self._bind_host
        return f"http://{host}:{self._server.server_address[1]}{self.path}"

    def start(self) -> None:
        self._build_pipeline()
        server_class = type("_Server6", (_Server,), {"address_family": socket.AF_INET6}) \
            if ":" in self._bind_host else _Server
        self._server = server_class((self._bind_host, 0), _Handler)
        self._server.stream = self
        threading.Thread(target=self._server.serve_forever, name="dlna-http", daemon=True).start()
        threading.Thread(target=self._read_loop, name="dlna-lcf1", daemon=True).start()
        log.info("serving the stream on %s for %s", self.url.replace(self.path, "/luma-cast/…"), self.renderer_host)

    def _audio_branch(self) -> str:
        if not self.audio:
            return ""
        codec = str(self.audio.get("codec", ""))
        rate = int(self.audio.get("rate", 48000))
        channels = int(self.audio.get("channels", 2))
        if codec == "aac":
            codec_data = bytes(self.audio.get("codec-data") or b"")
            caps = f"audio/mpeg,mpegversion=4,stream-format=raw,rate={rate},channels={channels}"
            if codec_data:
                caps += f",codec_data=(buffer){codec_data.hex()}"
            else:
                caps = f"audio/mpeg,mpegversion=4,stream-format=adts,rate={rate},channels={channels}"
            return (f' appsrc name=a is-live=true format=time caps="{caps}" ! aacparse ! '
                    "queue max-size-buffers=0 max-size-bytes=0 max-size-time=2000000000 ! mux.")
        if codec == "pcm":
            encoder = aac_encoder()
            if encoder is None:
                log.warning("no AAC encoder is installed; the renderer gets no sound")
                return ""
            caps = f"audio/x-raw,format=S16LE,layout=interleaved,rate={rate},channels={channels}"
            return (f' appsrc name=a is-live=true format=time caps="{caps}" ! audioconvert ! audioresample ! '
                    f"{encoder} ! aacparse ! queue max-size-buffers=0 max-size-bytes=0 max-size-time=2000000000 ! mux.")
        log.warning("DLNA renderers take AAC sound; ignoring %s", codec)
        return ""

    def _build_pipeline(self) -> None:
        description = (
            "appsrc name=v is-live=true format=time "
            'caps="video/x-h264,stream-format=byte-stream,alignment=au" ! '
            "h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au ! "
            "queue max-size-buffers=0 max-size-bytes=0 max-size-time=2000000000 ! "
            "mpegtsmux name=mux alignment=7 ! "
            "appsink name=out emit-signals=true sync=false max-buffers=0 drop=false"
            + self._audio_branch())
        self._pipeline = Gst.parse_launch(description)
        self._video_src = self._pipeline.get_by_name("v")
        self._audio_src = self._pipeline.get_by_name("a")
        self._pipeline.get_by_name("out").connect("new-sample", self._on_sample)
        bus = self._pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_bus_error)
        self._pipeline.set_state(Gst.State.PLAYING)

    # -- frames in -------------------------------------------------------------------------------

    def _read_loop(self) -> None:
        try:
            with lcf1.open_fd(self.fd) as source:
                for frame in lcf1.frames(source):
                    if self.closed:
                        return
                    if frame.kind == lcf1.KIND_VIDEO:
                        self._push_video(frame)
                    elif frame.kind == lcf1.KIND_AUDIO:
                        if self._audio_src is not None:
                            self._push(self._audio_src, frame)
                    elif frame.kind == lcf1.KIND_FORMAT:
                        log.info("stream format %s", frame.format())
        except (lcf1.ProtocolError, OSError, ValueError) as error:
            if not self.closed:
                GLib.idle_add(self._idle_call, self.on_error, f"the frame socket failed: {error}")
            return
        if not self.closed:
            log.info("the core ended the stream")
            GLib.idle_add(self._idle_call, self.on_end_of_stream)

    @staticmethod
    def _idle_call(function, *args):
        function(*args)
        return False

    def _push_video(self, frame: lcf1.Frame) -> None:
        self.frames_in += 1
        if not self._have_keyframe:
            if not frame.keyframe:
                self.frames_dropped += 1
                return
            self._have_keyframe = True
            log.info("first keyframe from the core")
        self._push(self._video_src, frame)

    def _push(self, src, frame: lcf1.Frame) -> None:
        if self._base_pts is None:
            self._base_pts = frame.pts
        buffer = Gst.Buffer.new_wrapped(frame.payload)
        buffer.pts = max(0, frame.pts - self._base_pts)
        buffer.dts = Gst.CLOCK_TIME_NONE
        if frame.kind == lcf1.KIND_VIDEO and not frame.keyframe:
            buffer.set_flags(Gst.BufferFlags.DELTA_UNIT)
        if frame.discontinuity:
            buffer.set_flags(Gst.BufferFlags.DISCONT)
        src.emit("push-buffer", buffer)

    # -- TS out ----------------------------------------------------------------------------------

    def _on_sample(self, sink) -> Gst.FlowReturn:
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.EOS
        buffer = sample.get_buffer()
        ok, mapping = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        data = bytes(mapping.data)
        buffer.unmap(mapping)
        self.bytes_muxed += len(data)
        with self._lock:
            clients = list(self.clients)
        for client in clients:
            try:
                client.queue.put_nowait(data)
            except queue.Full:
                # The renderer fell behind: drop what it has not read and restart at a keyframe.
                client.overflows += 1
                while True:
                    try:
                        client.queue.get_nowait()
                    except queue.Empty:
                        break
                log.warning("renderer %s fell behind; dropped its backlog (%d times)", client.address, client.overflows)
                GLib.idle_add(self._idle_call, self.on_keyframe_needed)
        return Gst.FlowReturn.OK

    def _on_bus_error(self, _bus, message) -> None:
        error, debug = message.parse_error()
        log.error("stream pipeline error: %s (%s)", error.message, debug)
        if not self.closed:
            self.on_error(f"the MPEG-TS muxer failed: {error.message}")

    # -- clients --------------------------------------------------------------------------------

    def add_client(self, address: str) -> _Client:
        client = _Client(address)
        with self._lock:
            self.clients.append(client)
            self.requests += 1
            first = self.requests == 1
        log.info("renderer %s is reading the stream (request %d)", address, self.requests)
        if first:
            GLib.idle_add(self._idle_call, self.on_first_request)
        GLib.idle_add(self._idle_call, self.on_keyframe_needed)
        return client

    def remove_client(self, client: _Client) -> None:
        with self._lock:
            if client in self.clients:
                self.clients.remove(client)
        log.info("renderer %s disconnected after %.1f s, %d bytes", client.address,
                 time.monotonic() - client.connected_at, client.sent)

    @property
    def client_count(self) -> int:
        with self._lock:
            return len(self.clients)

    @property
    def bytes_sent(self) -> int:
        with self._lock:
            return sum(c.sent for c in self.clients)

    # -- teardown -------------------------------------------------------------------------------

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        with self._lock:
            clients = list(self.clients)
        for client in clients:
            try:
                client.queue.put_nowait(None)
            except queue.Full:
                pass
        # Unblock the reader without racing its close of the fd.
        try:
            dup = os.dup(self.fd)
            with socket.socket(fileno=dup) as sock:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if self._pipeline is not None:
            self._pipeline.get_bus().remove_signal_watch()
            self._pipeline.set_state(Gst.State.NULL)
        if self._server is not None:
            server = self._server
            threading.Thread(target=lambda: (server.shutdown(), server.server_close()),
                             name="dlna-http-stop", daemon=True).start()
        log.info("stream closed (%d bytes muxed, %d video frames in, %d dropped before the first keyframe)",
                 self.bytes_muxed, self.frames_in, self.frames_dropped)
