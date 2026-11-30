#!/usr/bin/python3 -sP
# SPDX-License-Identifier: MPL-2.0
"""luma-cast-googlecast: the Google Cast backend for Luma Cast (ADR-034).

Implements org.projectluma.Cast1.Backend (docs/architecture/luma-cast-backends.md)
on the shared helper `luma_cast_backend` (package luma-cast-backend-common),
which owns the bus name, object export, typed dictionaries, descriptor hand-off,
the core-only caller rule and the idle exit. This module adds discovery and the
Google Cast session. Each session runs the protocol in
`luma-cast-googlecast-sender`, a small program built on Open Screen's libcast
(BSD-3-Clause). The sender does:

1. TLS on port 8009;
2. Cast device authentication against Google's Cast root and CRL;
3. LAUNCH of the Cast Streaming receiver app;
4. OFFER/ANSWER;
5. RTP streaming of the frames the core encoded.

Protocol failures therefore stay in a child process.

Control channel between this process and the sender (a SOCK_STREAM socketpair
on the sender's fd $LUMA_CAST_CONTROL_FD), one JSON object per line.

Backend to sender:

- `{"cmd": "stream", "codec": "h264", "width": 1920, "height": 1080, "fps": 60,
  "bitrate": 8000000, "audio": "opus"|"", "latency-ms": 150}`, with the LCF1
  frame socket attached as SCM_RIGHTS;
- `{"cmd": "update", ...same keys...}`;
- `{"cmd": "stop"}`.

Sender to backend:

- `{"event": "connected", "receiver": {...}}`;
- `{"event": "streaming"}`;
- `{"event": "keyframe"}`;
- `{"event": "bitrate", "bps": N}`;
- `{"event": "stats", ...}`;
- `{"event": "ended", "code": "", "message": ""}`.

Discovery is passive mDNS (`_googlecast._tcp`). Nothing connects to a receiver
until the core calls Probe (one GET of the receiver's setup info, port 8008 or
8443) or Connect.

Environment for tests only, ignored unless LUMA_CAST_GOOGLECAST_TESTING=1:

- `LUMA_CAST_GOOGLECAST_TRUST_STORE`: a PEM root to trust instead of Google's Cast root;
- `LUMA_CAST_GOOGLECAST_ENDPOINTS`: a JSON list of static endpoints `{"id","name","address","port"}`;
- `LUMA_CAST_GOOGLECAST_SENDER`: the path of the sender program.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib  # noqa: E402

from luma_cast_backend import netprobe, routecaps  # noqa: E402
from luma_cast_backend.service import Backend, BackendSession, DBusError  # noqa: E402

log = logging.getLogger("luma-cast-googlecast")

BUS_NAME = "org.projectluma.Cast1.Backend.GoogleCast"
SERVICE_TYPE = "_googlecast._tcp.local."
CAST_PORT = 8009
STOP_GRACE_MS = 2000

# Cast device capability bits (TXT "ca").
CA_VIDEO_OUT = 1 << 0
CA_AUDIO_OUT = 1 << 2
CA_MULTIZONE_GROUP = 1 << 5

TESTING = os.environ.get("LUMA_CAST_GOOGLECAST_TESTING") == "1"

SENDER_ERRORS = {"no-answer", "declined", "receiver-busy", "lost-connection", "unsupported-source",
                 "backend-failed"}


def sender_path() -> str:
    if TESTING and os.environ.get("LUMA_CAST_GOOGLECAST_SENDER"):
        return os.environ["LUMA_CAST_GOOGLECAST_SENDER"]
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "luma-cast-googlecast-sender"),
                      "/usr/libexec/luma-cast/luma-cast-googlecast-sender"):
        if os.access(candidate, os.X_OK):
            return candidate
    return "/usr/libexec/luma-cast/luma-cast-googlecast-sender"


# -- endpoint info ---------------------------------------------------------------------------

def classify(model: str, capabilities: int) -> str:
    lowered = model.lower()
    if any(word in lowered for word in ("hub", "nest", "home max", "display")):
        return "speaker-display"
    if capabilities & CA_VIDEO_OUT:
        return "tv"
    return "unknown"


def endpoint_from_txt(txt: Dict[str, str], addresses: List[str], hostname: str, port: int,
                      interface: str = "") -> Optional[tuple]:
    """Turns one resolved _googlecast._tcp record into (endpoint_id, info), or None to skip it.

    Groups and audio-only speakers are skipped: they cannot show a screen.
    """
    unique = (txt.get("id") or "").strip().lower()
    name = (txt.get("fn") or "").strip()
    if not unique or not name:
        return None
    try:
        capabilities = int(txt.get("ca") or "0")
    except ValueError:
        capabilities = 0
    if capabilities & CA_MULTIZONE_GROUP or not capabilities & CA_VIDEO_OUT:
        return None
    model = (txt.get("md") or "").strip()
    info = {
        "protocol": "googlecast",
        "name": name,
        "unique-id": unique,
        "addresses": sorted(set(addresses)),
        "hostname": hostname,
        "model": model,
        "manufacturer": "Google" if model.lower().startswith(("chromecast", "google", "nest")) else "",
        "kind": classify(model, capabilities),
        "sources": ["screen", "extend", "display", "app"],
        "audio": bool(capabilities & CA_AUDIO_OUT),
        "latency-class": "realtime",
        "may-ask-for-code": False,
        "port": port,
        "ca": capabilities,
    }
    if interface:
        info["interface"] = interface
    return unique, info


EUREKA_PARAMS = "name,mac_address,device_info"


def probe_from_eureka(data: Dict[str, Any], capabilities: int) -> Dict[str, Any]:
    """Probe answer from /setup/eureka_info and the TXT `ca` bits (contract section 2a).

    Cast streaming (Open Screen) negotiates codecs and size per session, so the
    probe reports what the receiver says about itself, not a resolution.
    """
    device = data.get("device_info") or {}
    flags = device.get("capabilities") or {}
    video = bool(capabilities & CA_VIDEO_OUT)
    if "display_supported" in flags:
        video = video and bool(flags["display_supported"])
    result: Dict[str, Any] = {
        "modes": ["mirror", "extend", "window", "media"] if video else [],
        "audio": bool(capabilities & CA_AUDIO_OUT), "pairing": "none", "latency": "low",
        "video_codecs": ["h264", "vp8", "vp9", "av1"] if video else [], "audio_codecs": ["opus"],
        "probed": "queried",
    }
    for key, field in (("manufacturer", "manufacturer"), ("model", "model_name")):
        if device.get(field):
            result[key] = str(device[field])
    mac = str(data.get("mac_address") or device.get("mac_address") or "").strip().lower()
    udn = str(data.get("ssdp_udn") or device.get("ssdp_udn") or "").strip().lower()
    result["identifiers"] = routecaps.identifiers(uuid=udn.replace("-", "") or None, macs=[mac] if mac else [])
    return result


def probe_receiver(address: str, capabilities: int, timeout: float = 0.9) -> Dict[str, Any]:
    """GET eureka_info: plain HTTP on 8008 (older firmware), else HTTPS on 8443 (self-signed)."""
    host = f"[{address}]" if ":" in address else address
    last: Optional[netprobe.ProbeError] = None
    for url, insecure in ((f"http://{host}:8008/setup/eureka_info?params={EUREKA_PARAMS}", False),
                          (f"https://{host}:8443/setup/eureka_info?params={EUREKA_PARAMS}", True)):
        try:
            return probe_from_eureka(json.loads(netprobe.http_get(url, timeout=timeout, insecure_tls=insecure)),
                                     capabilities)
        except (netprobe.ProbeError, ValueError) as e:
            last = e if isinstance(e, netprobe.ProbeError) else netprobe.ProbeError("bad-answer")
    raise last or netprobe.ProbeError("unreachable")


def public_info(info: Dict[str, Any]) -> Dict[str, Any]:
    """The endpoint dictionary as sent to the core (the port is ours alone)."""
    return {k: v for k, v in info.items() if k not in ("port", "ca")}


# -- discovery -------------------------------------------------------------------------------

class Discovery:
    """python-zeroconf browser; callbacks are delivered on the GLib main loop."""

    def __init__(self, on_added, on_removed) -> None:
        self.on_added = on_added
        self.on_removed = on_removed
        self.zeroconf = None
        self.browser = None
        self.names: Dict[str, str] = {}

    def start(self) -> bool:
        try:
            from zeroconf import ServiceBrowser, Zeroconf
        except ImportError:
            log.warning("python3-zeroconf is missing; discovery unavailable")
            return False
        try:
            self.zeroconf = Zeroconf()
            self.browser = ServiceBrowser(self.zeroconf, SERVICE_TYPE, handlers=[self._handler])
        except OSError as error:
            log.warning("mDNS unavailable: %s", error)
            self.zeroconf = None
            return False
        return True

    def stop(self) -> None:
        zeroconf, self.zeroconf, self.browser = self.zeroconf, None, None
        if zeroconf is not None:
            threading.Thread(target=zeroconf.close, daemon=True).start()

    def _handler(self, zeroconf, service_type, name, state_change) -> None:
        from zeroconf import ServiceStateChange
        if state_change is ServiceStateChange.Removed:
            endpoint_id = self.names.pop(name, None)
            if endpoint_id:
                GLib.idle_add(lambda: (self.on_removed(endpoint_id), False)[1])
            return
        info = zeroconf.get_service_info(service_type, name, timeout=3000)
        if info is None:
            return
        txt = {k.decode("utf-8", "replace"): (v or b"").decode("utf-8", "replace")
               for k, v in (info.properties or {}).items()}
        result = endpoint_from_txt(txt, info.parsed_addresses(), (info.server or "").rstrip("."), info.port or CAST_PORT)
        if result is None:
            return
        endpoint_id, endpoint = result
        self.names[name] = endpoint_id
        GLib.idle_add(lambda: (self.on_added(endpoint_id, endpoint), False)[1])


# -- sessions --------------------------------------------------------------------------------

class Session(BackendSession):
    def __init__(self, backend: "GoogleCastBackend", number: int, endpoint_id: str, options: Dict[str, Any]) -> None:
        super().__init__(backend, number, endpoint_id, options)
        self.number = number
        self.process: Optional[subprocess.Popen] = None
        self.control: Optional[socket.socket] = None
        self.control_watch = 0
        self.buffer = b""
        self.kill_timer = 0

    # -- helper hooks --------------------------------------------------------------------

    def on_connect(self) -> None:
        endpoint = self.backend.targets.get(self.endpoint_id, {})
        address = self._pick_address(endpoint)
        if address is None:
            self.ended("no-answer", "no usable address")
            return
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        args = [sender_path(), "--endpoint", address, "--sender-name",
                str(self.options.get("sender-name") or socket.gethostname()),
                "--session-id", str(self.options.get("session-id") or self.number)]
        if TESTING and os.environ.get("LUMA_CAST_GOOGLECAST_TRUST_STORE"):
            args += ["--developer-certificate", os.environ["LUMA_CAST_GOOGLECAST_TRUST_STORE"]]
        if os.environ.get("LUMA_CAST_GOOGLECAST_VERBOSE") == "1":
            args.append("--verbose")
        try:
            self.process = subprocess.Popen(
                args, pass_fds=(theirs.fileno(),), env=dict(os.environ, LUMA_CAST_CONTROL_FD=str(theirs.fileno())),
                stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr, close_fds=True)
        except OSError as error:
            theirs.close()
            ours.close()
            self.ended("backend-failed", f"cannot start sender: {error}")
            return
        theirs.close()
        self.control = ours
        self.control.setblocking(False)
        self.control_watch = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, ours.fileno(),
                                                   GLib.IOCondition.IN | GLib.IOCondition.HUP, self._on_control)
        log.info("session %d: connecting to %s at %s", self.number, endpoint.get("name"), address)

    def on_start_stream(self, stream: Dict[str, Any], fds: List[int]) -> None:
        try:
            if stream.get("transport") != "fd" or not fds:
                raise DBusError("InvalidArgument", "fd transport required")
            codec = str(stream.get("video", {}).get("codec", ""))
            if codec not in ("h264", "vp8", "vp9", "av1"):
                raise DBusError("NotSupported", f"codec {codec}")
            if not self.send(self._stream_message("stream", stream), [fds[0]]):
                raise DBusError("Failed", "the sender is gone")
        finally:
            for fd in fds:
                try:
                    os.close(fd)  # the sender holds its own duplicate now
                except OSError:
                    pass

    def on_update_stream(self, stream: Dict[str, Any]) -> None:
        self.send(self._stream_message("update", stream))

    def on_submit_auth(self, prompt_id: str, response: Dict[str, Any]) -> None:
        # Google Cast never prompts: device authentication is certificate based.
        raise DBusError("NotFound", "Google Cast does not ask for codes")

    def on_stop(self) -> None:
        if self.state == "ended":
            return
        self.send({"cmd": "stop"})
        self.ended("", "stopped")

    def ended(self, code: str, message: str) -> None:
        if self.state != "ended":
            log.info("session %d ended (%s): %s", self.number, code or "clean", message)
        super().ended(code, message)
        if not self.kill_timer:
            # The sender asks the receiver to stop and exits; make sure it is gone.
            self.kill_timer = GLib.timeout_add(STOP_GRACE_MS, self._reap)

    # -- sender process ------------------------------------------------------------------

    def _pick_address(self, endpoint: Dict[str, Any]) -> Optional[str]:
        port = int(endpoint.get("port") or CAST_PORT)
        addresses = list(endpoint.get("addresses") or [])
        # IPv4 first: many receivers listen on IPv6 link-local only for mDNS.
        addresses.sort(key=lambda a: (ipaddress.ip_address(a).version, a))
        for address in addresses:
            ip = ipaddress.ip_address(address)
            if ip.version == 6 and ip.is_link_local:
                continue
            return f"[{address}]:{port}" if ip.version == 6 else f"{address}:{port}"
        return None

    def send(self, message: Dict[str, Any], fds: Optional[List[int]] = None) -> bool:
        if self.control is None:
            return False
        data = (json.dumps(message, separators=(",", ":")) + "\n").encode()
        try:
            self.control.setblocking(True)
            if fds:
                sent = socket.send_fds(self.control, [data], fds)
                if sent < len(data):
                    self.control.sendall(data[sent:])
            else:
                self.control.sendall(data)
            return True
        except OSError as error:
            log.warning("session %d: control channel: %s", self.number, error)
            return False
        finally:
            if self.control is not None:
                self.control.setblocking(False)

    def _on_control(self, fd, condition) -> bool:
        try:
            chunk = self.control.recv(65536) if self.control else b""
        except BlockingIOError:
            return True
        except OSError:
            chunk = b""
        if not chunk:
            self.control_watch = 0
            if self.state != "ended":
                code = self.process.poll() if self.process else None
                self.ended("lost-connection" if self.state == "streaming" else "backend-failed",
                           f"sender exited ({code})")
            return False
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                self._on_event(json.loads(line))
            except (ValueError, TypeError) as error:
                log.warning("session %d: bad event %r: %s", self.number, line[:120], error)
        return True

    def _on_event(self, event: Dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "connected":
            self.connected(dict(event.get("receiver") or {}))
        elif kind == "streaming":
            self.set_state("streaming")
        elif kind == "keyframe":
            self.keyframe_requested()
        elif kind == "bitrate":
            self.bitrate_hint(int(event.get("bps", 0)))
        elif kind == "stats":
            stats: Dict[str, Any] = {}
            for key in ("round-trip-ms", "receiver-latency-ms", "sent-bitrate", "jitter-ms"):
                if key in event:
                    stats[key] = max(0, int(event[key]))
            if "frames-dropped" in event:
                stats["frames-dropped"] = max(0, int(event["frames-dropped"]))
            if "packet-loss" in event:
                stats["packet-loss"] = float(event["packet-loss"])
            self.stats(stats)
        elif kind == "ended":
            code = str(event.get("code") or "")
            self.ended(code if code in SENDER_ERRORS or code == "" else "backend-failed",
                       str(event.get("message") or ""))
        elif kind == "log":
            log.info("session %d: %s", self.number, event.get("message", ""))

    def _stream_message(self, cmd: str, stream: Dict[str, Any]) -> Dict[str, Any]:
        video = stream.get("video", {}) or {}
        audio = stream.get("audio", {}) or {}
        return {"cmd": cmd, "codec": str(video.get("codec", "")), "width": int(video.get("width", 0)),
                "height": int(video.get("height", 0)),
                "fps": max(1, int(video.get("framerate-num", 30)) // max(1, int(video.get("framerate-den", 1)))),
                "bitrate": int(video.get("bitrate", 0)), "keyframe-ms": int(video.get("keyframe-interval-ms", 0)),
                "audio": str(audio.get("codec", "")), "audio-rate": int(audio.get("rate", 48000) or 48000),
                "audio-channels": int(audio.get("channels", 2) or 2),
                "latency-ms": int(stream.get("latency-target-ms", 150))}

    def _reap(self) -> bool:
        self.kill_timer = 0
        if self.control_watch:
            GLib.source_remove(self.control_watch)
            self.control_watch = 0
        if self.control is not None:
            self.control.close()
            self.control = None
        process, self.process = self.process, None
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        return False


# -- backend -----------------------------------------------------------------------------------

class GoogleCastBackend(Backend):
    name = "googlecast"
    bus_name = BUS_NAME
    protocols = ("googlecast",)
    session_class = Session

    def __init__(self, loop: GLib.MainLoop, **kwargs) -> None:
        super().__init__(loop, **kwargs)
        self.targets: Dict[str, Dict[str, Any]] = {}  # endpoint id -> info with the port
        self.discovery: Optional[Discovery] = None
        self.static = False
        if TESTING:
            for entry in json.loads(os.environ.get("LUMA_CAST_GOOGLECAST_ENDPOINTS", "[]") or "[]"):
                txt = {"id": entry["id"], "fn": entry["name"], "md": entry.get("model", "Cast Test Receiver"),
                       "ca": str(entry.get("ca", CA_VIDEO_OUT | CA_AUDIO_OUT))}
                result = endpoint_from_txt(txt, [entry["address"]], "", int(entry.get("port", CAST_PORT)))
                if result:
                    self._added(*result)
                    self.static = True

    def capabilities(self) -> Dict[str, Any]:
        return {"transports": ["fd"], "video-codecs": ["h264", "vp8", "vp9", "av1"], "audio-codecs": ["opus"],
                "media": False, "needs-wifi-direct": False}

    def on_probe(self, endpoint_id: str, options: Dict[str, Any], reply) -> None:
        info = self.targets.get(endpoint_id) or {}
        addresses = sorted(info.get("addresses") or [], key=lambda a: (":" in a, a))
        addresses = [a for a in addresses if not a.lower().startswith("fe80:")]
        if not addresses:
            reply({"ready": False, "reason": "unreachable"})
            return
        capabilities = int(info.get("ca") or (CA_VIDEO_OUT | CA_AUDIO_OUT))
        netprobe.probe_reply(lambda: probe_receiver(addresses[0], capabilities), reply)

    def _added(self, endpoint_id: str, info: Dict[str, Any]) -> None:
        self.targets[endpoint_id] = info
        self.set_endpoint(endpoint_id, public_info(info))

    def _removed(self, endpoint_id: str) -> None:
        if any(s.endpoint_id == endpoint_id and s.state != "ended" for s in self.sessions.values()):
            return  # a live session keeps its endpoint
        self.targets.pop(endpoint_id, None)
        self.remove_endpoint(endpoint_id)

    def on_start_discovery(self, options: Dict[str, Any]) -> None:
        if self.discovery is not None or self.static:
            return
        self.discovery = Discovery(self._added, self._removed)
        if not self.discovery.start():
            self.discovery = None
            self.set_available(False, "no-mdns")
        else:
            self.set_available(True)

    def on_stop_discovery(self) -> None:
        if self.discovery is not None:
            self.discovery.stop()
            self.discovery = None

    def on_forget_endpoint(self, endpoint_id: str) -> None:
        # Device authentication keeps no per-receiver secrets.
        log.info("forget %s: nothing stored", endpoint_id)


def main() -> int:
    logging.basicConfig(level=logging.DEBUG if os.environ.get("LUMA_CAST_DEBUG") == "1" else logging.INFO,
                        stream=sys.stderr, format="%(name)s: %(levelname)s: %(message)s")
    import signal

    loop = GLib.MainLoop()
    backend = GoogleCastBackend(loop, allow_any_caller=False,
                                idle_exit=os.environ.get("LUMA_CAST_NO_IDLE_EXIT") != "1")
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (loop.quit(), False)[1])
    backend.run()
    loop.run()
    for session in list(backend.sessions.values()):
        session.on_stop()
        session._reap()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
