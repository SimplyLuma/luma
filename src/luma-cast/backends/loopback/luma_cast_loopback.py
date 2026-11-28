#!/usr/bin/python3
# SPDX-License-Identifier: MPL-2.0
"""luma-cast-loopback: a receiver without a network, for tests and as a reference backend.

Implements org.projectluma.Cast1.Backend exactly as documented in
docs/architecture/luma-cast-backends.md. Every stream it receives is decoded
with GStreamer, so tests can look at the pixels the receiver would show.

Environment:
  LUMA_CAST_LOOPBACK_ENDPOINTS  JSON list of endpoint info dicts, each with "id"
                                (default: one "Loopback TV")
  LUMA_CAST_LOOPBACK_RECEIVER   JSON receiver capabilities for Connected
  LUMA_CAST_LOOPBACK_PROMPT     enter:<code> | show:<code> | confirm
  LUMA_CAST_LOOPBACK_OUT        directory for frames.csv and snapshots
Debug interface org.projectluma.Cast1.Loopback on the backend object:
  Snapshot(s path) -> (u width, u height)   decoded RGBA of the latest frame (.rgba + .png)
  GetStats() -> a{sv}
"""
from __future__ import annotations

import json
import os
import sys
import time

import gi

gi.require_version("Gio", "2.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from luma_cast import frames  # noqa: E402

BUS_NAME = os.environ.get("LUMA_CAST_LOOPBACK_BUS_NAME", "org.projectluma.Cast1.Backend.Loopback")
PATH = "/org/projectluma/Cast1/Backend"

EXTRA_XML = """
<node>
  <interface name="org.projectluma.Cast1.Loopback">
    <method name="Snapshot">
      <arg name="path" type="s" direction="in"/>
      <arg name="width" type="u" direction="out"/>
      <arg name="height" type="u" direction="out"/>
    </method>
    <method name="GetStats">
      <arg name="stats" type="a{sv}" direction="out"/>
    </method>
    <method name="DropEndpoint">
      <arg name="endpoint_id" type="s" direction="in"/>
    </method>
  </interface>
</node>
"""

DECODERS = {
    "h264": ["h264parse ! avdec_h264", "h264parse ! openh264dec"],
    "vp8": ["vp8dec"],
    "vp9": ["vp9dec"],
    "av1": ["av1parse ! dav1ddec", "av1parse ! av1dec"],
}


def decoder_chain(codec: str) -> str | None:
    for chain in DECODERS.get(codec, []):
        if all(Gst.ElementFactory.find(part.strip().split()[0]) for part in chain.split("!")):
            return chain
    return None
CAPS = {
    "h264": "video/x-h264,stream-format=byte-stream,alignment=au",
    "vp8": "video/x-vp8",
    "vp9": "video/x-vp9",
    "av1": "video/x-av1,stream-format=obu-stream,alignment=tu",
}


def load_node_info(name: str) -> Gio.DBusNodeInfo:
    here = os.path.dirname(os.path.abspath(__file__))
    for directory in (os.path.join(here, "..", "..", "data", "dbus"), "/usr/share/dbus-1/interfaces"):
        path = os.path.join(directory, name)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                return Gio.DBusNodeInfo.new_for_xml(handle.read())
    raise FileNotFoundError(name)


def to_vardict(values: dict) -> dict:
    out = {}
    for key, value in values.items():
        if isinstance(value, GLib.Variant):
            out[key] = value
        elif isinstance(value, bool):
            out[key] = GLib.Variant("b", value)
        elif isinstance(value, int):
            out[key] = GLib.Variant("u" if value >= 0 else "i", value)
        elif isinstance(value, float):
            out[key] = GLib.Variant("d", value)
        elif isinstance(value, str):
            out[key] = GLib.Variant("s", value)
        elif isinstance(value, list) and all(isinstance(v, str) for v in value):
            out[key] = GLib.Variant("as", value)
        elif key == "preferred-mode":
            out[key] = GLib.Variant("(uud)", (int(value[0]), int(value[1]), float(value[2])))
        elif key == "modes":
            out[key] = GLib.Variant("a(uud)", [(int(a), int(b), float(c)) for a, b, c in value])
    return out


class Receiver:
    """Decodes what a session sends and keeps the latest picture."""

    def __init__(self, out_dir: str | None, session_number: int) -> None:
        self.out_dir = out_dir
        self.number = session_number
        self.reader = frames.Reader()
        self.pipeline = None
        self.appsrc = None
        self.codec = None
        self.latest = None
        self.latest_size = (0, 0)
        self.video_frames = 0
        self.audio_frames = 0
        self.keyframes = 0
        self.formats = []
        self.latencies = []
        self.decode_latencies = []
        self.bytes = 0
        self.ended = False
        self._pending_capture = {}
        self.log = open(os.path.join(out_dir, f"frames-{session_number}.csv"), "w") if out_dir else None
        if self.log:
            self.log.write("kind,sequence,flags,pts_ns,capture_ns,received_ns,size\n")

    def feed(self, data: bytes) -> None:
        self.bytes += len(data)
        now = time.monotonic_ns()
        for frame in self.reader.feed(data):
            if self.log:
                self.log.write(f"{frame.kind},{frame.sequence},{frame.flags},{frame.pts},{frame.capture_time},"
                               f"{now},{len(frame.payload)}\n")
            if frame.kind == frames.KIND_FORMAT:
                description = frame.format()
                self.formats.append(description)
                if description.get("media") == "video":
                    self._setup_decoder(description)
            elif frame.kind == frames.KIND_VIDEO:
                self.video_frames += 1
                if frame.keyframe:
                    self.keyframes += 1
                if frame.capture_time:
                    self.latencies.append((now - frame.capture_time) / 1e6)
                if self.appsrc is not None:
                    buffer = Gst.Buffer.new_wrapped(frame.payload)
                    buffer.pts = frame.pts
                    if not frame.keyframe:
                        buffer.set_flags(Gst.BufferFlags.DELTA_UNIT)
                    self._pending_capture[frame.pts] = frame.capture_time
                    self.appsrc.emit("push-buffer", buffer)
            elif frame.kind == frames.KIND_AUDIO:
                self.audio_frames += 1
            elif frame.kind == frames.KIND_END:
                self.ended = True

    def _setup_decoder(self, description: dict) -> None:
        codec = description.get("codec")
        if codec == self.codec and self.pipeline is not None:
            return
        self.close_decoder()
        self.codec = codec
        chain = decoder_chain(codec)
        if chain is None:
            print(f"loopback: no decoder for {codec}", flush=True)
            return
        self.pipeline = Gst.parse_launch(
            f"appsrc name=src is-live=true format=time caps=\"{CAPS[codec]}\" ! {chain} ! videoconvert ! "
            "video/x-raw,format=RGBA ! appsink name=sink emit-signals=true sync=false max-buffers=2 drop=true")
        self.appsrc = self.pipeline.get_by_name("src")
        self.pipeline.get_by_name("sink").connect("new-sample", self._on_sample)
        self.pipeline.set_state(Gst.State.PLAYING)

    def _on_sample(self, sink):
        sample = sink.emit("pull-sample")
        buffer = sample.get_buffer()
        structure = sample.get_caps().get_structure(0)
        ok, info = buffer.map(Gst.MapFlags.READ)
        if ok:
            self.latest = bytes(info.data)
            self.latest_size = (structure.get_value("width"), structure.get_value("height"))
            buffer.unmap(info)
        capture = self._pending_capture.pop(buffer.pts, 0)
        if capture:
            self.decode_latencies.append((time.monotonic_ns() - capture) / 1e6)
        if len(self._pending_capture) > 256:
            self._pending_capture.clear()
        return Gst.FlowReturn.OK

    def snapshot(self, path: str) -> tuple[int, int]:
        if self.latest is None:
            return (0, 0)
        width, height = self.latest_size
        with open(path + ".rgba", "wb") as handle:
            handle.write(self.latest)
        with open(path + ".json", "w") as handle:
            json.dump({"width": width, "height": height, "format": "RGBA"}, handle)
        try:
            gi.require_version("GdkPixbuf", "2.0")
            from gi.repository import GdkPixbuf
            pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(self.latest), GdkPixbuf.Colorspace.RGB,
                                                     True, 8, width, height, width * 4)
            pixbuf.savev(path + ".png", "png", [], [])
        except Exception as error:
            print(f"loopback: png save failed: {error}", flush=True)
        return (width, height)

    def stats(self) -> dict:
        def median(values):
            values = sorted(values[-600:])
            return float(values[len(values) // 2]) if values else 0.0

        def p95(values):
            values = sorted(values[-600:])
            return float(values[int(len(values) * 0.95)]) if values else 0.0
        return {"video-frames": self.video_frames, "audio-frames": self.audio_frames, "keyframes": self.keyframes,
                "bytes": self.bytes, "latency-ms-median": median(self.latencies),
                "latency-ms-p95": p95(self.latencies), "decoded-latency-ms-median": median(self.decode_latencies),
                "decoded-latency-ms-p95": p95(self.decode_latencies),
                "formats": json.dumps(self.formats), "ended": self.ended,
                "width": self.latest_size[0], "height": self.latest_size[1]}

    def close_decoder(self) -> None:
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None
            self.appsrc = None

    def close(self) -> None:
        self.close_decoder()
        if self.log:
            self.log.close()
            self.log = None


class LoopbackSession:
    def __init__(self, backend: "LoopbackBackend", number: int, endpoint_id: str, options: dict) -> None:
        self.backend = backend
        self.number = number
        self.endpoint_id = endpoint_id
        self.options = options
        self.path = f"{PATH}/sessions/{number}"
        self.state = "connecting"
        self.receiver_caps = backend.receiver_caps()
        self.receiver: Receiver | None = None
        self.watch = 0
        self.fd = -1
        self.prompt = os.environ.get("LUMA_CAST_LOOPBACK_PROMPT", "")
        self.attempts = 0
        info = backend.node_info.lookup_interface("org.projectluma.Cast1.BackendSession")
        self.registration = backend.connection.register_object(self.path, info, self._on_call, self._on_get, None)

    def emit(self, name: str, signature: str, values: tuple) -> None:
        self.backend.connection.emit_signal(None, self.path, "org.projectluma.Cast1.BackendSession", name,
                                            GLib.Variant(signature, values) if signature else None)

    def begin(self) -> bool:
        if self.prompt:
            kind, _, code = self.prompt.partition(":")
            details = {"digits": GLib.Variant("u", len(code) or 4)}
            if kind == "show":
                details["code"] = GLib.Variant("s", code)
            self.state = "waiting"
            self.emit("AuthRequested", "(ssa{sv})", ("prompt-1", kind, details))
            if kind == "show" or kind == "confirm":
                GLib.timeout_add(800, self._connected)
        else:
            GLib.timeout_add(150, self._connected)
        return False

    def _connected(self) -> bool:
        if self.state in ("ended",):
            return False
        if self.state == "waiting" and self.prompt.startswith(("show", "confirm")):
            self.emit("AuthCancelled", "(ss)", ("prompt-1", "receiver"))
        self.state = "connected"
        self.emit("Connected", "(a{sv})", (to_vardict(self.receiver_caps),))
        return False

    def _on_get(self, connection, sender, path, interface, name):
        if name == "Endpoint":
            return GLib.Variant("s", self.endpoint_id)
        if name == "State":
            return GLib.Variant("s", self.state)
        if name == "Receiver":
            return GLib.Variant("a{sv}", to_vardict(self.receiver_caps) if self.state != "connecting" else {})
        return None

    def _on_call(self, connection, sender, path, interface, method, parameters, invocation):
        args = parameters.unpack()
        if method == "StartStream":
            stream = parameters.get_child_value(0)
            fd_list = invocation.get_message().get_unix_fd_list()
            fd_index = stream.lookup_value("fd", GLib.VariantType("h"))
            if fd_list is None or fd_index is None:
                invocation.return_dbus_error("org.projectluma.Cast1.Error.InvalidArgument", "fd missing")
                return
            self.fd = fd_list.get(fd_index.get_handle())
            os.set_blocking(self.fd, False)
            self.receiver = Receiver(self.backend.out_dir, self.number)
            self.backend.latest_receiver = self.receiver
            self.watch = GLib.unix_fd_add_full(GLib.PRIORITY_HIGH, self.fd, GLib.IOCondition.IN | GLib.IOCondition.HUP,
                                               self._on_readable)
            self.state = "streaming"
            print(f"loopback: session {self.number} streaming: {json.dumps(args[0], default=str)}", flush=True)
            invocation.return_value(None)
        elif method == "UpdateStream":
            print(f"loopback: session {self.number} update: {args[0]}", flush=True)
            invocation.return_value(None)
        elif method == "SubmitAuth":
            prompt_id, response = args
            if response.get("cancel"):
                invocation.return_value(None)
                self.end("", "cancelled")
                return
            expected = self.prompt.partition(":")[2]
            invocation.return_value(None)
            if response.get("code") == expected:
                GLib.timeout_add(100, self._connected)
            else:
                self.attempts += 1
                if self.attempts >= 3:
                    self.end("code-rejected", "three wrong codes")
                else:
                    self.emit("AuthRequested", "(ssa{sv})",
                              ("prompt-1", "enter", {"digits": GLib.Variant("u", len(expected)),
                                                     "retry": GLib.Variant("b", True)}))
        elif method in ("LoadMedia", "MediaControl"):
            invocation.return_dbus_error("org.projectluma.Cast1.Error.NotSupported", "loopback plays no media")
        elif method == "Stop":
            invocation.return_value(None)
            self.end("", "stopped")
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    def _on_readable(self, fd, condition) -> bool:
        try:
            data = os.read(fd, 1 << 20)
        except BlockingIOError:
            return True
        except OSError:
            data = b""
        if data:
            self.receiver.feed(data)
            return True
        self.watch = 0
        if self.state != "ended":
            print(f"loopback: session {self.number}: stream closed by core", flush=True)
        return False

    def end(self, code: str, message: str) -> None:
        if self.state == "ended":
            return
        self.state = "ended"
        if self.watch:
            GLib.source_remove(self.watch)
            self.watch = 0
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
        if self.receiver:
            print(f"loopback: session {self.number} ended ({code or 'clean'}): {self.receiver.stats()}", flush=True)
            if self.backend.out_dir:
                with open(os.path.join(self.backend.out_dir, f"stats-{self.number}.json"), "w") as handle:
                    json.dump(self.receiver.stats(), handle, indent=1)
        self.emit("Ended", "(ss)", (code, message))
        GLib.timeout_add_seconds(2, self._unregister)

    def _unregister(self) -> bool:
        self.backend.connection.unregister_object(self.registration)
        if self.receiver:
            self.receiver.close()
        return False


class LoopbackBackend:
    def __init__(self, connection: Gio.DBusConnection) -> None:
        self.connection = connection
        self.node_info = load_node_info("org.projectluma.Cast1.Backend.xml")
        self.out_dir = os.environ.get("LUMA_CAST_LOOPBACK_OUT")
        if self.out_dir:
            os.makedirs(self.out_dir, exist_ok=True)
        endpoints = json.loads(os.environ.get("LUMA_CAST_LOOPBACK_ENDPOINTS", "[]") or "[]")
        if not endpoints:
            endpoints = [{"id": "loopback-1", "name": "Loopback TV", "kind": "tv", "unique-id": "loopback-0001",
                          "mac-addresses": ["02:00:00:00:10:01"], "audio": True, "manufacturer": "Project Luma",
                          "model": "Loopback"}]
        self.endpoints = {e.pop("id"): e for e in endpoints}
        self.discovering = False
        self.sessions: dict[int, LoopbackSession] = {}
        self.next_session = 1
        self.latest_receiver: Receiver | None = None
        backend_info = self.node_info.lookup_interface("org.projectluma.Cast1.Backend")
        connection.register_object(PATH, backend_info, self._on_call, self._on_get, None)
        extra = Gio.DBusNodeInfo.new_for_xml(EXTRA_XML).lookup_interface("org.projectluma.Cast1.Loopback")
        connection.register_object(PATH, extra, self._on_debug_call, None, None)

    def receiver_caps(self) -> dict:
        caps = {"video-codecs": ["vp8", "h264", "vp9", "av1"], "preferred-mode": [1920, 1080, 60.0],
                "max-framerate": 60.0, "audio-codecs": ["opus", "pcm"], "audio-channels": 2,
                "min-bitrate": 500000, "max-bitrate": 20000000, "render-latency-ms": 40}
        caps.update(json.loads(os.environ.get("LUMA_CAST_LOOPBACK_RECEIVER", "{}") or "{}"))
        return caps

    def info_variant(self, info: dict) -> dict:
        values = {"protocol": "loopback", "sources": ["screen", "extend", "display", "app"]}
        values.update(info)
        out = {}
        for key, value in values.items():
            if isinstance(value, bool):
                out[key] = GLib.Variant("b", value)
            elif isinstance(value, str):
                out[key] = GLib.Variant("s", value)
            elif isinstance(value, list):
                out[key] = GLib.Variant("as", [str(v) for v in value])
            elif isinstance(value, int):
                out[key] = GLib.Variant("i", value)
        return out

    def emit(self, name: str, signature: str, values: tuple) -> None:
        self.connection.emit_signal(None, PATH, "org.projectluma.Cast1.Backend", name, GLib.Variant(signature, values))

    def _on_get(self, connection, sender, path, interface, name):
        if name == "Version":
            return GLib.Variant("u", 1)
        if name == "Protocols":
            return GLib.Variant("as", ["loopback"])
        if name == "Capabilities":
            return GLib.Variant("a{sv}", {"transports": GLib.Variant("as", ["fd"]),
                                          "video-codecs": GLib.Variant("as", ["h264", "vp8", "vp9", "av1"]),
                                          "audio-codecs": GLib.Variant("as", ["opus", "pcm"]),
                                          "media": GLib.Variant("b", False),
                                          "needs-wifi-direct": GLib.Variant("b", False),
                                          "max-sessions": GLib.Variant("u", 1)})
        if name == "Discovering":
            return GLib.Variant("b", self.discovering)
        if name == "Available":
            return GLib.Variant("b", True)
        if name == "UnavailableReason":
            return GLib.Variant("s", "")
        return None

    def _on_call(self, connection, sender, path, interface, method, parameters, invocation):
        args = parameters.unpack()
        if method == "StartDiscovery":
            self.discovering = True
            invocation.return_value(None)

            def announce():
                for endpoint_id, info in self.endpoints.items():
                    self.emit("EndpointAdded", "(sa{sv})", (endpoint_id, self.info_variant(info)))
                return False
            GLib.timeout_add(300, announce)
        elif method == "StopDiscovery":
            self.discovering = False
            invocation.return_value(None)
        elif method == "GetEndpoints":
            invocation.return_value(GLib.Variant("(a{sa{sv}})", ({k: self.info_variant(v)
                                                                   for k, v in self.endpoints.items()},)))
        elif method == "Connect":
            endpoint_id, options = args
            if endpoint_id not in self.endpoints:
                invocation.return_dbus_error("org.projectluma.Cast1.Error.NotFound", endpoint_id)
                return
            session = LoopbackSession(self, self.next_session, endpoint_id, options)
            self.sessions[session.number] = session
            self.next_session += 1
            invocation.return_value(GLib.Variant("(o)", (session.path,)))
            GLib.idle_add(session.begin)
        elif method == "ForgetEndpoint":
            invocation.return_value(None)
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    def _on_debug_call(self, connection, sender, path, interface, method, parameters, invocation):
        if method == "Snapshot":
            receiver = self.latest_receiver
            size = receiver.snapshot(parameters.unpack()[0]) if receiver else (0, 0)
            invocation.return_value(GLib.Variant("(uu)", size))
        elif method == "GetStats":
            receiver = self.latest_receiver
            stats = receiver.stats() if receiver else {}
            invocation.return_value(GLib.Variant("(a{sv})", (to_vardict(stats),)))
        elif method == "DropEndpoint":
            endpoint_id = parameters.unpack()[0]
            self.endpoints.pop(endpoint_id, None)
            self.emit("EndpointRemoved", "(s)", (endpoint_id,))
            invocation.return_value(None)


def main() -> int:
    Gst.init(None)
    loop = GLib.MainLoop()

    def acquired(connection, _name):
        print(f"loopback: ready on {BUS_NAME}", flush=True)

    holder = {}

    def bus_acquired(connection, _name):
        holder["backend"] = LoopbackBackend(connection)

    Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, bus_acquired, acquired,
                     lambda *a: loop.quit())
    GLib.unix_signal_add(GLib.PRIORITY_HIGH, 15, lambda: (loop.quit(), False)[1])
    loop.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
