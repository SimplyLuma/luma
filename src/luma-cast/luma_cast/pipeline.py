# SPDX-License-Identifier: MPL-2.0
"""The GStreamer pipeline of one cast: capture, GPU composition, encoding, hand-off.

    pipewiresrc (Mutter stream) ─ glupload ─┬─ [app: glshader window layer] ─┐
    appsrc (wallpaper, app only) ─ glupload ─┼──────────────────────────────── glvideomixer ─ NV12 ─ encoder ─ appsink ─ LCF1 socket
    appsrc (curtain / placeholder) ─ glupload┘                                  │
    pipewiresrc (session sound output) ─ encoder ─ appsink ──────────────────────────────────────────────┘

Composition always runs on the GPU at the receiver's size and frame rate. The
overlay pad carries the privacy curtain and the minimized-app placeholder; it is
transparent (alpha 0) unless one is shown, and changing its alpha takes effect
on the next composed frame.
"""
from __future__ import annotations

import errno
import os
import resource
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
gi.require_version("GLib", "2.0")
from gi.repository import GLib, Gst, GstVideo

from . import compose, frames
from .encoders import AudioEncoder, VideoEncoder

Gst.init(None)

WRITE_LIMIT = 6 * 1024 * 1024


@dataclass
class Plan:
    mode: str                          # "monitor" (screen/display), "virtual" (extend), "window" (app)
    node_id: int
    width: int                         # output (receiver) size
    height: int
    framerate: int
    encoder: VideoEncoder
    bitrate: int
    source_width: int = 0              # monitor mode: captured monitor size, for letterboxing
    source_height: int = 0
    cursor: bool = True
    audio: AudioEncoder | None = None
    audio_node_name: str = ""
    audio_description: str = ""
    audio_offset_ns: int = 0
    monitor_scale: float = 1.0
    scheme: str = "light"
    app_id: str = ""
    keyframe_ms: int = 2000
    extra: dict = field(default_factory=dict)


class FrameWriter:
    """Writes LCF1 messages to the backend's socket without ever blocking the pipeline."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.sock.setblocking(False)
        self.lock = threading.Lock()
        self.pending = bytearray()
        self.sequence = {frames.KIND_VIDEO: 0, frames.KIND_AUDIO: 0, frames.KIND_FORMAT: 0, frames.KIND_END: 0}
        self.dropping_video = False
        self.closed = False
        self.bytes_sent = 0
        self.need_keyframe = None  # callback
        self._watch = 0

    def _flush_locked(self) -> None:
        while self.pending and not self.closed:
            try:
                sent = self.sock.send(self.pending)
            except BlockingIOError:
                break
            except OSError as error:
                if error.errno in (errno.EPIPE, errno.ECONNRESET, errno.ENOTCONN):
                    self.closed = True
                    self.pending.clear()
                    return
                raise
            self.bytes_sent += sent
            del self.pending[:sent]
        if self.pending and not self._watch and not self.closed:
            self._watch = GLib.io_add_watch(self.sock.fileno(), GLib.PRIORITY_HIGH, GLib.IO_OUT, self._on_writable)

    def _on_writable(self, *_args) -> bool:
        with self.lock:
            self._watch = 0
            self._flush_locked()
        return False

    def write(self, kind: int, payload: bytes, *, flags: int = 0, pts: int = 0, capture: int = 0) -> bool:
        with self.lock:
            if self.closed:
                return False
            if kind == frames.KIND_VIDEO:
                if len(self.pending) > WRITE_LIMIT:
                    self.dropping_video = True
                if self.dropping_video:
                    if not flags & frames.FLAG_KEYFRAME or len(self.pending) > WRITE_LIMIT // 2:
                        if self.need_keyframe:
                            GLib.idle_add(self.need_keyframe)
                        return False
                    self.dropping_video = False
                    flags |= frames.FLAG_DISCONTINUITY
            elif kind == frames.KIND_AUDIO and len(self.pending) > WRITE_LIMIT * 2:
                return False
            sequence = self.sequence[kind]
            self.sequence[kind] = sequence + 1
            self.pending += frames.pack(kind, payload, flags=flags, pts=pts, capture_time=capture, sequence=sequence)
            self._flush_locked()
            return True

    def write_format(self, description: dict) -> None:
        import json
        self.write(frames.KIND_FORMAT, json.dumps(description, separators=(",", ":")).encode())

    def close(self) -> None:
        with self.lock:
            if not self.closed:
                try:
                    self.sock.setblocking(True)
                    self.sock.settimeout(0.2)
                    if self.pending:
                        self.sock.sendall(self.pending)
                    self.sock.sendall(frames.pack(frames.KIND_END, b""))
                except OSError:
                    pass
            self.closed = True
            if self._watch:
                GLib.source_remove(self._watch)
                self._watch = 0
            try:
                self.sock.close()
            except OSError:
                pass


def _video_source(node_id: int, fps: int, alpha: bool) -> str:
    keepalive = 250  # a still screen still refreshes the receiver's picture
    if alpha:
        # Windows need their alpha channel: it is how client-side shadows and the
        # stream padding around a smaller window are told apart from the window.
        caps = f"video/x-raw,format={{BGRA,RGBA}},max-framerate={fps}/1"
    else:
        caps = (f"video/x-raw(memory:DMABuf),max-framerate={fps}/1;"
                f"video/x-raw,format={{BGRx,RGBx,BGRA,RGBA}},max-framerate={fps}/1")
    return (f"pipewiresrc name=videosrc path={node_id} do-timestamp=true keepalive-time={keepalive} "
            f"resend-last=true always-copy=false ! capsfilter caps=\"{caps}\" ! "
            "glupload ! glcolorconvert ! video/x-raw(memory:GLMemory),format=RGBA")


class CastPipeline:
    def __init__(self, plan: Plan, writer: FrameWriter, *, on_error, on_first_frame, on_window_bounds=None) -> None:
        self.plan = plan
        self.writer = writer
        self.on_error = on_error
        self.on_first_frame = on_first_frame
        self.on_window_bounds = on_window_bounds
        self.pipeline: Gst.Pipeline | None = None
        self.first_frame_sent = False
        self.frames_sent = 0
        self.frames_captured = 0
        self._latency = deque(maxlen=120)
        self._sent_times = deque(maxlen=240)
        self._captures = deque(maxlen=64)
        self._cpu_mark = (time.monotonic(), self._cpu_seconds())
        self._curtain = False
        self._placeholder = False
        self.content_bounds = None       # (x, y, w, h) in texture pixels
        self.texture_size = (0, 0)
        self.window_visible = True
        self.bitrate = plan.bitrate
        writer.need_keyframe = lambda: (self.force_keyframe(), False)[1]
        self._build()

    # -- construction ------------------------------------------------------------------------

    def _build(self) -> None:
        p = self.plan
        W, H, F = p.width, p.height, p.framerate
        parts = []
        mixer = (f"glvideomixerelement name=mixer background={'transparent' if p.mode == 'window' else 'black'} "
                 f"latency={int(1e9 // F)} force-live=true ! "
                 f"video/x-raw(memory:GLMemory),format=RGBA,width={W},height={H},framerate={F}/1 ! "
                 "glcolorconvert ! video/x-raw(memory:GLMemory),format=NV12 ! gldownload ! "
                 "video/x-raw,format=NV12 ! "
                 "queue name=encodequeue leaky=downstream max-size-buffers=1 max-size-bytes=0 max-size-time=0 ! "
                 f"{p.encoder.describe(W, H, F, p.bitrate, p.keyframe_ms)} ! "
                 "appsink name=videosink emit-signals=true sync=false max-buffers=16 drop=false")
        parts.append(mixer)
        if p.mode == "window":
            parts.append(f"appsrc name=background is-live=true format=time do-timestamp=true "
                         f"caps=\"video/x-raw,format=RGBA,width={W},height={H},framerate=0/1\" ! "
                         "glupload ! glcolorconvert ! mixer.sink_0")
            parts.append(_video_source(p.node_id, F, alpha=True) + " ! tee name=windowtee "
                         "windowtee. ! queue leaky=downstream max-size-buffers=2 ! "
                         "glshader name=windowshader ! "
                         f"video/x-raw(memory:GLMemory),format=RGBA,width={W},height={H} ! mixer.sink_1 "
                         "windowtee. ! queue leaky=downstream max-size-buffers=1 ! "
                         "videorate drop-only=true max-rate=3 ! gldownload ! video/x-raw,format=RGBA ! "
                         "appsink name=analysis emit-signals=true sync=false max-buffers=1 drop=true")
        else:
            parts.append(_video_source(p.node_id, F, alpha=False) +
                         " ! queue leaky=downstream max-size-buffers=2 ! mixer.sink_1")
        for index, name in ((2, "curtain"), (3, "placeholder")):
            parts.append(f"appsrc name={name} is-live=true format=time do-timestamp=true "
                         f"caps=\"video/x-raw,format=RGBA,width={W},height={H},framerate=0/1\" ! "
                         f"glupload ! glcolorconvert ! mixer.sink_{index}")
        if p.audio is not None:
            # Capture the monitor of the session's null sink (audio.CastSink). A null sink is
            # always driven by the graph, so this never waits for something to play.
            props = ("props,stream.capture.sink=true,node.dont-reconnect=true,"
                     f"node.name={p.audio_node_name}.capture,node.latency=480/48000")
            parts.append(f"pipewiresrc name=audiosrc target-object={p.audio_node_name} do-timestamp=true "
                         f"stream-properties=\"{props}\" ! "
                         "audio/x-raw,rate=48000,channels=2 ! queue max-size-time=200000000 leaky=downstream ! "
                         f"{p.audio.chain} ! appsink name=audiosink emit-signals=true sync=false max-buffers=64")
        description = " ".join(parts)
        self.description = description
        self.pipeline = Gst.parse_launch(description)
        # Use CLOCK_MONOTONIC (not PipeWire's graph clock), so capture times in LCF1
        # messages mean the same thing to every backend on this machine.
        clock = Gst.SystemClock.obtain()
        clock.set_property("clock-type", Gst.ClockType.MONOTONIC)
        self.pipeline.use_clock(clock)
        self.mixer = self.pipeline.get_by_name("mixer")
        self.encoder = self.pipeline.get_by_name("encoder")
        self.videosink = self.pipeline.get_by_name("videosink")
        self.videosink.connect("new-sample", self._on_video_sample)
        videosrc = self.pipeline.get_by_name("videosrc")
        videosrc.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self._on_capture)
        self._curtain_src = self.pipeline.get_by_name("curtain")
        self._placeholder_src = self.pipeline.get_by_name("placeholder")
        self._curtain_pad = self.mixer.get_static_pad("sink_2")
        self._placeholder_pad = self.mixer.get_static_pad("sink_3")
        for pad, zorder in ((self._curtain_pad, 20), (self._placeholder_pad, 10)):
            pad.set_property("alpha", 0.0)
            pad.set_property("zorder", zorder)
        self._source_pad = self.mixer.get_static_pad("sink_1")
        self._source_pad.set_property("zorder", 5)
        self._curtain_loaded = False
        if p.mode == "window":
            self.shader = self.pipeline.get_by_name("windowshader")
            self.shader.set_property("fragment", compose.WINDOW_SHADER)
            self._background_src = self.pipeline.get_by_name("background")
            bg_pad = self.mixer.get_static_pad("sink_0")
            bg_pad.set_property("zorder", 0)
            self.pipeline.get_by_name("analysis").connect("new-sample", self._on_analysis_sample)
            self._update_shader(initial=True)
        else:
            self._layout_source(p.source_width or p.width, p.source_height or p.height)
        audiosink = self.pipeline.get_by_name("audiosink")
        if audiosink is not None:
            audiosink.connect("new-sample", self._on_audio_sample)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_message)

    def _layout_source(self, src_w: int, src_h: int) -> None:
        from .displays import letterbox
        x, y, w, h = letterbox(src_w, src_h, self.plan.width, self.plan.height)
        for name, value in (("xpos", x), ("ypos", y), ("width", w), ("height", h)):
            self._source_pad.set_property(name, value)

    # -- lifecycle ----------------------------------------------------------------------------

    def start(self) -> None:
        p = self.plan
        self.writer.write_format(self.video_format())
        if p.audio is not None:
            self.writer.write_format({"media": "audio", "codec": p.audio.codec, "rate": 48000, "channels": 2})
        ret = self.pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            # Say which element refused and why, so the journal explains the failure.
            reason = ""
            message = self.pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR)
            if message is not None:
                error, debug = message.parse_error()
                reason = f": {message.src.get_name()}: {error.message}"
                if debug:
                    reason += f" ({debug.splitlines()[0][:200]})"
            raise RuntimeError("the cast pipeline could not start" + reason)
        self._push_transparent_overlays()
        if p.mode == "window":
            GLib.idle_add(self._push_background)

    def stop(self) -> None:
        if self.pipeline is not None:
            bus = self.pipeline.get_bus()
            bus.remove_signal_watch()
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None

    def video_format(self) -> dict:
        p = self.plan
        return {"media": "video", "codec": p.encoder.codec, "width": p.width, "height": p.height,
                "framerate": [p.framerate, 1], "bitrate": self.bitrate, "encoder": p.encoder.element,
                "profile": "constrained-baseline" if p.encoder.element == "openh264enc" else ""}

    # -- control --------------------------------------------------------------------------------

    def force_keyframe(self) -> None:
        if self.encoder is None:
            return
        event = GstVideo.video_event_new_upstream_force_key_unit(Gst.CLOCK_TIME_NONE, True, 0)
        self.encoder.get_static_pad("src").send_event(event)

    def set_bitrate(self, bits_per_second: int) -> None:
        name, divisor = self.plan.encoder.bitrate_property()
        self.bitrate = int(bits_per_second)
        try:
            self.encoder.set_property(name, max(1, self.bitrate // divisor))
        except TypeError:
            pass

    def set_curtain(self, active: bool) -> None:
        """Cover (or uncover) every frame composed from now on.

        The captured source is hidden at once, so even before the curtain image
        is ready no frame shows the screen; the curtain image fades nothing in,
        it simply sits on top.
        """
        self._curtain = active
        self._source_pad.set_property("alpha", 0.0 if active else 1.0)
        self._curtain_pad.set_property("alpha", 1.0 if (active and self._curtain_loaded) else 0.0)
        self._placeholder_pad.set_property("alpha", 0.0 if active else (1.0 if self._placeholder else 0.0))

    def load_curtain(self, rgba: bytes) -> None:
        if self.pipeline is None:
            return
        self._curtain_src.emit("push-buffer", Gst.Buffer.new_wrapped(rgba))
        self._curtain_loaded = True
        if self._curtain:
            self._curtain_pad.set_property("alpha", 1.0)

    def set_placeholder(self, visible: bool, render=None) -> None:
        if visible == self._placeholder:
            return
        self._placeholder = visible
        if visible and render is not None:
            self._placeholder_src.emit("push-buffer", Gst.Buffer.new_wrapped(render()))
        if self._curtain:
            return
        self._fade(self._placeholder_pad, 1.0 if visible else 0.0, 0.28)

    def _fade(self, pad, target: float, seconds: float) -> None:
        start_value = pad.get_property("alpha")
        started = time.monotonic()

        def step():
            if self.pipeline is None or self._curtain:
                return False
            t = min(1.0, (time.monotonic() - started) / seconds)
            eased = t * t * (3 - 2 * t)
            pad.set_property("alpha", start_value + (target - start_value) * eased)
            return t < 1.0

        GLib.timeout_add(16, step)

    def _push_transparent_overlays(self) -> None:
        empty = bytes(self.plan.width * self.plan.height * 4)
        self._curtain_src.emit("push-buffer", Gst.Buffer.new_wrapped(empty))
        self._placeholder_src.emit("push-buffer", Gst.Buffer.new_wrapped(empty))

    def _push_background(self) -> bool:
        surface = compose.render_background(self.plan.width, self.plan.height, self.plan.scheme)
        self._background_src.emit("push-buffer", Gst.Buffer.new_wrapped(compose.surface_to_rgba(surface)))
        return False

    # -- app composition ------------------------------------------------------------------------

    def _on_analysis_sample(self, sink) -> Gst.FlowReturn:
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.OK
        caps = sample.get_caps().get_structure(0)
        width, height = caps.get_value("width"), caps.get_value("height")
        buffer = sample.get_buffer()
        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            data = bytes(info.data)
            bounds = compose.content_bounds(data, width, height)
            if os.environ.get("LUMA_CAST_DEBUG_ANALYSIS") and not getattr(self, "_debugged", False):
                self._debugged = True
                alpha = data[3::4]
                print(f"luma-cast: analysis caps {sample.get_caps().to_string()} alpha0={alpha.count(0)} "
                      f"alpha255={alpha.count(255)} of {len(alpha)} bounds={bounds}", flush=True)
        finally:
            buffer.unmap(info)
        if bounds is None:
            bounds = (0, 0, width, height)
        if bounds != self.content_bounds or (width, height) != self.texture_size:
            self.content_bounds = bounds
            self.texture_size = (width, height)
            GLib.idle_add(self._update_shader)
        return Gst.FlowReturn.OK

    def _update_shader(self, initial: bool = False) -> bool:
        if self.pipeline is None and not initial:
            return False
        p = self.plan
        tex_w, tex_h = self.texture_size
        if not tex_w:
            # Until the first analysis, draw nothing (the wallpaper alone), not a stretched guess.
            self.shader.set_property("uniforms", Gst.Structure.from_string(
                compose.shader_uniforms(p.width, p.height, compose.Rect(0, 0, 1, 1), (0, 0, 1, 1), 1, 1,
                                        1.0, p.monitor_scale, p.scheme, content_alpha=0.0))[0])
            return False
        x, y, w, h = self.content_bounds
        rect, scale = compose.fit_window(w, h, p.width, p.height)
        crop = (x / tex_w, y / tex_h, w / tex_w, h / tex_h)
        uniforms = compose.shader_uniforms(p.width, p.height, rect, crop, tex_w, tex_h,
                                           scale, p.monitor_scale, p.scheme)
        self.shader.set_property("uniforms", Gst.Structure.from_string(uniforms)[0])
        self.window_rect = rect
        if self.on_window_bounds:
            self.on_window_bounds(rect, self.content_bounds)
        return False

    # -- samples -----------------------------------------------------------------------------------

    def _clock_now(self) -> int:
        clock = self.pipeline.get_clock() if self.pipeline else None
        return clock.get_time() if clock else time.monotonic_ns()

    def _on_capture(self, _pad, info) -> Gst.PadProbeReturn:
        buffer = info.get_buffer()
        if buffer is not None and buffer.pts != Gst.CLOCK_TIME_NONE:
            self.frames_captured += 1
            self._captures.append(buffer.pts)
        return Gst.PadProbeReturn.OK

    def _capture_time_for(self, pts: int) -> int:
        base = self.pipeline.get_base_time() if self.pipeline else 0
        candidates = [c for c in self._captures if c <= pts]
        source = candidates[-1] if candidates else pts
        return base + source

    def _on_video_sample(self, sink) -> Gst.FlowReturn:
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.EOS
        buffer = sample.get_buffer()
        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            payload = bytes(info.data)
        finally:
            buffer.unmap(info)
        pts = buffer.pts if buffer.pts != Gst.CLOCK_TIME_NONE else 0
        capture = self._capture_time_for(pts)
        key = not buffer.has_flags(Gst.BufferFlags.DELTA_UNIT)
        flags = frames.FLAG_KEYFRAME if key else 0
        if not self.first_frame_sent and not key:
            self.force_keyframe()
            return Gst.FlowReturn.OK
        if self.writer.write(frames.KIND_VIDEO, payload, flags=flags, pts=pts, capture=capture):
            now = self._clock_now()
            self._latency.append((now - capture) / 1e6)
            self._sent_times.append(time.monotonic())
            self.frames_sent += 1
            if not self.first_frame_sent:
                self.first_frame_sent = True
                GLib.idle_add(lambda: (self.on_first_frame(), False)[1])
        return Gst.FlowReturn.OK

    def _on_audio_sample(self, sink) -> Gst.FlowReturn:
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.EOS
        buffer = sample.get_buffer()
        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            payload = bytes(info.data)
        finally:
            buffer.unmap(info)
        pts = buffer.pts if buffer.pts != Gst.CLOCK_TIME_NONE else 0
        base = self.pipeline.get_base_time() if self.pipeline else 0
        self.writer.write(frames.KIND_AUDIO, payload, pts=pts + self.plan.audio_offset_ns, capture=base + pts)
        return Gst.FlowReturn.OK

    def _on_message(self, _bus, message) -> None:
        if message.type == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            source = message.src.get_name() if message.src else "pipeline"
            self.on_error(f"{source}: {error.message}", debug or "")
        elif message.type == Gst.MessageType.WARNING:
            warning, _debug = message.parse_warning()
            print(f"luma-cast: pipeline warning: {warning.message}", flush=True)

    # -- stats --------------------------------------------------------------------------------------

    @staticmethod
    def _cpu_seconds() -> float:
        usage = resource.getrusage(resource.RUSAGE_SELF)
        return usage.ru_utime + usage.ru_stime

    def stats(self) -> dict:
        now = time.monotonic()
        recent = [t for t in self._sent_times if now - t <= 1.0]
        last_time, last_cpu = self._cpu_mark
        cpu = self._cpu_seconds()
        cpu_percent = 100.0 * (cpu - last_cpu) / max(now - last_time, 1e-3)
        self._cpu_mark = (now, cpu)
        latency = sorted(self._latency)
        stats = {
            "framerate": float(len(recent)),
            "frames-dropped": max(0, self.frames_captured - self.frames_sent),
            "bitrate": int(self.bitrate),
            "encoder": self.plan.encoder.element,
            "cpu-percent": round(cpu_percent, 1),
            "audio-offset-ms": int(self.plan.audio_offset_ns // 1_000_000),
        }
        if latency:
            stats["latency-ms"] = int(latency[len(latency) // 2])
        return stats

    def latency_samples(self) -> list[float]:
        return list(self._latency)
