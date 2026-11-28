#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""A Wi-Fi Display (Miracast) test sink. Test-only; never shipped.

It speaks the sink side of the WFD RTSP exchange (M1-M7, M16 keep-alive, IDR
request, teardown), optionally the MS-MICE receiver side (listens on TCP 7250
for SOURCE_READY), receives RTP/MPEG-TS on UDP, decodes H.264 and probes every
decoded frame with the shared luma_cast_backend test pattern.

Results (JSON) go to --results; a line per event goes to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import statistics
import struct
import sys
import threading
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

from luma_cast_backend import testpattern  # noqa: E402

CRLF = "\r\n"

# CEA bit 5: 1280x720p30, bit 7: 1920x1080p30 (WFD 1.0 table 5-10)
CEA_720P30 = 1 << 5
CEA_1080P30 = 1 << 7


def now_ms() -> float:
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) / 1e6


def log(event: str, **fields) -> None:
    fields["event"] = event
    fields["t"] = round(now_ms(), 1)
    print(json.dumps(fields), flush=True)


class Receiver:
    """UDP RTP/MPEG-TS -> H.264 decode -> RGB probe."""

    def __init__(self, port: int, jitterbuffer_ms: int):
        self.port = port
        self.lock = threading.Lock()
        self.frames = 0
        self.probed = 0
        self.undecodable = 0
        self.bars_ok = 0
        self.latencies = []
        self.frame_numbers = []
        self.keyframe_times = []
        self.first_frame_time = None
        self.size = None
        jb = (f"rtpjitterbuffer latency={jitterbuffer_ms} ! " if jitterbuffer_ms > 0 else "")
        desc = (
            f"udpsrc port={port} buffer-size=4194304 caps=\"application/x-rtp,media=video,"
            f"clock-rate=90000,encoding-name=MP2T,payload=33\" ! {jb}"
            "rtpmp2tdepay ! tsdemux name=demux demux. ! queue max-size-buffers=0 max-size-time=0 "
            "max-size-bytes=0 ! h264parse name=parse ! openh264dec ! videoconvert ! "
            "video/x-raw,format=RGB ! appsink name=sink emit-signals=true sync=false "
            "max-buffers=4 drop=false"
        )
        self.pipeline = Gst.parse_launch(desc)
        self.pipeline.get_by_name("sink").connect("new-sample", self._on_sample)
        parse_src = self.pipeline.get_by_name("parse").get_static_pad("src")
        parse_src.add_probe(Gst.PadProbeType.BUFFER, self._on_parsed)

    def start(self):
        self.pipeline.set_state(Gst.State.PLAYING)

    def stop(self):
        self.pipeline.set_state(Gst.State.NULL)

    def _on_parsed(self, pad, info):
        buf = info.get_buffer()
        if buf and not buf.has_flags(Gst.BufferFlags.DELTA_UNIT):
            with self.lock:
                self.keyframe_times.append(now_ms())
        return Gst.PadProbeReturn.OK

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        receive = now_ms()
        caps = sample.get_caps().get_structure(0)
        w = caps.get_value("width")
        h = caps.get_value("height")
        buf = sample.get_buffer()
        ok, info = buf.map(Gst.MapFlags.READ)
        if not ok:
            return Gst.FlowReturn.OK
        try:
            stride = (w * 3 + 3) & ~3
            probe = testpattern.decode_rgb(info.data, w, h, stride=stride)
        finally:
            buf.unmap(info)
        with self.lock:
            self.frames += 1
            self.size = (w, h)
            if self.first_frame_time is None:
                self.first_frame_time = receive
            if probe is None:
                self.undecodable += 1
            else:
                self.probed += 1
                if probe.bars_ok:
                    self.bars_ok += 1
                self.latencies.append(receive - probe.capture_ms)
                self.frame_numbers.append(probe.frame_number)
        return Gst.FlowReturn.OK

    def summary(self, since_ms: float | None = None) -> dict:
        with self.lock:
            lat = list(self.latencies)
            nums = list(self.frame_numbers)
            result = {
                "frames_decoded": self.frames,
                "frames_probed": self.probed,
                "frames_unreadable": self.undecodable,
                "bars_ok": self.bars_ok,
                "bars_ok_rate": round(self.bars_ok / self.probed, 4) if self.probed else 0.0,
                "size": list(self.size) if self.size else None,
                "keyframes": len(self.keyframe_times),
            }
        if lat:
            lat_sorted = sorted(lat)
            result["latency_ms_median"] = round(statistics.median(lat_sorted), 1)
            result["latency_ms_p95"] = round(lat_sorted[max(0, int(len(lat_sorted) * 0.95) - 1)], 1)
            result["latency_ms_max"] = round(lat_sorted[-1], 1)
        if nums:
            # The frame counter is 16 bits; unwrap, then count missing numbers.
            unwrapped = [nums[0]]
            for n in nums[1:]:
                prev = unwrapped[-1]
                delta = (n - (prev & 0xFFFF)) & 0xFFFF
                unwrapped.append(prev + delta)
            expected = unwrapped[-1] - unwrapped[0] + 1
            result["frame_span"] = expected
            result["frames_missing"] = expected - len(set(unwrapped))
            result["frame_drop_rate"] = round((expected - len(set(unwrapped))) / expected, 4)
        return result


class RtspSink:
    def __init__(self, args):
        self.args = args
        self.sock = None
        self.cseq = 100
        self.pending = {}
        self.session = None
        self.presentation_url = None
        self.m4 = {}
        self.events = []
        self.lock = threading.Lock()
        self.playing = threading.Event()
        self.closed = threading.Event()
        self.teardown_trigger = False
        self.keepalives = 0
        self.idr_sent_at = None
        self.idr_keyframe_ms = None
        self.m3_seen = threading.Event()

    # -- transport ------------------------------------------------------
    def connect(self, host: str, port: int, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.create_connection((host, port), timeout=2)
                self.sock.settimeout(None)
                log("rtsp-connected", host=host, port=port)
                return
            except OSError as e:
                if time.monotonic() > deadline:
                    raise SystemExit(f"cannot connect to {host}:{port}: {e}")
                time.sleep(0.2)

    def _send(self, text: str):
        self.sock.sendall(text.encode())

    def request(self, method: str, url: str, headers=None, body: str = "") -> int:
        self.cseq += 1
        lines = [f"{method} {url} RTSP/1.0", f"CSeq: {self.cseq}"]
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        if self.session and method not in ("OPTIONS", "SETUP"):
            lines.append(f"Session: {self.session}")
        if body:
            lines.append("Content-Type: text/parameters")
            lines.append(f"Content-Length: {len(body)}")
        msg = CRLF.join(lines) + CRLF + CRLF + body
        with self.lock:
            self.pending[self.cseq] = method
        self._send(msg)
        return self.cseq

    def reply(self, cseq: str, status: str = "200 OK", headers=None, body: str = ""):
        lines = [f"RTSP/1.0 {status}", f"CSeq: {cseq}"]
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        if body:
            lines.append("Content-Type: text/parameters")
            lines.append(f"Content-Length: {len(body)}")
        self._send(CRLF.join(lines) + CRLF + CRLF + body)

    def read_loop(self):
        f = self.sock.makefile("rb")
        try:
            while True:
                first = f.readline()
                if not first:
                    break
                first = first.decode(errors="replace").strip()
                if not first:
                    continue
                headers = {}
                while True:
                    line = f.readline().decode(errors="replace")
                    if line in ("\r\n", "\n", ""):
                        break
                    k, _, v = line.partition(":")
                    headers[k.strip().lower()] = v.strip()
                length = int(headers.get("content-length", "0"))
                body = f.read(length).decode(errors="replace") if length else ""
                if first.startswith("RTSP/"):
                    self.on_response(first, headers, body)
                else:
                    self.on_request(first, headers, body)
        except OSError:
            pass
        log("rtsp-closed")
        self.closed.set()

    # -- protocol -------------------------------------------------------
    def m3_reply_body(self, params: list[str]) -> str:
        cea = CEA_720P30 | (CEA_1080P30 if self.args.max_height >= 1080 else 0)
        native = (7 << 3) if self.args.max_height >= 1080 else (5 << 3)
        values = {
            "wfd_video_formats": f"{native:02x} 00 01 10 {cea:08x} 00000000 00000000 00 0000 0000 00 none none",
            "wfd_audio_codecs": "AAC 00000001 00, LPCM 00000002 00",
            "wfd_client_rtp_ports": f"RTP/AVP/UDP;unicast {self.args.rtp_port} 0 mode=play",
            "wfd_display_edid": "none",
            "wfd_idr_request_capability": "1",
            "microsoft_cursor": "none",
        }
        out = []
        for p in params:
            if p in values:
                out.append(f"{p}: {values[p]}")
        return CRLF.join(out) + CRLF

    def on_request(self, first: str, headers: dict, body: str):
        method = first.split()[0]
        cseq = headers.get("cseq", "0")
        if method == "OPTIONS":
            self.reply(cseq, headers={"Public": "org.wfa.wfd1.0, GET_PARAMETER, SET_PARAMETER"})
            log("m1-options")
            self.request("OPTIONS", "*", {"Require": "org.wfa.wfd1.0"})
        elif method == "GET_PARAMETER":
            params = [l.strip() for l in body.splitlines() if l.strip()]
            if params:
                log("m3-get-parameter", params=params)
                self.reply(cseq, body=self.m3_reply_body(params))
                self.m3_seen.set()
            else:
                self.keepalives += 1
                log("m16-keepalive", count=self.keepalives)
                self.reply(cseq, headers={"Session": self.session} if self.session else None)
        elif method == "SET_PARAMETER":
            fields = {}
            for line in body.splitlines():
                k, _, v = line.partition(":")
                if k.strip():
                    fields[k.strip()] = v.strip()
            self.reply(cseq)
            trigger = fields.get("wfd_trigger_method")
            if trigger == "SETUP":
                log("m5-trigger-setup")
                url = self.presentation_url or f"rtsp://{self.args.source}:{self.args.port}/wfd1.0/streamid=0"
                self.request("SETUP", url, {
                    "Transport": f"RTP/AVP/UDP;unicast;client_port={self.args.rtp_port}-{self.args.rtp_port + 1}"})
            elif trigger == "TEARDOWN":
                log("trigger-teardown")
                self.teardown_trigger = True
                self.request("TEARDOWN", self.presentation_url or "rtsp://localhost/wfd1.0")
            elif trigger:
                log("trigger", method=trigger)
            else:
                if "wfd_video_formats" in fields:
                    self.m4.update(fields)
                    url = fields.get("wfd_presentation_URL", "").split()
                    if url:
                        self.presentation_url = url[0]
                    log("m4-set-parameter", fields=fields)
        else:
            log("request", method=method)
            self.reply(cseq, "501 Not Implemented")

    def on_response(self, first: str, headers: dict, body: str):
        cseq = int(headers.get("cseq", "0"))
        with self.lock:
            method = self.pending.pop(cseq, "?")
        code = first.split()[1] if len(first.split()) > 1 else "?"
        if method == "SETUP":
            self.session = headers.get("session", "").split(";")[0]
            log("m6-setup", status=code, session=self.session, transport=headers.get("transport"))
            self.request("PLAY", re.sub(r"/streamid=0$", "", self.presentation_url or "rtsp://localhost/wfd1.0"))
        elif method == "PLAY":
            log("m7-play", status=code)
            self.playing.set()
        elif method == "SET_PARAMETER":
            log("set-parameter-reply", status=code)
        else:
            log("response", method=method, status=code)


def mice_wait_source_ready(port: int, timeout: float):
    """MS-MICE receiver side: accept the source on TCP 7250, parse SOURCE_READY."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(1)
    srv.settimeout(timeout)
    log("mice-listening", port=port)
    conn, peer = srv.accept()
    header = conn.recv(4, socket.MSG_WAITALL)
    size, version, command = struct.unpack(">HBB", header)
    payload = conn.recv(size - 4, socket.MSG_WAITALL)
    tlvs = {}
    off = 0
    while off + 3 <= len(payload):
        t, l = struct.unpack(">BH", payload[off:off + 3])
        tlvs[t] = payload[off + 3:off + 3 + l]
        off += 3 + l
    name = tlvs.get(0, b"").decode("utf-16", errors="replace").lstrip("﻿뼀")
    rtsp_port = struct.unpack(">H", tlvs[2])[0] if 2 in tlvs else 7236
    source_id = tlvs.get(3, b"").decode(errors="replace")
    log("mice-source-ready", peer=peer[0], version=version, command=command, friendly_name=name,
        rtsp_port=rtsp_port, source_id=source_id)
    return conn, peer[0], rtsp_port, name


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--source", help="source address (direct mode)")
    p.add_argument("--port", type=int, default=7236)
    p.add_argument("--mice", action="store_true", help="MS-MICE: wait for SOURCE_READY on --mice-port")
    p.add_argument("--mice-port", type=int, default=7250)
    p.add_argument("--rtp-port", type=int, default=16384)
    p.add_argument("--max-height", type=int, default=1080, help="advertise 1080p30 (and 720p30), or only 720p30")
    p.add_argument("--duration", type=float, default=20.0, help="seconds of playing before ending")
    p.add_argument("--end", choices=["sink-teardown", "wait-source"], default="wait-source")
    p.add_argument("--idr-at", type=float, default=0.0, help="send wfd_idr_request after N seconds of playing")
    p.add_argument("--warmup", type=float, default=3.0, help="seconds excluded from latency statistics")
    p.add_argument("--jitterbuffer-ms", type=int, default=0)
    p.add_argument("--connect-timeout", type=float, default=60.0)
    p.add_argument("--results", required=True)
    args = p.parse_args()

    Gst.init(None)
    loop = GLib.MainLoop()
    threading.Thread(target=loop.run, daemon=True).start()

    results = {"mode": "mice" if args.mice else "direct", "ok": False}
    mice_conn = None
    if args.mice:
        mice_conn, args.source, args.port, name = mice_wait_source_ready(args.mice_port, args.connect_timeout)
        results["mice_friendly_name"] = name

    receiver = Receiver(args.rtp_port, args.jitterbuffer_ms)
    receiver.start()
    sink = RtspSink(args)
    sink.connect(args.source, args.port, args.connect_timeout)
    threading.Thread(target=sink.read_loop, daemon=True).start()

    if not sink.playing.wait(args.connect_timeout):
        results["error"] = "the source never reached PLAY"
        log("error", message=results["error"])
    else:
        play_at = now_ms()
        warm_snapshot = None
        idr_done = False
        while not sink.closed.is_set():
            elapsed = (now_ms() - play_at) / 1000
            if warm_snapshot is None and elapsed >= args.warmup:
                with receiver.lock:
                    warm_snapshot = (len(receiver.latencies), len(receiver.frame_numbers), receiver.probed,
                                     receiver.bars_ok, receiver.frames)
            if args.idr_at and not idr_done and elapsed >= args.idr_at:
                with receiver.lock:
                    kf_before = len(receiver.keyframe_times)
                sink.idr_sent_at = now_ms()
                sink.request("SET_PARAMETER", "rtsp://localhost/wfd1.0", body="wfd_idr_request" + CRLF)
                log("idr-request-sent")
                idr_done = True
            if idr_done and sink.idr_keyframe_ms is None:
                with receiver.lock:
                    later = [t for t in receiver.keyframe_times[kf_before:] if t >= sink.idr_sent_at]
                if later:
                    sink.idr_keyframe_ms = round(later[0] - sink.idr_sent_at, 1)
                    log("idr-keyframe-received", after_ms=sink.idr_keyframe_ms)
            if args.end == "sink-teardown" and elapsed >= args.duration:
                log("sink-teardown")
                sink.request("TEARDOWN", sink.presentation_url or "rtsp://localhost/wfd1.0")
                sink.closed.wait(5)
                break
            if args.end == "wait-source" and elapsed >= args.duration + 60:
                results["error"] = "the source did not end the session"
                break
            time.sleep(0.05)

        # Statistics after the warm-up period
        with receiver.lock:
            if warm_snapshot:
                n_lat, n_num, probed0, bars0, frames0 = warm_snapshot
                receiver.latencies = receiver.latencies[n_lat:]
                receiver.frame_numbers = receiver.frame_numbers[n_num:]
                receiver.probed -= probed0
                receiver.bars_ok -= bars0
        results.update(receiver.summary())
        results["play_seconds"] = round((now_ms() - play_at) / 1000, 2)
        results["m4"] = sink.m4
        results["keepalives_answered"] = sink.keepalives
        results["source_teardown_trigger"] = sink.teardown_trigger
        results["idr_request_to_keyframe_ms"] = sink.idr_keyframe_ms
        results["ok"] = "error" not in results

    receiver.stop()
    if mice_conn:
        mice_conn.close()
    try:
        sink.sock.close()
    except OSError:
        pass
    with open(args.results, "w") as f:
        json.dump(results, f, indent=2)
    log("results", **{k: v for k, v in results.items() if k != "m4"})
    loop.quit()
    return 0 if results["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
