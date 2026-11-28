# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Test stand-in for the luma-cast core's encoder: writes LCF1 to a socket.

It renders the shared test pattern (testpattern.py), encodes it with GStreamer
exactly the way the core's contract describes (H.264 Annex B access units or
VP8 frames, Opus packets) and writes LCF1 messages. SIGUSR1 forces a keyframe,
standing in for the core honouring KeyframeRequested.

    python3 -m luma_cast_backend.source --codec h264 --size 1280x720 --fps 30 \
        --connect /run/user/1000/test.sock
    python3 -m luma_cast_backend.source --fd 3 ...

Not shipped as a product component; used by backend tests and the owner test
plan's CLI fallback.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import threading
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
from gi.repository import GLib, Gst, GstApp  # noqa: E402

from . import lcf1, testpattern  # noqa: E402

VIDEO_ENCODERS = {
    "h264": [
        "vah264lpenc bitrate={kbps} key-int-max={gop} b-frames=0 rate-control=cbr",
        "vah264enc bitrate={kbps} key-int-max={gop} b-frames=0 rate-control=cbr",
        "openh264enc bitrate={bps} gop-size={gop} complexity=low rate-control=bitrate "
        "usage-type=screen",
        "x264enc bitrate={kbps} key-int-max={gop} bframes=0 tune=zerolatency "
        "speed-preset=ultrafast",
    ],
    "vp8": [
        "vp8enc deadline=1 cpu-used=8 end-usage=cbr target-bitrate={bps} "
        "lag-in-frames=0 error-resilient=default keyframe-max-dist={gop} threads=4",
    ],
    "vp9": [
        "vp9enc deadline=1 cpu-used=8 end-usage=cbr target-bitrate={bps} "
        "lag-in-frames=0 keyframe-max-dist={gop} threads=4 row-mt=true",
    ],
}
VIDEO_TAIL = {
    "h264": "h264parse config-interval=-1 ! "
            "video/x-h264,stream-format=byte-stream,alignment=au,profile=constrained-baseline",
    "vp8": "video/x-vp8",
    "vp9": "video/x-vp9",
}


def _element_available(desc: str) -> bool:
    return Gst.ElementFactory.find(desc.split()[0]) is not None


class Source:
    def __init__(self, out, args):
        self.out = lcf1.Writer(out)
        self.args = args
        self.lock = threading.Lock()
        self.width, self.height = (int(v) for v in args.size.split("x"))
        self.frame_number = 0
        self.capture_by_pts = {}
        self.loop = GLib.MainLoop()
        self.errors = 0
        gop = max(int(args.fps * args.keyframe_interval), 1)
        encoder = next((e for e in VIDEO_ENCODERS[args.codec] if _element_available(e)),
                       None)
        if encoder is None:
            raise SystemExit(f"no GStreamer encoder for {args.codec}")
        if args.encoder:
            encoder = args.encoder
        encoder = encoder.format(bps=args.bitrate, kbps=args.bitrate // 1000, gop=gop)
        self.encoder_name = encoder.split()[0]
        if args.gst_source:
            head = (f"{args.gst_source} ! videoconvert ! videoscale ! videorate ! "
                    f"video/x-raw,format=I420,width={self.width},height={self.height},"
                    f"framerate={args.fps}/1 ! ")
        else:
            head = (f"appsrc name=vsrc is-live=true format=time do-timestamp=false "
                    f"caps=video/x-raw,format=RGB,width={self.width},height={self.height},"
                    f"framerate={args.fps}/1 ! videoconvert ! video/x-raw,format=I420 ! ")
        video = (
            f"{head}{encoder} name=venc ! {VIDEO_TAIL[args.codec]} ! "
            f"appsink name=vsink emit-signals=true sync=false max-buffers=8 drop=false"
        )
        audio = ""
        if args.audio:
            audio = (
                " audiotestsrc is-live=true wave=sine freq=440 volume=0.2 "
                "samplesperbuffer=960 ! audio/x-raw,rate=48000,channels=2 ! "
                "audioconvert ! opusenc frame-size=20 bitrate=128000 ! "
                "appsink name=asink emit-signals=true sync=false"
            )
        self.pipeline = Gst.parse_launch(video + audio)
        self.vsrc = self.pipeline.get_by_name("vsrc")
        self.venc = self.pipeline.get_by_name("venc")
        self.pipeline.get_by_name("vsink").connect("new-sample", self._on_video)
        if args.audio:
            self.pipeline.get_by_name("asink").connect("new-sample", self._on_audio)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_error)
        self.t0 = None
        self.sent_video_format = False
        self.sent_audio_format = False

    # -- output ---------------------------------------------------------
    def _write(self, kind, payload, **kw):
        with self.lock:
            try:
                self.out.write(kind, payload, **kw)
                self.out.flush()
            except (BrokenPipeError, ConnectionResetError):
                GLib.idle_add(self.loop.quit)

    def _on_video(self, sink):
        sample = sink.emit("pull-sample")
        buf = sample.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        data = bytes(info.data)
        buf.unmap(info)
        if not self.sent_video_format:
            self._write(lcf1.KIND_FORMAT, _json({
                "media": "video", "codec": self.args.codec,
                "profile": "constrained-baseline" if self.args.codec == "h264" else "",
                "width": self.width, "height": self.height,
                "framerate": [self.args.fps, 1], "bitrate": self.args.bitrate}))
            self.sent_video_format = True
        key = not buf.has_flags(Gst.BufferFlags.DELTA_UNIT)
        capture = self.capture_by_pts.pop(buf.pts, 0)
        self._write(lcf1.KIND_VIDEO, data, flags=lcf1.FLAG_KEYFRAME if key else 0,
                    pts=buf.pts, capture_time=capture)
        return Gst.FlowReturn.OK

    def _on_audio(self, sink):
        sample = sink.emit("pull-sample")
        buf = sample.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        data = bytes(info.data)
        buf.unmap(info)
        if not self.sent_audio_format:
            self._write(lcf1.KIND_FORMAT, _json({
                "media": "audio", "codec": "opus", "rate": 48000, "channels": 2}))
            self.sent_audio_format = True
        pts = buf.pts - self.t0 if (self.t0 is not None and buf.pts != Gst.CLOCK_TIME_NONE
                                    and buf.pts >= self.t0) else 0
        self._write(lcf1.KIND_AUDIO, data, pts=pts)
        return Gst.FlowReturn.OK

    def _on_error(self, _bus, msg):
        err, dbg = msg.parse_error()
        print(f"luma-cast-source: {err.message} ({dbg})", file=sys.stderr)
        self.errors += 1
        self.loop.quit()

    # -- input ----------------------------------------------------------
    def _push(self):
        if self.args.frames and self.frame_number >= self.args.frames:
            self.vsrc.emit("end-of-stream")
            self._write(lcf1.KIND_EOS, b"")
            GLib.timeout_add(200, self.loop.quit)
            return False
        now_ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        if self.t0 is None:
            self.t0 = now_ns
        pts = now_ns - self.t0
        data = testpattern.render_rgb(self.width, self.height, now_ns // 1_000_000,
                                      self.frame_number)
        buf = Gst.Buffer.new_wrapped(data)
        buf.pts = pts
        buf.duration = Gst.SECOND // self.args.fps
        self.capture_by_pts[pts] = now_ns
        if len(self.capture_by_pts) > 256:
            self.capture_by_pts.pop(next(iter(self.capture_by_pts)))
        self.vsrc.emit("push-buffer", buf)
        self.frame_number += 1
        return True

    def _quit(self, *_):
        self.loop.quit()
        return True

    def force_keyframe(self, *_):
        event = Gst.Event.new_custom(
            Gst.EventType.CUSTOM_DOWNSTREAM,
            Gst.Structure.new_from_string(
                "GstForceKeyUnit, all-headers=(boolean)true"))
        self.venc.get_static_pad("sink").send_event(event)
        return True

    def run(self):
        self.pipeline.set_state(Gst.State.PLAYING)
        if self.vsrc is not None:
            GLib.timeout_add(max(1000 // self.args.fps, 1), self._push)
        _unix_signal_add(signal.SIGUSR1, self.force_keyframe)
        _unix_signal_add(signal.SIGTERM, self._quit)
        _unix_signal_add(signal.SIGINT, self._quit)
        print(f"luma-cast-source: {self.args.codec} via {self.encoder_name} "
              f"{self.width}x{self.height}@{self.args.fps}", file=sys.stderr)
        self.loop.run()
        self.pipeline.set_state(Gst.State.NULL)
        return 1 if self.errors else 0


def _unix_signal_add(signum, handler):
    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signum, handler)
    except (ImportError, ValueError, AttributeError):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, handler)


def _json(obj) -> bytes:
    import json
    return json.dumps(obj, separators=(",", ":")).encode()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--codec", choices=sorted(VIDEO_ENCODERS), default="h264")
    p.add_argument("--encoder", help="override the GStreamer encoder description")
    p.add_argument("--size", default="1280x720")
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--bitrate", type=int, default=4_000_000)
    p.add_argument("--keyframe-interval", type=float, default=2.0, help="seconds")
    p.add_argument("--frames", type=int, default=0, help="stop after N frames")
    p.add_argument("--audio", action="store_true", help="add an Opus sine tone")
    p.add_argument("--gst-source", help="raw video GStreamer source description used "
                   "instead of the test pattern, e.g. 'pipewiresrc path=42'")
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("--fd", type=int)
    target.add_argument("--connect", help="Unix socket path to connect to")
    target.add_argument("--output", help="file path")
    # A keyframe request can arrive before the pipeline exists; the stream
    # starts with a keyframe anyway, so ignore it rather than die of SIGUSR1.
    signal.signal(signal.SIGUSR1, signal.SIG_IGN)
    args = p.parse_args(argv)
    Gst.init(None)
    if args.fd is not None:
        out = os.fdopen(args.fd, "wb", buffering=0)
    elif args.connect:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(args.connect)
        out = s.makefile("wb", buffering=0)
    else:
        out = open(args.output, "wb")
    return Source(out, args).run()


if __name__ == "__main__":
    sys.exit(main())
