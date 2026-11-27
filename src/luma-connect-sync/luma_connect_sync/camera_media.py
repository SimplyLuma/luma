# SPDX-License-Identifier: Apache-2.0
"""Continuity Camera media: one camera stream from a handheld to a computer.

Wire format: `luma-media/1` (ADR-021, src/luma-continuity companion_media.py), kept
here as a small copy so Sync does not depend on the Android companion daemon.

1. TLS 1.3, ALPN `luma-media/1`. Both sides present a self-signed certificate and
   accept exactly one peer certificate, which each learned from the other's
   end-to-end encrypted record in the `camera` zone (camera.py). No CA, no
   hostname: the pin is the whole trust.
2. One JSON header frame (4-byte big-endian length, then UTF-8 JSON):
   `{"session","kind":"camera","codec":"h264","width","height","fps","rotation","audio":null}`.
3. Packets: type (1 byte), pts_us (8 bytes BE), length (4 bytes BE), payload.
   Video payloads are H.264 Annex B access units with SPS/PPS in-band before
   every IDR. pts_us is the capture time on the sender's wall clock.

The computer listens (one session, one connection, then the listener closes) and
the handheld dials it. The receiver decodes into a PipeWire Video/Source node with
media.role=Camera, which is what the camera portal, browsers, Snapshot and OBS list.

Both ends run as their own process (``python3 -m luma_connect_sync.camera_media``)
so GStreamer never runs inside luma-connect-syncd.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import hmac
import json
import os
import re
import signal
import socket
import ssl
import statistics
import struct
import sys
import threading
import time
from pathlib import Path

ALPN = "luma-media/1"
PACKET = struct.Struct("!BQI")
FRAME = struct.Struct("!I")
CODEC_CONFIG, VIDEO_FRAME, VIDEO_KEY_FRAME, AUDIO_CONFIG, AUDIO_FRAME, END_OF_STREAM = 0x01, 0x02, 0x03, 0x04, 0x05, 0x7f
PACKET_TYPES = frozenset({CODEC_CONFIG, VIDEO_FRAME, VIDEO_KEY_FRAME, AUDIO_CONFIG, AUDIO_FRAME, END_OF_STREAM})
HEADER_FIELDS = frozenset({"session", "kind", "codec", "width", "height", "fps", "rotation", "audio"})
MAX_HEADER = 4096
MAX_PACKET = 8 * 1024 * 1024
MAX_DIMENSION = 8192
CONNECT_WINDOW = 60          # the computer waits this long for the handheld to dial in
HANDSHAKE_TIMEOUT = 15
IDLE_TIMEOUT = 10            # no packet for this long ends the stream (a camera sends 30 a second)

#: What a handheld sends: at most 720p30, which every encoder here does in real time.
WIDTH, HEIGHT, FPS = 1280, 720, 30
BITRATE = 4_000_000
GOP = FPS                    # one IDR a second: a lost or late start recovers within a second

NODE_PREFIX = "luma-camera-"
_UNSAFE = re.compile(r"[\x00-\x1f\x7f]")


class StreamError(Exception):
    """A protocol violation; ``code`` is short and safe to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Unavailable(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------ framing
def encode_frame(value: dict) -> bytes:
    data = json.dumps(value, separators=(",", ":")).encode()
    if len(data) > MAX_HEADER:
        raise ValueError("header too large")
    return FRAME.pack(len(data)) + data


def encode_packet(kind: int, pts_us: int, payload: bytes) -> bytes:
    if kind not in PACKET_TYPES:
        raise ValueError("unknown packet type")
    return PACKET.pack(kind, max(0, int(pts_us)), len(payload)) + payload


def read_exact(stream, count: int) -> bytes:
    """Exactly ``count`` bytes; b"" for EOF before the first byte; StreamError if cut short."""
    buffer = bytearray()
    while len(buffer) < count:
        part = stream.recv(count - len(buffer))
        if not part:
            if not buffer:
                return b""
            raise StreamError("truncated")
        buffer += part
    return bytes(buffer)


def read_header(stream) -> dict:
    prefix = read_exact(stream, FRAME.size)
    if not prefix:
        raise StreamError("no-header")
    (length,) = FRAME.unpack(prefix)
    if not 0 < length <= MAX_HEADER:
        raise StreamError("invalid-header")
    try:
        return json.loads(read_exact(stream, length))
    except ValueError:
        raise StreamError("invalid-header") from None


def read_packet(stream) -> tuple[int, int, bytes] | None:
    """(type, pts_us, payload), or None at a clean end (EOF or END_OF_STREAM)."""
    prefix = read_exact(stream, PACKET.size)
    if not prefix:
        return None
    kind, pts, length = PACKET.unpack(prefix)
    if kind not in PACKET_TYPES:
        raise StreamError("unknown-packet")
    if length > MAX_PACKET:
        raise StreamError("oversized-packet")
    if kind == END_OF_STREAM:
        if length:
            raise StreamError("invalid-packet")
        return None
    if not length:
        raise StreamError("invalid-packet")
    if kind in (AUDIO_CONFIG, AUDIO_FRAME):
        raise StreamError("unexpected-audio")
    return kind, pts, read_exact(stream, length) or b""


def _integer(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def validate_header(header, session: str) -> dict:
    if not isinstance(header, dict) or set(header) != HEADER_FIELDS:
        raise StreamError("invalid-header")
    if not isinstance(header["session"], str) or not hmac.compare_digest(header["session"], session):
        raise StreamError("wrong-session")
    if (header["kind"] != "camera" or header["codec"] != "h264" or header["audio"] is not None
            or not _integer(header["width"], 1, MAX_DIMENSION) or not _integer(header["height"], 1, MAX_DIMENSION)
            or not _integer(header["fps"], 1, 120) or header["rotation"] not in (0, 90, 180, 270)
            or type(header["rotation"]) is not int):
        raise StreamError("invalid-header")
    return header


# ------------------------------------------------------------------ certificates
def make_certificate(days: int = 30) -> tuple[bytes, bytes]:
    """A self-signed P-256 certificate for TLS (PEM cert, PEM key). Its only use is to be pinned."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "luma-camera")])
    now = datetime.datetime.now(datetime.timezone.utc)
    public = key.public_key()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(public)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(public), critical=False)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def der_of(pem: bytes) -> bytes:
    return ssl.PEM_cert_to_DER_cert(pem.decode())


def fingerprint(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def not_after(pem: bytes) -> float:
    from cryptography import x509
    return x509.load_pem_x509_certificate(pem).not_valid_after_utc.timestamp()


def context(server: bool, cert_file: str, key_file: str, peer_der: bytes) -> ssl.SSLContext:
    """TLS 1.3 only, our certificate, and exactly the peer certificate as the only trust anchor."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    tls.minimum_version = tls.maximum_version = ssl.TLSVersion.TLSv1_3
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_REQUIRED
    tls.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    tls.load_cert_chain(cert_file, key_file)
    tls.load_verify_locations(cadata=peer_der)
    tls.set_alpn_protocols([ALPN])
    return tls


def check_peer(stream: ssl.SSLSocket, peer_der: bytes) -> None:
    """The handshake trusted the pinned certificate; this checks it is that very certificate."""
    got = stream.getpeercert(binary_form=True) or b""
    if not hmac.compare_digest(fingerprint(got), fingerprint(peer_der)) or stream.selected_alpn_protocol() != ALPN:
        raise StreamError("wrong-peer")


# ------------------------------------------------------------------ pipelines (pure plans)
ENCODERS = ("v4l2h264enc", "openh264enc", "x264enc")
DECODERS = ("vah264dec", "openh264dec", "avdec_h264")


def encoder_step(factory: str, bitrate: int = BITRATE, gop: int = GOP) -> list[tuple[str, dict]]:
    """Low latency for each encoder: no B-frames, a short GOP, constant bitrate."""
    if factory == "v4l2h264enc":
        # Stateful V4L2 encoders (Qualcomm Iris, Rockchip, RPi) take V4L2 controls; level 4 keeps caps fixed.
        return [(factory, {"extra-controls": f"controls,video_gop_size={gop},video_b_frames=0,video_bitrate={bitrate}"}),
                ("capsfilter", {"caps": "video/x-h264,level=(string)4"})]
    if factory == "openh264enc":
        return [(factory, {"usage-type": "camera", "rate-control": "bitrate", "bitrate": bitrate, "gop-size": gop,
                           "complexity": "low", "enable-frame-skip": True})]
    if factory == "x264enc":
        return [(factory, {"tune": "zerolatency", "speed-preset": "ultrafast", "bitrate": bitrate // 1000,
                           "key-int-max": gop, "bframes": 0})]
    raise ValueError(factory)


def sender_plan(target: str, available, width: int = WIDTH, height: int = HEIGHT, fps: int = FPS) -> tuple[str, list]:
    """(encoder, steps) for camera → ≤720p30 → H.264 Annex B access units on an appsink.
    The first encoder that exists wins; hardware first."""
    encoder = next((factory for factory in ENCODERS if available(factory)), None)
    if encoder is None:
        raise Unavailable("h264-encoder-unavailable")
    for needed in ("pipewiresrc", "videoconvert", "videoscale", "videorate", "h264parse", "appsink"):
        if not available(needed):
            raise Unavailable(needed + "-unavailable")
    steps = [("pipewiresrc", {"target-object": target, "do-timestamp": True, "client-name": "Luma Continuity Camera"}),
             ("videorate", {"drop-only": True}),
             ("videoscale", {}),
             ("videoconvert", {}),
             ("capsfilter", {"caps": f"video/x-raw,width={width},height={height},framerate={fps}/1,pixel-aspect-ratio=1/1"}),
             ("queue", {"max-size-buffers": 2, "leaky": "downstream"}),
             *encoder_step(encoder),
             ("h264parse", {"config-interval": -1}),
             ("capsfilter", {"caps": "video/x-h264,stream-format=byte-stream,alignment=au"}),
             ("appsink", {"name": "out", "sync": False, "max-buffers": 8, "drop": False, "emit-signals": False})]
    return encoder, steps


def node_name(peer_fingerprint: str) -> str:
    """Stable per handheld, without showing the pin."""
    return NODE_PREFIX + hashlib.sha256(b"luma-camera-node|" + peer_fingerprint.encode()).hexdigest()[:12]


def display_name(name: str) -> str:
    return _UNSAFE.sub("", name if isinstance(name, str) else "").strip()[:64] or "Handheld"


def receiver_plan(device_name: str, peer_fingerprint: str, available) -> tuple[str, list]:
    """(decoder, steps) for appsrc H.264 → decoder → PipeWire camera node."""
    decoder = next((factory for factory in DECODERS if available(factory)), None)
    if decoder is None:
        raise Unavailable("h264-decoder-unavailable")
    if not available("pipewiresink"):
        # PipeWire is how every app on Luma reaches a camera; v4l2loopback is an image option (ADR-061).
        raise Unavailable("camera-sink-unavailable")
    name = display_name(device_name)
    steps = [("appsrc", {"name": "video", "caps": "video/x-h264,stream-format=byte-stream,alignment=au",
                         "format": "time", "is-live": True, "do-timestamp": True, "max-bytes": 4 * 1024 * 1024}),
             ("h264parse", {}),
             (decoder, {}),
             ("videoconvert", {}),
             ("queue", {"max-size-buffers": 2, "leaky": "downstream"}),
             ("pipewiresink", {"mode": "provide", "sync": False, "client-name": "Luma Continuity Camera",
                               "stream-properties": {"media.class": "Video/Source", "media.role": "Camera",
                                                     "node.name": node_name(peer_fingerprint),
                                                     "node.description": f"{name} Camera",
                                                     "node.nick": f"{name} Camera"}})]
    return decoder, steps


# ------------------------------------------------------------------ GStreamer
def _gst():
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    return Gst


def _available(Gst):
    return lambda factory: Gst.ElementFactory.find(factory) is not None


def build(Gst, steps: list):
    pipeline = Gst.Pipeline.new()
    previous = None
    for factory, properties in steps:
        element = Gst.ElementFactory.make(factory, properties.get("name"))
        if element is None:
            raise Unavailable(factory + "-unavailable")
        for key, value in properties.items():
            if key == "name":
                continue
            if key == "caps":
                value = Gst.Caps.from_string(value)
            elif key == "stream-properties":
                structure = Gst.Structure.new_empty("props")
                for field, text in value.items():
                    structure.set_value(field, text)
                value = structure
            elif key == "extra-controls":
                value = Gst.Structure.from_string(value)[0]
            elif isinstance(value, str) and key in ("leaky", "usage-type", "rate-control", "complexity", "tune", "speed-preset", "mode"):
                Gst.util_set_object_arg(element, key, value)
                continue
            element.set_property(key, value)
        pipeline.add(element)
        if previous is not None and not previous.link(element):
            raise Unavailable(f"link-{factory}")
        previous = element
    return pipeline


def _bus_error(Gst, pipeline) -> str | None:
    message = pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR)
    if message is None:
        return None
    error, debug = message.parse_error()
    return f"{error.message} ({debug})"


# ------------------------------------------------------------------ the two ends
class Stats:
    """Capture-to-arrival latency on the receiver, from the sender's capture wall clock."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.frames = 0
        self.started = time.monotonic()

    def add(self, pts_us: int) -> None:
        self.frames += 1
        if pts_us:
            self.delays.append(time.time() * 1000 - pts_us / 1000)
            del self.delays[:-150]          # the last five seconds or so

    def summary(self) -> dict:
        elapsed = max(time.monotonic() - self.started, 1e-6)
        out = {"frames": self.frames, "fps": round(self.frames / elapsed, 1)}
        if self.delays:
            ordered = sorted(self.delays)
            out.update(latency_ms_median=round(statistics.median(ordered), 1),
                       latency_ms_p95=round(ordered[int(len(ordered) * 0.95) - 1 if len(ordered) > 1 else 0], 1))
        return out


def receive(args) -> int:
    """Computer side: listen once, accept only the pinned handheld, feed the camera node until the stream ends."""
    peer_der = Path(args.peer_cert).read_bytes()
    tls = context(True, args.cert, args.key, peer_der)
    Gst = _gst()
    decoder, steps = receiver_plan(args.name, fingerprint(peer_der), _available(Gst))
    listener = socket.create_server(("::", args.port), family=socket.AF_INET6, dualstack_ipv6=True) \
        if socket.has_dualstack_ipv6() else socket.create_server(("0.0.0.0", args.port))
    listener.settimeout(1.0)
    print(json.dumps({"port": listener.getsockname()[1], "decoder": decoder}), flush=True)
    deadline = time.monotonic() + CONNECT_WINDOW
    stream = None
    try:
        while stream is None:
            if time.monotonic() > deadline:
                _status(args, state="failed", error="no-connection")
                return 3
            try:
                raw, _address = listener.accept()
            except TimeoutError:
                continue
            raw.settimeout(HANDSHAKE_TIMEOUT)
            try:
                candidate = tls.wrap_socket(raw, server_side=True)
                check_peer(candidate, peer_der)
                header = validate_header(read_header(candidate), args.session)
                stream = candidate
            except (OSError, ssl.SSLError, StreamError):
                raw.close()         # a stranger, or a peer with the wrong session: keep waiting for the real one
    finally:
        listener.close()            # one session, one connection
    pipeline = build(Gst, steps)
    source = pipeline.get_by_name("video")
    pipeline.set_state(Gst.State.PLAYING)
    _status(args, state="streaming", decoder=decoder, width=header["width"], height=header["height"], fps=header["fps"])
    stats = Stats()
    stream.settimeout(IDLE_TIMEOUT)
    code = 0
    last_report = time.monotonic()
    try:
        while True:
            packet = read_packet(stream)
            if packet is None:
                break
            kind, pts, payload = packet
            stats.add(pts)
            buffer = Gst.Buffer.new_wrapped(payload)
            if kind != VIDEO_KEY_FRAME:
                buffer.set_flags(Gst.BufferFlags.DELTA_UNIT)
            source.emit("push-buffer", buffer)
            error = _bus_error(Gst, pipeline)
            if error:
                print(json.dumps({"error": error}), file=sys.stderr, flush=True)
                code = 4
                break
            if time.monotonic() - last_report > 5:
                last_report = time.monotonic()
                _status(args, state="streaming", decoder=decoder, **stats.summary())
    except (OSError, StreamError) as error:
        print(json.dumps({"ended": getattr(error, "code", type(error).__name__)}), file=sys.stderr, flush=True)
    finally:
        _status(args, state="ended", decoder=decoder, **stats.summary())
        source.emit("end-of-stream")
        pipeline.set_state(Gst.State.NULL)
        try:
            stream.close()
        except OSError:
            pass
    return code


def send(args) -> int:
    """Handheld side: camera → H.264 → the computer that asked, until it hangs up or we are stopped."""
    peer_der = Path(args.peer_cert).read_bytes()
    tls = context(False, args.cert, args.key, peer_der)
    Gst = _gst()
    encoder, steps = sender_plan(args.target, _available(Gst))
    stream = None
    for address in args.address:
        try:
            raw = socket.create_connection((address, args.port), timeout=3)
            raw.settimeout(HANDSHAKE_TIMEOUT)
            stream = tls.wrap_socket(raw)
            check_peer(stream, peer_der)
            break
        except (OSError, ssl.SSLError, StreamError) as error:
            print(json.dumps({"dial": address, "error": str(error)[:120]}), file=sys.stderr, flush=True)
            stream = None
    if stream is None:
        _status(args, state="failed", error="unreachable")
        return 3
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    pipeline = build(Gst, steps)
    sink = pipeline.get_by_name("out")
    notice = _notify(args.computer)
    _status(args, state="streaming", encoder=encoder)
    stats, last_report = Stats(), time.monotonic()
    code = 0
    try:
        stream.sendall(encode_frame({"session": args.session, "kind": "camera", "codec": "h264", "width": WIDTH,
                                     "height": HEIGHT, "fps": FPS, "rotation": 0, "audio": None}))
        stream.settimeout(IDLE_TIMEOUT)
        pipeline.set_state(Gst.State.PLAYING)
        while not stopping.is_set():
            sample = sink.emit("try-pull-sample", Gst.SECOND // 2)
            if sample is None:
                error = _bus_error(Gst, pipeline)
                if error:
                    print(json.dumps({"error": error}), file=sys.stderr, flush=True)
                    code = 4
                    break
                continue
            buffer = sample.get_buffer()
            ok, info = buffer.map(Gst.MapFlags.READ)
            if not ok:
                continue
            try:
                data = bytes(info.data)
            finally:
                buffer.unmap(info)
            # The capture's wall-clock time: now, less how long ago (in running time) it was captured.
            clock = pipeline.get_clock()
            running = clock.get_time() - pipeline.get_base_time() if clock else 0
            captured_us = time.time_ns() // 1000 - max(0, running - buffer.pts) // 1000 if buffer.pts != Gst.CLOCK_TIME_NONE else 0
            key = not buffer.has_flags(Gst.BufferFlags.DELTA_UNIT)
            stream.sendall(encode_packet(VIDEO_KEY_FRAME if key else VIDEO_FRAME, captured_us, data))
            stats.add(captured_us)          # capture to sent: the handheld's own share of the delay
            if time.monotonic() - last_report > 5:
                last_report = time.monotonic()
                _status(args, state="streaming", encoder=encoder, **stats.summary())
    except (OSError, ssl.SSLError) as error:
        print(json.dumps({"ended": type(error).__name__}), file=sys.stderr, flush=True)
    finally:
        pipeline.set_state(Gst.State.NULL)
        try:
            stream.sendall(encode_packet(END_OF_STREAM, 0, b""))
        except (OSError, ssl.SSLError, ValueError):
            pass
        stream.close()
        _unnotify(notice)
        _status(args, state="ended", encoder=encoder)
    return code


def _status(args, **fields) -> None:
    """A small JSON file the managing process reads (and the CLI shows)."""
    if not getattr(args, "status", None):
        return
    path = Path(args.status)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"session": args.session, "at": int(time.time()), **fields}))
    os.replace(tmp, path)


def _notify(computer: str) -> int:
    """The handheld shows that its camera is in use (org.freedesktop.Notifications, no app needed)."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                              "Notify", GLib.Variant("(susssasa{sv}i)", (
                                  "Luma Connect", 0, "camera-web-symbolic", "Camera in use",
                                  f"{display_name(computer)} is using this device's camera.", [],
                                  {"urgency": GLib.Variant("y", 1), "resident": GLib.Variant("b", True),
                                   "category": GLib.Variant("s", "device")}, 0)),
                              GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 2000, None)
        return reply.unpack()[0]
    except Exception:  # noqa: BLE001 - no notification server: the stream still runs
        return 0


def _unnotify(notice: int) -> None:
    if not notice:
        return
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                      "CloseNotification", GLib.Variant("(u)", (notice,)), None, Gio.DBusCallFlags.NONE, 2000, None)
    except Exception:  # noqa: BLE001
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma_connect_sync.camera_media")
    roles = parser.add_subparsers(dest="role", required=True)
    for role in ("receive", "send"):
        p = roles.add_parser(role)
        p.add_argument("--session", required=True)
        p.add_argument("--cert", required=True)
        p.add_argument("--key", required=True)
        p.add_argument("--peer-cert", required=True, help="the peer's DER certificate, from its E2EE record")
        p.add_argument("--status")
    roles.choices["receive"].add_argument("--port", type=int, default=0)
    roles.choices["receive"].add_argument("--name", default="")
    roles.choices["send"].add_argument("--address", action="append", required=True)
    roles.choices["send"].add_argument("--port", type=int, required=True)
    roles.choices["send"].add_argument("--target", required=True, help="the PipeWire camera node (name or serial)")
    roles.choices["send"].add_argument("--computer", default="")
    args = parser.parse_args(argv)
    try:
        return receive(args) if args.role == "receive" else send(args)
    except Unavailable as error:
        _status(args, state="failed", error=error.code)
        print(json.dumps({"error": error.code}), file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
