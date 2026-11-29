# SPDX-License-Identifier: MPL-2.0
"""One cast: the org.projectluma.Cast1.Session object and everything it owns.

A session owns, and releases on every path out (Stop, receiver gone, error,
lock, service shutdown): the backend connection, the Mutter capture, the
pipeline and its socket, any display change (with its guard process), and the
default sound output switch.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from . import compose, displays, encoders, guard, journal
from .audio import CastSink, DefaultOutput
from .backends import BackendSession
from .dbus import CastError, ExportedObject
from .mutter import CaptureError, CaptureSession, Windows
from .pipeline import CastPipeline, FrameWriter, Plan
from .state import atomic_write, runtime_dir

SESSION_IFACE = "org.projectluma.Cast1.Session"

MESSAGES = {
    "no-answer": "{device} didn't answer. Make sure it's on and connected to this network.",
    "code-rejected": "{device} didn't accept the code. Try again.",
    "wifi-direct-busy": "Wi-Fi Direct isn't available while this network is in use; Luma will reconnect when you stop.",
    "wifi-direct-disabled": "Casting to {device} needs Wi-Fi Direct, which is turned off or not available on this computer.",
    "lost-connection": "The connection to {device} was lost.",
    "backend-failed": "Casting to {device} stopped unexpectedly. Try again.",
    "unsupported-source": "{device} can't show this. Try sharing the entire screen.",
    "locked": "Casting stopped when the screen locked.",
    "declined": "{device} declined the request.",
    "receiver-busy": "{device} is showing something else. Stop it there, then try again.",
    "capture-failed": "Luma couldn't capture the screen.",
    "app-closed": "The app you were sharing was closed.",
    "encoder-failed": "Luma couldn't encode video for {device}.",
}

SOFTWARE_MAX = (1920, 1080)
SOFTWARE_MAX_FPS = 30
HARDWARE_MAX = (3840, 2160)
RECONNECT_SECONDS = 20
REMOVE_AFTER_SECONDS = 10


def message_for(code: str, device: str) -> str:
    template = MESSAGES.get(code)
    if template is None:
        return "" if not code else f"Casting to {device} stopped. Try again."
    return template.format(device=device)


def _even(value: float) -> int:
    return max(2, int(round(value / 2)) * 2)


def output_size(receiver: dict, options: dict, hardware: bool) -> tuple[int, int, int]:
    """(width, height, fps) of the stream."""
    width = height = 0
    if options.get("resolution"):
        width, height = options["resolution"]
    else:
        mode = receiver.get("preferred-mode")
        if mode and mode[0] and mode[1]:
            width, height = int(mode[0]), int(mode[1])
    if not width or not height:
        width, height = 1920, 1080
    limit_w, limit_h = HARDWARE_MAX if hardware else SOFTWARE_MAX
    scale = min(1.0, limit_w / width, limit_h / height)
    width, height = _even(width * scale), _even(height * scale)
    fps = int(min(float(receiver.get("max-framerate") or 60), float(options.get("max-framerate") or 60), 60))
    if not hardware:
        fps = min(fps, SOFTWARE_MAX_FPS)
    return width, height, max(fps, 10)


def initial_bitrate(width: int, height: int, fps: int, receiver: dict) -> int:
    bits = int(width * height * fps * 0.1)
    low = int(receiver.get("min-bitrate") or 500_000)
    high = int(receiver.get("max-bitrate") or 20_000_000)
    return max(low, min(high, bits, 20_000_000))


class Session:
    def __init__(self, service, number: int, device, options: dict, owner: str) -> None:
        self.service = service
        self.connection = service.connection
        self.number = number
        self.token = uuid.uuid4().hex[:12]
        self.path = f"/org/projectluma/Cast1/sessions/{number}"
        self.device_id = device.id
        self.device_name = device.name
        self.device_kind = device.kind
        self.device = device
        self.owner = owner
        self.options = dict(options)
        self.state = "connecting"
        self.error_code = ""
        self.error_message = ""
        self.started_at = 0
        self.receiver: dict = {}
        self.endpoint = None
        self.backend_session: BackendSession | None = None
        self.capture: CaptureSession | None = None
        self.stream = None
        self.pipeline: CastPipeline | None = None
        self.writer: FrameWriter | None = None
        self.backend_socket: socket.socket | None = None
        self.stream_started = False
        self.prompt_id: str | None = None
        self.display_snapshot: dict | None = None
        self.guard_process: subprocess.Popen | None = None
        self.virtual_connector = ""
        self.captured_connectors: list[str] = []
        self.window_ids: list[int] = list(options.get("window-ids") or [])
        self.windows: Windows | None = None
        self.minimized = False
        self.audio_output = DefaultOutput()
        self.audio_node = ""
        self.cast_sink: CastSink | None = None  # one null sink per session, kept across Change()
        self.curtain_holders: dict[str, int] = {}
        self._curtain_watches: dict[str, int] = {}
        self.backend_stats: dict = {}
        self.stats: dict = {}
        self._stats_timer = 0
        self._reconnect_deadline = 0.0
        self.encoder = None
        self.width = self.height = self.fps = 0
        self.started_monotonic = 0.0
        self.exported = ExportedObject(
            self.connection, self.path, service.node_info, [SESSION_IFACE],
            {"Change": self._dbus_change, "Stop": self._dbus_stop, "SubmitCode": self._dbus_submit_code,
             "CancelPairing": self._dbus_cancel_pairing, "SetPrivacyCurtain": self._dbus_set_curtain,
             "MediaControl": self._dbus_media_control},
            self._get_property)

    # -- D-Bus ----------------------------------------------------------------------------------

    def _get_property(self, _interface, name):
        V = GLib.Variant
        o = self.options
        values = {
            "DeviceId": lambda: V("s", self.device_id),
            "DeviceName": lambda: V("s", self.device_name),
            "DeviceKind": lambda: V("s", self.device_kind),
            "State": lambda: V("s", self.state),
            "Source": lambda: V("s", o.get("source", "screen")),
            "Connector": lambda: V("s", self.virtual_connector or o.get("connector", "")),
            "AppId": lambda: V("s", o.get("app-id", "")),
            "Optimize": lambda: V("s", o.get("optimize", "local")),
            "Audio": lambda: V("s", o.get("audio", "local")),
            "ErrorCode": lambda: V("s", self.error_code),
            "ErrorMessage": lambda: V("s", self.error_message),
            "CapturedConnectors": lambda: V("as", self.captured_connectors),
            "PrivacyCurtain": lambda: V("b", bool(self.curtain_holders)),
            "WindowIds": lambda: V("at", [int(w) for w in self.window_ids]),
            "AudioOutput": lambda: V("s", self.audio_node if self.audio_output.active_name else ""),
            "Resolution": lambda: V("(uu)", (self.width, self.height)),
            "Framerate": lambda: V("d", float(self.fps)),
            "Codec": lambda: V("s", self.encoder.codec if self.encoder else ""),
            "HardwareEncoding": lambda: V("b", bool(self.encoder and self.encoder.hardware)),
            "StartedAt": lambda: V("x", int(self.started_at)),
            "Stats": lambda: V("a{sv}", _stats_variants(self.stats)),
            "Media": lambda: V("a{sv}", {}),
        }
        getter = values.get(name)
        return getter() if getter else None

    def notify(self, *names: str) -> None:
        self.exported.properties_changed(SESSION_IFACE, list(names))

    def _require_owner_or_unsandboxed(self, invocation) -> None:
        sender = invocation.get_sender()
        if sender != self.owner and self.service.is_sandboxed(sender):
            raise CastError("PermissionDenied", "This session belongs to another app.")

    def _dbus_change(self, invocation, options):
        self._require_owner_or_unsandboxed(invocation)
        self.change(self.service.parse_options(options, partial=True))

    def _dbus_stop(self, invocation):
        self._require_owner_or_unsandboxed(invocation)
        self.end("")

    def _dbus_submit_code(self, invocation, code):
        self._require_owner_or_unsandboxed(invocation)
        if self.state != "pairing" or not self.prompt_id or not self.backend_session:
            raise CastError("NotSupported", "No code was requested.")
        self.backend_session.submit_auth(self.prompt_id, {"code": GLib.Variant("s", code)})
        self.set_state("connecting")

    def _dbus_cancel_pairing(self, invocation):
        self._require_owner_or_unsandboxed(invocation)
        if self.prompt_id and self.backend_session:
            self.backend_session.submit_auth(self.prompt_id, {"cancel": GLib.Variant("b", True)})
        self.end("")

    def _dbus_set_curtain(self, invocation, active, reason):
        if self.service.is_sandboxed(invocation.get_sender()):
            raise CastError("PermissionDenied", "Sandboxed apps cannot control the privacy curtain.")
        self.set_curtain(invocation.get_sender(), bool(active), reason)

    def _dbus_media_control(self, invocation, action, arguments):
        raise CastError("NotSupported", "This session does not play media.")

    # -- state -------------------------------------------------------------------------------------

    def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.log(f"state {state}")
            self.notify("State")
            self.service.session_state_changed(self)

    def log(self, message: str) -> None:
        print(f"luma-cast: session {self.number} ({self.device_name}): {message}", flush=True)

    # -- connecting ------------------------------------------------------------------------------

    def begin(self) -> None:
        source = self.options.get("source", "screen")
        pinned = self.options.get("endpoint")
        if pinned:
            backend, _, endpoint_id = str(pinned).partition("/")
            self.endpoint = next((e for e in self.device.endpoints if e.backend == backend
                                  and e.endpoint_id == endpoint_id and source in e.sources()), None)
        else:
            self.endpoint = self.device.choose_endpoint(source)
        if self.endpoint is None:
            self.end("unsupported-source")
            return
        self._connect_backend()

    def _connect_backend(self) -> None:
        backend = self.service.backends.get(self.endpoint.backend)
        if backend is None:
            self.end("backend-failed")
            return
        handlers = {
            "Connected": self._on_connected, "AuthRequested": self._on_auth_requested,
            "AuthCancelled": self._on_auth_cancelled, "KeyframeRequested": self._on_keyframe_requested,
            "BitrateHint": self._on_bitrate_hint, "Stats": self._on_backend_stats, "Ended": self._on_backend_ended,
        }
        self.backend_session = BackendSession(self.service.backends, backend, self.endpoint.endpoint_id, handlers)
        want_audio = self.options.get("audio") == "receiver"
        self.backend_session.connect({
            "purpose": "stream", "session-id": self.token, "device-name": self.device_name,
            "sender-name": self.service.sender_name(), "want-audio": want_audio,
            # Backends that need Wi-Fi Direct end the session with wifi-direct-disabled when false
            "wifi-direct": self.service.settings_bool("allow-wifi-direct", True),
        }, on_error=self._on_connect_error)
        self.log(f"connecting through {self.endpoint.backend} ({self.endpoint.protocol})")

    def _on_connect_error(self, error) -> None:
        self.log(f"backend Connect failed: {error.message}")
        name = error.message or ""
        code = "backend-failed"
        if "NotFound" in name or "Unavailable" in name:
            code = "no-answer"
        elif "Busy" in name:
            code = "receiver-busy"
        self.service.registry.remember_failure(self.device_id, self.endpoint.protocol)
        self.end(code)

    def _on_auth_requested(self, prompt_id, kind, details) -> None:
        self.prompt_id = prompt_id
        mode = {"enter": "enter", "show": "show", "confirm": "confirm"}.get(kind, "enter")
        code = str(details.get("code", "")) if mode == "show" else ""
        digits = int(details.get("digits", len(code) or 4)) if mode != "confirm" else 0
        self.set_state("pairing")
        self.exported.emit(SESSION_IFACE, "CodeRequested", "(ssu)", (mode, code, digits))

    def _on_auth_cancelled(self, prompt_id, reason) -> None:
        if prompt_id == self.prompt_id:
            self.prompt_id = None
            if self.state == "pairing":
                self.set_state("connecting")

    def _on_connected(self, receiver) -> None:
        self.receiver = dict(receiver)
        self.prompt_id = None
        if self.state == "ended":
            return
        if self.stream_started and self.pipeline is not None:
            self._restart_handoff()  # reconnected after a backend loss
            return
        try:
            self._start_capture()
        except CaptureError as error:
            self.log(f"capture failed: {error}")
            self.end("capture-failed")
        except CastError as error:
            self.end(error.name)

    # -- capture and pipeline --------------------------------------------------------------------

    def _choose_encoder(self):
        codecs = [str(c) for c in self.receiver.get("video-codecs", ["vp8", "h264"])]
        allow_hw = self.service.settings_bool("hardware-encoding", True)
        encoder = encoders.choose(codecs, allow_hw)
        journal.encoder_chosen(self, dict(encoders.last_choice))
        if encoder is None:
            raise CastError("encoder-failed", "no encoder for " + ",".join(codecs))
        return encoder

    def _start_capture(self) -> None:
        self.encoder = self._choose_encoder()
        receiver_opts = dict(self.options)
        receiver_opts["max-framerate"] = min(int(self.options.get("max-framerate") or 60),
                                             int(self.service.settings_uint("max-framerate", 60)))
        self.width, self.height, self.fps = output_size(self.receiver, receiver_opts, self.encoder.hardware)
        source = self.options.get("source", "screen")
        self.capture = CaptureSession(self.connection)
        self.capture.on_closed = lambda: self._on_capture_closed()
        plan_kwargs = {}
        if source in ("screen", "display"):
            config = displays.DisplayConfig(self.connection)
            state = config.state()
            connector = self.options.get("connector") or self._primary_connector(state)
            if connector not in state.monitors:
                raise CastError("unsupported-source", f"no monitor {connector}")
            self.options["connector"] = connector
            if self.options.get("optimize") == "receiver":
                self._optimize_for_receiver(config, state, connector)
                state = config.state()
            monitor = state.monitors[connector]
            mode = monitor.current_mode()
            lm = state.logical_for(connector)
            plan_kwargs.update(source_width=mode.width if mode else self.width,
                               source_height=mode.height if mode else self.height)
            if lm and lm.transform % 2 == 1 and mode:
                plan_kwargs.update(source_width=mode.height, source_height=mode.width)
            self.stream = self.capture.record_monitor(connector, self.options.get("cursor", True))
            self.captured_connectors = [connector]
            mode_name = "monitor"
        elif source == "extend":
            config = displays.DisplayConfig(self.connection)
            before = config.state()
            self._take_snapshot(before)
            self.stream = self.capture.record_virtual(self.width, self.height, float(self.fps),
                                                      self.options.get("cursor", True))
            mode_name = "virtual"
            self._known_connectors = set(before.monitors)
        elif source == "app":
            window_id = self._resolve_window()
            if window_id is None:
                raise CastError("unsupported-source", "no window to share")
            self.window_ids = [window_id] + [w for w in self.window_ids if w != window_id]
            self.stream = self.capture.record_window(window_id, self.options.get("cursor", True))
            self.captured_connectors = []
            mode_name = "window"
            self._watch_windows()
        else:
            raise CastError("unsupported-source", source)
        self.capture.start()
        self.notify("CapturedConnectors", "Connector", "WindowIds", "Resolution", "Framerate", "Codec",
                    "HardwareEncoding", "Optimize")
        self.stream.when_ready(lambda stream: self._on_stream_ready(stream, mode_name, plan_kwargs))

    def _primary_connector(self, state: displays.State) -> str:
        primary = state.primary()
        if primary is None:
            raise CastError("capture-failed", "no monitors")
        return primary.connectors[0]

    def _resolve_window(self) -> int | None:
        if self.window_ids:
            return int(self.window_ids[0])
        app_id = self.options.get("app-id", "")
        windows = Windows(self.connection)
        listed = windows.list()
        if not listed:
            return None
        wanted = app_id[:-8] if app_id.endswith(".desktop") else app_id
        candidates = [(wid, info) for wid, info in listed.items()
                      if str(info.get("app-id", "")).removesuffix(".desktop") == wanted]
        if not candidates:
            return None
        candidates.sort(key=lambda item: (not item[1].get("has-focus", False), item[1].get("is-hidden", False)))
        return candidates[0][0]

    def _take_snapshot(self, state: displays.State) -> None:
        if self.display_snapshot is not None:
            return
        self.display_snapshot = displays.snapshot(state, {self.virtual_connector} - {""})
        atomic_write(guard.restore_path(), displays.dumps(self.display_snapshot))
        self._arm_guard()

    def _arm_guard(self) -> None:
        if self.guard_process is not None and self.guard_process.poll() is None:
            return
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [os.path.dirname(os.path.dirname(__file__)),
                                                          env.get("PYTHONPATH", "")]))
        self.guard_process = subprocess.Popen(
            [sys.executable, "-m", "luma_cast.guard"], stdin=subprocess.PIPE, env=env,
            start_new_session=True, close_fds=True)
        self.log(f"display guard armed (pid {self.guard_process.pid})")

    def _restore_displays(self) -> None:
        if self.display_snapshot is None:
            return
        try:
            restored = displays.DisplayConfig(self.connection).restore(self.display_snapshot)
            self.log("displays restored" if restored else "displays already as before")
        except Exception as error:
            self.log(f"display restore failed: {error}; the guard will retry")
            return  # leave the file and let the guard (EOF) try
        guard.restore_path().unlink(missing_ok=True)
        self.display_snapshot = None
        if self.guard_process is not None:
            try:
                self.guard_process.stdin.write(b"disarm\n")
                self.guard_process.stdin.flush()
                self.guard_process.stdin.close()
            except OSError:
                pass
            self.guard_process = None

    def _optimize_for_receiver(self, config: displays.DisplayConfig, state: displays.State, connector: str) -> None:
        receiver_w, receiver_h = self.width, self.height
        mode = displays.choose_mode_for_receiver(state.monitors[connector], receiver_w, receiver_h)
        if mode is None:
            self.log("optimize: the laptop already has the receiver's shape")
            return
        self._take_snapshot(state)
        try:
            logical, properties = displays.optimized_arguments(state, connector, mode)
            config.apply(state.serial, logical, properties)
            self.log(f"optimize: {connector} now {mode.width}x{mode.height}@{mode.refresh:.2f}")
        except Exception as error:
            self.log(f"optimize failed ({error}); continuing letterboxed")
            self.options["optimize"] = "local"
            self._restore_displays()

    def _place_virtual_monitor(self, attempt: int = 0) -> bool:
        try:
            config = displays.DisplayConfig(self.connection)
            state = config.state()
        except Exception as error:
            self.log(f"extend: cannot read displays: {error}")
            return False
        new = [c for c in state.monitors if c not in getattr(self, "_known_connectors", set())]
        if not new:
            if attempt < 30:
                GLib.timeout_add(100, lambda: self._place_virtual_monitor(attempt + 1))
            return False
        connector = new[0]
        self.virtual_connector = connector
        self.captured_connectors = [connector]
        if self.display_snapshot is not None:
            self.display_snapshot["exclude"] = [connector]
            atomic_write(guard.restore_path(), displays.dumps(self.display_snapshot))
        self.notify("Connector", "CapturedConnectors")
        arguments = displays.extend_arguments(state, connector)
        if arguments is not None:
            logical, properties = arguments
            try:
                config.apply(state.serial, logical, properties)
                self.log(f"extend: {connector} placed right of the primary monitor")
            except Exception as error:
                self.log(f"extend: placement refused: {error}")
        return False

    def _on_stream_ready(self, stream, mode_name: str, plan_kwargs: dict) -> None:
        if self.state == "ended":
            return
        if mode_name == "virtual":
            self._place_virtual_monitor()
        audio = None
        if self.options.get("audio") == "receiver":
            audio = encoders.choose_audio([str(c) for c in self.receiver.get("audio-codecs", [])])
        self.audio_node = f"luma_cast.{self.token}"
        if audio is not None:
            if self.cast_sink is None:
                self.cast_sink = CastSink(self.audio_node, self.device_name)
            if not self.cast_sink.start():
                self.log("could not create the sound output for the cast; casting without sound")
                audio = None
            elif self.started_at and self.audio_output.active_name != self.audio_node:
                # Sound was turned on for a cast already streaming: move the default output now
                # (a first cast does this on its first frame).
                GLib.idle_add(lambda: (self._switch_audio(), False)[1])
        elif self.cast_sink is not None:
            self.cast_sink.stop()
        monitor_scale = 1.0
        try:
            state = displays.DisplayConfig(self.connection).state()
            primary = state.primary()
            monitor_scale = primary.scale if primary else 1.0
        except Exception:
            pass
        latency = int(self.receiver.get("render-latency-ms") or 0)
        plan = Plan(
            mode=mode_name, node_id=stream.node_id, width=self.width, height=self.height, framerate=self.fps,
            encoder=self.encoder, bitrate=initial_bitrate(self.width, self.height, self.fps, self.receiver),
            audio=audio, audio_node_name=self.audio_node, audio_description=self.device_name,
            audio_offset_ns=int(self.service.audio_offset_ms(self.device_id)) * 1_000_000,
            monitor_scale=monitor_scale, scheme=compose.color_scheme(), app_id=self.options.get("app-id", ""),
            cursor=self.options.get("cursor", True), **plan_kwargs)
        self.log(f"stream node {stream.node_id}: {self.width}x{self.height}@{self.fps} {self.encoder.element}"
                 f"{' + ' + audio.codec if audio else ''}, receiver latency {latency} ms")
        if self.writer is None:
            core_end, backend_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            core_end.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
            self.writer = FrameWriter(core_end)
            self.backend_socket = backend_end
        try:
            self.pipeline = CastPipeline(plan, self.writer, on_error=self._on_pipeline_error,
                                         on_first_frame=self._on_first_frame)
        except Exception as error:
            self.log(f"pipeline construction failed: {error}")
            self.end("encoder-failed")
            return
        self._prepare_curtain()
        if not self.stream_started:
            self._start_handoff(plan)
        else:
            self.backend_session.update_stream(self._stream_description(plan))
            self._start_pipeline()

    def _stream_description(self, plan: Plan) -> dict:
        V = GLib.Variant
        video = {"codec": V("s", plan.encoder.codec), "width": V("u", plan.width), "height": V("u", plan.height),
                 "framerate-num": V("u", plan.framerate), "framerate-den": V("u", 1),
                 "bitrate": V("u", plan.bitrate), "keyframe-interval-ms": V("u", plan.keyframe_ms)}
        stream = {"transport": V("s", "fd"), "video": V("a{sv}", video), "latency-target-ms": V("u", 150)}
        if plan.audio is not None:
            stream["audio"] = V("a{sv}", {"codec": V("s", plan.audio.codec), "rate": V("u", 48000),
                                          "channels": V("u", 2)})
        return stream

    def _start_handoff(self, plan: Plan) -> None:
        description = self._stream_description(plan)
        fd = self.backend_socket.fileno()

        def done(ok, error):
            if self.backend_socket is not None:
                self.backend_socket.close()  # the backend has its own duplicate now
                self.backend_socket = None
            if not ok:
                self.log(f"StartStream refused: {error.message if error else ''}")
                self.end("backend-failed")
                return
            self.stream_started = True
            self._start_pipeline()
        self.backend_session.start_stream(description, fd, done)

    def _restart_handoff(self) -> None:
        """After a backend came back: a new socket, the same pipeline, a keyframe."""
        core_end, backend_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        old = self.writer
        self.writer = FrameWriter(core_end)
        self.backend_socket = backend_end
        if self.pipeline is not None:
            self.writer.need_keyframe = old.need_keyframe if old else None
            self.pipeline.writer = self.writer
        if old:
            old.close()
        description = self._stream_description(self.pipeline.plan)

        def done(ok, error):
            if self.backend_socket is not None:
                self.backend_socket.close()
                self.backend_socket = None
            if not ok:
                self.end("backend-failed")
                return
            self.writer.write_format(self.pipeline.video_format())
            self.pipeline.force_keyframe()
            self.set_state("streaming")
        self.backend_session.start_stream(description, backend_end.fileno(), done)

    def _start_pipeline(self) -> None:
        try:
            self.pipeline.start()
        except Exception as error:
            self.log(f"pipeline failed to start: {error}")
            self.end("encoder-failed")
            return
        if not self._stats_timer:
            self._stats_timer = GLib.timeout_add_seconds(1, self._update_stats)
        if self.options.get("source") == "app":
            GLib.idle_add(self._sync_windows)

    def _prepare_curtain(self) -> None:
        pipeline = self.pipeline
        width, height = self.width, self.height

        def work():
            try:
                image = compose.render_curtain(width, height)
            except Exception as error:
                self.log(f"curtain render failed: {error}")
                return
            GLib.idle_add(lambda: (pipeline.load_curtain(image), False)[1])
        threading.Thread(target=work, daemon=True).start()

    def _on_first_frame(self) -> None:
        if self.state in ("ended",):
            return
        if not self.started_at:
            self.started_at = int(time.time() * 1_000_000)
            self.started_monotonic = time.monotonic()
            self.notify("StartedAt")
            journal.session_started(self)
            self.service.registry.remember_cast(self.device_id, self.options, self.endpoint.protocol)
            self.service.save_state()
            if self.pipeline and self.pipeline.plan.audio is not None:
                self._switch_audio()
        self.set_state("streaming")

    def _switch_audio(self) -> None:
        node = self.audio_node

        def work():
            ok = self.audio_output.switch_to(node)
            GLib.idle_add(lambda: (self.log("sound now plays on the receiver" if ok else
                                            "could not make the cast the sound output"),
                                   self.notify("AudioOutput"), False)[-1])
        threading.Thread(target=work, daemon=True).start()

    def _on_pipeline_error(self, message: str, debug: str) -> None:
        self.log(f"pipeline error: {message}")
        if debug:
            self.log(debug.splitlines()[0][:300])
        if "videosrc" in message or "pipewire" in message.lower():
            self.end("capture-failed" if self.options.get("source") != "app" else "app-closed")
        else:
            self.end("encoder-failed")

    def _on_capture_closed(self) -> None:
        if self.state != "ended":
            self.log("Mutter closed the capture")
            self.end("app-closed" if self.options.get("source") == "app" else "capture-failed")

    # -- app sharing: follow the app -----------------------------------------------------------

    def _watch_windows(self) -> None:
        if self.windows is None:
            self.windows = Windows(self.connection)
            self.windows.watch(lambda: GLib.idle_add(self._sync_windows))
            # Introspect signals only windows appearing and going; minimizing and focus
            # changes are noticed by a light poll while an app is being shared.
            self._windows_poll = GLib.timeout_add(700, lambda: (self._sync_windows(), self.windows is not None)[1])

    def _sync_windows(self) -> bool:
        if self.windows is None or self.pipeline is None or self.state == "ended":
            return False
        listed = self.windows.list()
        if listed is None:
            return False
        current = self.window_ids[0] if self.window_ids else None
        info = listed.get(current)
        app_id = self.options.get("app-id") or (str(info.get("app-id", "")) if info else "")
        if app_id and not self.options.get("app-id"):
            self.options["app-id"] = app_id
            self.notify("AppId")
        same_app = {wid: i for wid, i in listed.items()
                    if app_id and str(i.get("app-id", "")).removesuffix(".desktop") == app_id.removesuffix(".desktop")}
        focused = next((wid for wid, i in same_app.items() if i.get("has-focus")), None)
        if info is None:
            replacement = focused or next((wid for wid, i in same_app.items() if not i.get("is-hidden")), None)
            if replacement is None:
                self.end("app-closed")
                return False
            self._switch_window(replacement)
            return False
        if focused is not None and focused != current:
            self._switch_window(focused)
            return False
        hidden = bool(info.get("is-hidden", False))
        if hidden != self.minimized:
            self.minimized = hidden
            name = compose.app_name(app_id) or str(info.get("title", "")) or "The app"
            self.pipeline.set_placeholder(hidden, lambda: compose.render_placeholder(
                self.width, self.height, app_id, name, "is minimized", self.pipeline.plan.scheme))
            self.log("shared app minimized: placeholder shown" if hidden else "shared app restored")
        return False

    def _switch_window(self, window_id: int) -> None:
        self.log(f"following window {window_id}")
        self.window_ids = [window_id] + [w for w in self.window_ids if w != window_id]
        self.change({"window-ids": self.window_ids}, remember=False, _internal=True)

    # -- curtain -----------------------------------------------------------------------------------

    def set_curtain(self, sender: str, active: bool, reason: str) -> None:
        count = self.curtain_holders.get(sender, 0) + (1 if active else -1)
        if count > 0:
            self.curtain_holders[sender] = count
            if sender not in self._curtain_watches:
                self._curtain_watches[sender] = Gio.bus_watch_name_on_connection(
                    self.connection, sender, Gio.BusNameWatcherFlags.NONE, None,
                    lambda *a, s=sender: self._curtain_holder_vanished(s))
        else:
            self.curtain_holders.pop(sender, None)
            watch = self._curtain_watches.pop(sender, None)
            if watch:
                Gio.bus_unwatch_name(watch)
        self._apply_curtain()
        journal.curtain(self, active, reason)

    def _curtain_holder_vanished(self, sender: str) -> None:
        if self.curtain_holders.pop(sender, None):
            self.log("privacy curtain holder left the bus; curtain dropped")
        watch = self._curtain_watches.pop(sender, None)
        if watch:
            Gio.bus_unwatch_name(watch)
        self._apply_curtain()

    def _apply_curtain(self) -> None:
        if self.pipeline is not None:
            self.pipeline.set_curtain(bool(self.curtain_holders))
        self.notify("PrivacyCurtain")

    # -- backend events ---------------------------------------------------------------------------

    def _on_keyframe_requested(self) -> None:
        if self.pipeline:
            self.pipeline.force_keyframe()

    def _on_bitrate_hint(self, bits) -> None:
        if not self.pipeline:
            return
        low = int(self.receiver.get("min-bitrate") or 300_000)
        high = int(self.receiver.get("max-bitrate") or 20_000_000)
        now = time.monotonic()
        if now - getattr(self, "_last_bitrate_change", 0) < 0.5:
            return
        self._last_bitrate_change = now
        self.pipeline.set_bitrate(max(low, min(high, int(bits))))

    def _on_backend_stats(self, stats) -> None:
        self.backend_stats = dict(stats)

    def _on_backend_ended(self, code, message) -> None:
        self.log(f"backend ended: {code or 'normally'} {message}")
        if code in ("no-answer", "backend-failed", "lost-connection") and self.endpoint:
            self.service.registry.remember_failure(self.device_id, self.endpoint.protocol)
        self.end(code or "")

    def backend_lost(self) -> bool:
        """The backend's process vanished. True if this session will try to reconnect."""
        if self.state == "ended":
            return False
        if self.state != "streaming" or self._reconnect_deadline:
            self.end("backend-failed")
            return False
        self._reconnect_deadline = time.monotonic() + RECONNECT_SECONDS
        self.set_state("reconnecting")
        if self.backend_session:
            self.backend_session.close()
        GLib.timeout_add(1000, self._try_reconnect)
        return True

    def _try_reconnect(self) -> bool:
        if self.state != "reconnecting":
            return False
        if time.monotonic() > self._reconnect_deadline:
            self.end("backend-failed")
            return False
        backend = self.service.backends.get(self.endpoint.backend)
        if backend is None or backend.owner is None:
            self.service.backends._activate(backend) if backend else None
            return True
        self._connect_backend()
        return False

    # -- change and end -------------------------------------------------------------------------

    def change(self, options: dict, remember: bool = True, _internal: bool = False) -> None:
        if self.state == "ended":
            raise CastError("NotSupported", "The session has ended.")
        before = dict(self.options)
        merged = dict(self.options)
        merged.update(options)
        if merged.get("source") == "app" and not (merged.get("app-id") or merged.get("window-ids")):
            raise CastError("InvalidArgument", "Sharing an app needs app-id or window-ids.")
        if "window-ids" in options:
            self.window_ids = [int(w) for w in options["window-ids"]]
        if "app-id" in options and "window-ids" not in options:
            self.window_ids = []
        self.options = merged
        capture_keys = ("source", "connector", "app-id", "window-ids", "optimize", "cursor")
        needs_capture = any(before.get(k) != merged.get(k) for k in capture_keys)
        audio_changed = before.get("audio") != merged.get("audio")
        if remember and not _internal and self.started_at:
            self.service.registry.remember_cast(self.device_id, self.options, self.endpoint.protocol)
            self.service.save_state()
        if not (needs_capture or audio_changed):
            return
        if not self.stream_started:
            return  # still connecting: the new options apply when capture starts
        self.log(f"changing to {merged.get('source')} (optimize {merged.get('optimize')}, audio {merged.get('audio')})")
        self._teardown_capture(restore_displays=before.get("optimize") != merged.get("optimize")
                               or before.get("source") != merged.get("source")
                               or before.get("connector") != merged.get("connector"))
        if audio_changed and merged.get("audio") != "receiver":
            # Sound moves back to this computer. When sound stays on the receiver the
            # default output and the session's sink are kept across the change.
            self.audio_output.restore()
            if self.cast_sink is not None:
                self.cast_sink.stop()
        try:
            self._start_capture()
        except (CaptureError, CastError) as error:
            self.log(f"change failed: {error}")
            self.end("capture-failed")
        self.notify("Source", "Connector", "AppId", "Optimize", "Audio", "WindowIds")

    def _teardown_capture(self, restore_displays: bool = True) -> None:
        if self._stats_timer:
            GLib.source_remove(self._stats_timer)
            self._stats_timer = 0
        if self.pipeline is not None:
            self.pipeline.stop()
            self.pipeline = None
        if self.capture is not None:
            self.capture.stop()
            self.capture = None
        if self.windows is not None:
            self.windows.unwatch()
            self.windows = None
        if getattr(self, "_windows_poll", 0):
            GLib.source_remove(self._windows_poll)
            self._windows_poll = 0
        self.minimized = False
        if restore_displays:
            self._restore_displays()
        self.virtual_connector = ""
        self.captured_connectors = []

    def end(self, code: str, message: str | None = None) -> None:
        if self.state == "ended":
            return
        self.error_code = code or ""
        self.error_message = message if message is not None else message_for(self.error_code, self.device_name)
        self._teardown_capture(restore_displays=True)
        self.audio_output.restore()
        if self.cast_sink is not None:
            self.cast_sink.stop()
            self.cast_sink = None
        if self.writer is not None:
            self.writer.close()
            self.writer = None
        if self.backend_socket is not None:
            self.backend_socket.close()
            self.backend_socket = None
        if self.backend_session is not None:
            self.backend_session.stop()
        for watch in self._curtain_watches.values():
            Gio.bus_unwatch_name(watch)
        self._curtain_watches.clear()
        self.curtain_holders.clear()
        journal.session_ended(self)
        self.notify("ErrorCode", "ErrorMessage", "CapturedConnectors", "Connector", "AudioOutput")
        self.set_state("ended")
        self.exported.emit(SESSION_IFACE, "Ended", "(ss)", (self.error_code, self.error_message))
        GLib.timeout_add_seconds(REMOVE_AFTER_SECONDS, self._remove)

    def _remove(self) -> bool:
        self.exported.unregister()
        self.service.session_removed(self)
        return False

    def _update_stats(self) -> bool:
        if self.pipeline is None:
            self._stats_timer = 0
            return False
        stats = self.pipeline.stats()
        for key in ("sent-bitrate", "receiver-latency-ms", "round-trip-ms", "packet-loss"):
            if key in self.backend_stats:
                stats[key] = self.backend_stats[key]
        self.stats = stats
        self.notify("Stats")
        return True


def _stats_variants(stats: dict) -> dict:
    types = {"framerate": "d", "frames-dropped": "t", "bitrate": "u", "sent-bitrate": "u", "latency-ms": "u",
             "receiver-latency-ms": "u", "round-trip-ms": "u", "packet-loss": "d", "encoder": "s",
             "cpu-percent": "d", "audio-offset-ms": "i"}
    result = {}
    for key, value in stats.items():
        signature = types.get(key)
        if signature is None:
            continue
        if signature in ("u", "t"):
            value = max(0, int(value))
        elif signature == "i":
            value = int(value)
        elif signature == "d":
            value = float(value)
        result[key] = GLib.Variant(signature, value)
    return result
