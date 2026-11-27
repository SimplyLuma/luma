# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Present Luma Cast's encoded screen on an AirPlay receiver through /play (LL-HLS).

This is the counsel-safe presentation path of docs/research/airplay-sender.md:
no FairPlay, no mirroring protocol. The core already captured and encoded the
screen (H.264, LCF1 on a socket). This module:

1. repackages that H.264 as CMAF: GStreamer ``h264parse ! mp4mux`` in
   fragmented (DASH) mode, split at top-level MP4 boxes into an init segment
   (``ftyp``+``moov``) and parts (``moof``+``mdat``);
2. keeps a rolling low-latency HLS window of those parts (``hls.LLHLSOrigin``);
3. serves it over HTTP on the laptop's address toward the receiver, under an
   unguessable path, answering only the receiver's own address.

The receiver's player fetches the playlist after ``POST /play``. Expect about
1–2 s behind the laptop: this is the ``buffered`` latency class, and the UI
says "higher delay".
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
import struct
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit, parse_qs

from . import hls

_LOGGER = logging.getLogger("luma-cast-airplay.presenter")

FRAGMENT_MS = 330
MAX_PAYLOAD = 16 * 1024 * 1024
LCF1_HEADER = struct.Struct("<4sBBHqqII")
KIND_VIDEO, KIND_AUDIO, KIND_FORMAT, KIND_END = 1, 2, 3, 4
FLAG_KEYFRAME = 1


# -- MP4 boxes -----------------------------------------------------------------------------

class BoxSplitter:
    """Incrementally splits a byte stream into complete top-level ISO BMFF boxes."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> List[Tuple[str, bytes]]:
        self._buffer += data
        boxes = []
        while len(self._buffer) >= 8:
            size, kind = struct.unpack_from(">I4s", self._buffer)
            header = 8
            if size == 1:
                if len(self._buffer) < 16:
                    break
                size = struct.unpack_from(">Q", self._buffer, 8)[0]
                header = 16
            if size < header:
                raise ValueError(f"invalid MP4 box size {size} for {kind!r}")
            if len(self._buffer) < size:
                break
            boxes.append((kind.decode("latin-1"), bytes(self._buffer[:size])))
            del self._buffer[:size]
        return boxes


def _children(payload: bytes, offset: int = 0):
    while offset + 8 <= len(payload):
        size, kind = struct.unpack_from(">I4s", payload, offset)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", payload, offset + 8)[0]
            header = 16
        if size < header or offset + size > len(payload):
            return
        yield kind.decode("latin-1"), payload[offset + header:offset + size]
        offset += size


def _find(payload: bytes, *path: str) -> Optional[bytes]:
    for name in path:
        found = None
        for kind, body in _children(payload):
            if kind == name:
                found = body
                break
        if found is None:
            return None
        payload = found
    return payload


def moov_info(moov_box: bytes) -> Dict[str, int]:
    """Video timescale and trex defaults from an init segment's moov box."""
    moov = moov_box[8:]
    info = {"timescale": 90000, "default_duration": 0, "default_flags": 0}
    for kind, trak in _children(moov):
        if kind != "trak":
            continue
        mdhd = _find(trak, "mdia", "mdhd")
        if mdhd:
            version = mdhd[0]
            info["timescale"] = struct.unpack_from(">I", mdhd, 20 if version == 1 else 12)[0] or 90000
        break
    trex = _find(moov, "mvex", "trex")
    if trex and len(trex) >= 24:
        info["default_duration"], _size, info["default_flags"] = struct.unpack_from(">III", trex, 12)
    return info


def fragment_info(moof_box: bytes, defaults: Dict[str, int]) -> Tuple[float, bool]:
    """(duration in seconds, starts with a sync sample) of one moof."""
    traf = _find(moof_box[8:], "traf")
    if traf is None:
        return FRAGMENT_MS / 1000.0, False
    default_duration = defaults.get("default_duration", 0)
    default_flags = defaults.get("default_flags", 0)
    tfhd = _find(traf, "tfhd")
    if tfhd and len(tfhd) >= 8:
        flags = int.from_bytes(tfhd[1:4], "big")
        offset = 8  # version+flags, track_ID
        if flags & 0x1:
            offset += 8
        if flags & 0x2:
            offset += 4
        if flags & 0x8:
            default_duration = struct.unpack_from(">I", tfhd, offset)[0]
            offset += 4
        if flags & 0x10:
            offset += 4
        if flags & 0x20:
            default_flags = struct.unpack_from(">I", tfhd, offset)[0]
    total = 0
    first_flags = None
    for kind, trun in _children(traf):
        if kind != "trun" or len(trun) < 8:
            continue
        flags = int.from_bytes(trun[1:4], "big")
        count = struct.unpack_from(">I", trun, 4)[0]
        offset = 8
        if flags & 0x1:
            offset += 4
        if flags & 0x4:
            if first_flags is None:
                first_flags = struct.unpack_from(">I", trun, offset)[0]
            offset += 4
        for index in range(count):
            duration = default_duration
            sample_flags = default_flags
            if flags & 0x100:
                duration = struct.unpack_from(">I", trun, offset)[0]
                offset += 4
            if flags & 0x200:
                offset += 4
            if flags & 0x400:
                sample_flags = struct.unpack_from(">I", trun, offset)[0]
                offset += 4
            if flags & 0x800:
                offset += 4
            if index == 0 and first_flags is None:
                first_flags = sample_flags
            total += duration
    timescale = defaults.get("timescale", 90000) or 90000
    seconds = total / timescale if total else FRAGMENT_MS / 1000.0
    # sample_is_non_sync_sample is bit 16 of the sample flags.
    sync = first_flags is not None and not (first_flags & 0x00010000)
    return round(seconds, 3), sync


def codecs_from_annexb(access_unit: bytes) -> Optional[str]:
    """RFC 6381 codec string (avc1.PPCCLL) from the SPS in an Annex B access unit."""
    data = access_unit
    index = 0
    while True:
        start = data.find(b"\x00\x00\x01", index)
        if start < 0 or start + 3 >= len(data):
            return None
        nal = data[start + 3:]
        if nal and nal[0] & 0x1F == 7 and len(nal) >= 4:
            return f"avc1.{nal[1]:02x}{nal[2]:02x}{nal[3]:02x}"
        index = start + 3


# -- packaging -----------------------------------------------------------------------------

class CmafPackager:
    """Turns mp4mux fragmented output into an init segment and LL-HLS parts."""

    def __init__(self, on_init: Callable[[bytes], None], on_part: Callable[[bytes, float, bool], None]) -> None:
        self.splitter = BoxSplitter()
        self.on_init = on_init
        self.on_part = on_part
        self._init = bytearray()
        self._have_init = False
        self._defaults: Dict[str, int] = {}
        self._pending_moof: Optional[bytes] = None
        self._prefix = bytearray()

    def feed(self, data: bytes) -> None:
        for kind, box in self.splitter.feed(data):
            if not self._have_init:
                if kind in ("ftyp", "moov", "free", "uuid"):
                    self._init += box
                    if kind == "moov":
                        self._defaults = moov_info(box)
                        self._have_init = True
                        self.on_init(bytes(self._init))
                continue
            if kind in ("styp", "sidx", "prft"):
                self._prefix += box
            elif kind == "moof":
                self._pending_moof = box
            elif kind == "mdat" and self._pending_moof is not None:
                duration, sync = fragment_info(self._pending_moof, self._defaults)
                self.on_part(bytes(self._prefix) + self._pending_moof + box, duration, sync)
                self._pending_moof = None
                self._prefix.clear()


class Packager:
    """LCF1 H.264 in, CMAF parts out, through GStreamer (h264parse ! mp4mux, fragmented)."""

    def __init__(self, on_init, on_part, on_error) -> None:
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        self.Gst = Gst
        self.cmaf = CmafPackager(on_init, on_part)
        self.on_error = on_error
        self.pipeline = Gst.parse_launch(
            "appsrc name=src is-live=true format=time do-timestamp=false "
            "caps=video/x-h264,stream-format=byte-stream,alignment=au ! "
            "h264parse ! video/x-h264,stream-format=avc,alignment=au ! "
            f"mp4mux name=mux fragment-duration={FRAGMENT_MS} fragment-mode=dash-or-mss ! "
            "appsink name=sink emit-signals=true sync=false max-buffers=0")
        self.src = self.pipeline.get_by_name("src")
        sink = self.pipeline.get_by_name("sink")
        sink.connect("new-sample", self._on_sample)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_bus_error)
        self.first_pts: Optional[int] = None
        self.started = False

    def start(self) -> None:
        if self.pipeline.set_state(self.Gst.State.PLAYING) == self.Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("the CMAF packaging pipeline could not start")
        self.started = True

    def push(self, payload: bytes, pts_ns: int, keyframe: bool) -> None:
        Gst = self.Gst
        if self.first_pts is None:
            if not keyframe:
                return  # fragments must start at a sync sample
            self.first_pts = pts_ns
        buffer = Gst.Buffer.new_wrapped(payload)
        buffer.pts = max(0, pts_ns - self.first_pts)
        buffer.dts = buffer.pts
        if not keyframe:
            buffer.set_flags(Gst.BufferFlags.DELTA_UNIT)
        self.src.emit("push-buffer", buffer)

    def _on_sample(self, sink):
        Gst = self.Gst
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        buffer = sample.get_buffer()
        ok, info = buffer.map(Gst.MapFlags.READ)
        if ok:
            try:
                self.cmaf.feed(bytes(info.data))
            except ValueError as error:
                self.on_error(str(error))
            finally:
                buffer.unmap(info)
        return Gst.FlowReturn.OK

    def _on_bus_error(self, _bus, message) -> None:
        error, _debug = message.parse_error()
        self.on_error(f"{message.src.get_name()}: {error.message}")

    def stop(self) -> None:
        if self.started:
            self.src.emit("end-of-stream")
        self.pipeline.get_bus().remove_signal_watch()
        self.pipeline.set_state(self.Gst.State.NULL)
        self.started = False


# -- HTTP origin ---------------------------------------------------------------------------

CONTENT_TYPES = {".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4", ".m4s": "video/iso.segment"}


class Origin:
    """Serves one LLHLSOrigin to one receiver address."""

    def __init__(self, origin: hls.LLHLSOrigin, bind_address: str, allowed_peer: str) -> None:
        self.origin = origin
        self.bind_address = bind_address
        self.allowed_peer = allowed_peer
        self.token = secrets.token_urlsafe(18)
        self.server: Optional[asyncio.base_events.Server] = None
        self.port = 0
        self.requests = 0
        self.refused = 0
        self.bytes_served = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, self.bind_address, 0)
        self.port = self.server.sockets[0].getsockname()[1]

    def url(self) -> str:
        host = f"[{self.bind_address}]" if ":" in self.bind_address else self.bind_address
        return f"http://{host}:{self.port}/{self.token}/master.m3u8"

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = (writer.get_extra_info("peername") or ("",))[0]
        try:
            while True:
                request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
                lines = request.decode("latin-1").split("\r\n")
                method, target, _version = (lines[0].split(" ") + ["", "", ""])[:3]
                keep_alive = not any(l.lower().startswith("connection:") and "close" in l.lower() for l in lines[1:])
                if peer.removeprefix("::ffff:") != self.allowed_peer.removeprefix("::ffff:"):
                    self.refused += 1
                    await self._reply(writer, 403, b"", "text/plain", False)
                    return
                self.requests += 1
                code, body, ctype = await self._resource(method, target)
                await self._reply(writer, code, body if method != "HEAD" else b"", ctype, keep_alive,
                                  length=len(body))
                if not keep_alive:
                    return
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    async def _resource(self, method: str, target: str) -> Tuple[int, bytes, str]:
        if method not in ("GET", "HEAD"):
            return 405, b"", "text/plain"
        parts = urlsplit(target)
        prefix = f"/{self.token}/"
        if not parts.path.startswith(prefix):
            return 404, b"", "text/plain"
        name = parts.path[len(prefix):]
        ctype = CONTENT_TYPES.get(os.path.splitext(name)[1], "application/octet-stream")
        if name == "master.m3u8":
            return 200, self.origin.master_playlist().encode(), ctype
        if name == "media.m3u8":
            query = parse_qs(parts.query)
            if "_HLS_msn" in query:
                # Blocking playlist reload: wait for the next part before answering.
                await self.origin.wait_for_change(3.0)
            return 200, self.origin.media_playlist().encode(), ctype
        if name == "init.mp4":
            if not self.origin.init_segment:
                return 404, b"", ctype
            self.bytes_served += len(self.origin.init_segment)
            return 200, self.origin.init_segment, ctype
        data = self.origin.part_by_uri(name) or self.origin.segment_by_uri(name)
        if data is None:
            await self.origin.wait_for_change(2.0)  # a preload hint may name a part about to exist
            data = self.origin.part_by_uri(name) or self.origin.segment_by_uri(name)
        if data is None:
            return 404, b"", ctype
        self.bytes_served += len(data)
        return 200, data, ctype

    async def _reply(self, writer, code: int, body: bytes, ctype: str, keep_alive: bool, length=None) -> None:
        reason = {200: "OK", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed"}.get(code, "OK")
        head = (f"HTTP/1.1 {code} {reason}\r\nContent-Type: {ctype}\r\n"
                f"Content-Length: {len(body) if length is None else length}\r\n"
                "Cache-Control: no-cache\r\n"
                f"Connection: {'keep-alive' if keep_alive else 'close'}\r\n\r\n")
        writer.write(head.encode("latin-1") + body)
        await writer.drain()


# -- the presenter ---------------------------------------------------------------------------

class Presenter:
    """One screen presentation: frame socket in, LL-HLS out. Asyncio parts run on ``aloop``."""

    def __init__(self, frame_fd: int, aloop: asyncio.AbstractEventLoop, bind_address: str, receiver_address: str,
                 on_ready: Callable[[str], None], on_error: Callable[[str], None],
                 on_keyframe_needed: Callable[[], None]) -> None:
        self.frame_fd = frame_fd
        self.aloop = aloop
        self.hls = hls.LLHLSOrigin()
        self.origin = Origin(self.hls, bind_address, receiver_address)
        self.on_ready = on_ready
        self.on_error = on_error
        self.on_keyframe_needed = on_keyframe_needed
        self.packager: Optional[Packager] = None
        self.reader: Optional[threading.Thread] = None
        self.stopping = threading.Event()
        self.ready_sent = False
        self.parts = 0
        self.failed = False

    def start(self) -> None:
        asyncio.run_coroutine_threadsafe(self.origin.start(), self.aloop).result(5)
        self.packager = Packager(self._init_ready, self._part_ready, self._fail)
        self.packager.start()
        self.reader = threading.Thread(target=self._read_frames, name="airplay-frames", daemon=True)
        self.reader.start()
        self.on_keyframe_needed()

    def _fail(self, message: str) -> None:
        if not self.failed and not self.stopping.is_set():
            self.failed = True
            self.on_error(message)

    def _init_ready(self, data: bytes) -> None:
        self.aloop.call_soon_threadsafe(self.hls.set_init, data)

    def _part_ready(self, data: bytes, duration: float, independent: bool) -> None:
        def add():
            if self.hls.segments and self.hls.segments[-1].complete:
                self.hls.start_segment()
            self.hls.add_part(data, duration, independent)
            self.parts += 1
            if not self.ready_sent and self.hls.init_segment:
                self.ready_sent = True
                self.on_ready(self.origin.url())
        self.aloop.call_soon_threadsafe(add)

    def _read_frames(self) -> None:
        stream = os.fdopen(self.frame_fd, "rb", buffering=0)
        codecs_set = False
        try:
            while not self.stopping.is_set():
                header = self._read_exact(stream, LCF1_HEADER.size)
                if header is None:
                    break
                magic, kind, flags, _r, pts, _capture, size, _seq = LCF1_HEADER.unpack(header)
                if magic != b"LCF1" or size > MAX_PAYLOAD:
                    self._fail("the frame stream is not LCF1")
                    break
                payload = self._read_exact(stream, size) if size else b""
                if payload is None:
                    break
                if kind == KIND_END:
                    break
                if kind != KIND_VIDEO:
                    continue
                keyframe = bool(flags & FLAG_KEYFRAME)
                if keyframe and not codecs_set:
                    codecs = codecs_from_annexb(payload)
                    if codecs:
                        self.hls.codecs = codecs
                        codecs_set = True
                self.packager.push(payload, pts, keyframe)
        except OSError as error:
            self._fail(f"frame socket: {error}")
        finally:
            stream.close()

    @staticmethod
    def _read_exact(stream, size: int) -> Optional[bytes]:
        data = bytearray()
        while len(data) < size:
            chunk = stream.read(size - len(data))
            if not chunk:
                return None
            data += chunk
        return bytes(data)

    def stats(self) -> Dict[str, int]:
        return {"parts": self.parts, "requests": self.origin.requests, "refused": self.origin.refused,
                "bytes": self.origin.bytes_served}

    def stop(self) -> None:
        self.stopping.set()
        if self.packager is not None:
            self.packager.stop()
            self.packager = None
        try:
            asyncio.run_coroutine_threadsafe(self.origin.close(), self.aloop).result(3)
        except Exception:  # noqa: BLE001 - stopping must not raise
            pass
