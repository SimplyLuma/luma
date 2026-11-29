# SPDX-License-Identifier: MPL-2.0
"""mpv (Fedora's mpv package) as an idle player controlled over its JSON IPC socket."""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import threading
import time

MPV = "/usr/bin/mpv"

# Observed properties: id -> name. Changes arrive as ("property", name, value).
OBSERVED = ("pause", "time-pos", "duration", "volume", "mute", "idle-active")


def argv(sock: str, fullscreen: bool = False, extra: list[str] | None = None, mpv: str = MPV) -> list[str]:
    args = [mpv, "--idle=yes", "--no-terminal", "--force-window=no", "--keep-open=no",
            "--input-ipc-server=" + sock, "--title=${media-title}", "--osc=yes"]
    if fullscreen:
        args.append("--fullscreen")
    return args + list(extra or [])


class Player:
    """One mpv process. Events (end-file, file-loaded, property) go to `events`."""

    def __init__(self, sock: str, fullscreen: bool = False, extra: list[str] | None = None,
                 events: queue.Queue | None = None, mpv: str = MPV):
        self.sock_path = sock
        self.argv = argv(sock, fullscreen, extra, mpv)
        self.events = events if events is not None else queue.Queue()
        self.props: dict = {}
        self.proc: subprocess.Popen | None = None
        self.conn: socket.socket | None = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._replies: dict[int, queue.Queue] = {}

    def start(self, timeout: float = 15.0) -> None:
        try:
            os.unlink(self.sock_path)
        except FileNotFoundError:
            pass
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + timeout
        while True:
            try:
                conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                conn.connect(self.sock_path)
                break
            except OSError:
                conn.close()
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("mpv did not open its IPC socket")
                time.sleep(0.1)
        self.conn = conn
        threading.Thread(target=self._read, daemon=True).start()
        for i, name in enumerate(OBSERVED, 1):
            self.command("observe_property", i, name)

    def _read(self) -> None:
        buf = b""
        assert self.conn is not None
        while True:
            try:
                data = self.conn.recv(65536)
            except OSError:
                data = b""
            if not data:
                self.events.put(("exit", None, None))
                return
            buf += data
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                self.dispatch(raw)

    def dispatch(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if "request_id" in msg and "event" not in msg:
            q = self._replies.pop(msg["request_id"], None)
            if q:
                q.put(msg)
            return
        name = msg.get("event")
        if name == "property-change":
            self.props[msg.get("name")] = msg.get("data")
            self.events.put(("property", msg.get("name"), msg.get("data")))
        elif name in ("end-file", "file-loaded", "seek", "playback-restart"):
            self.events.put((name, msg.get("reason"), msg))

    def command(self, *args, timeout: float = 10.0):
        if self.conn is None:
            raise RuntimeError("mpv not started")
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            self._replies[rid] = q
            self.conn.sendall(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
        try:
            reply = q.get(timeout=timeout)
        except queue.Empty:
            self._replies.pop(rid, None)
            raise RuntimeError(f"mpv: no reply to {args[0]}")
        if reply.get("error") != "success":
            raise RuntimeError(f"mpv: {args[0]}: {reply.get('error')}")
        return reply.get("data")

    # Controls.
    def set_headers(self, headers: list[str]) -> None:
        self.command("set_property", "http-header-fields", headers)

    def load(self, url: str, start: float = 0.0, title: str = "") -> None:
        opts = [f"start={max(start, 0.0):.3f}"]
        if title:
            opts.append("force-media-title=" + "%{}%{}".format(len(title.encode()), title))
        self.command("loadfile", url, "replace", -1, ",".join(opts))

    def pause(self, paused: bool = True) -> None:
        self.command("set_property", "pause", paused)

    def seek(self, seconds: float) -> None:
        self.command("seek", max(seconds, 0.0), "absolute")

    def stop(self) -> None:
        self.command("stop")

    def set_volume(self, volume: int) -> None:
        self.command("set_property", "volume", max(0, min(100, int(volume))))

    def set_mute(self, mute: bool) -> None:
        self.command("set_property", "mute", bool(mute))

    def show_text(self, text: str, ms: int = 4000) -> None:
        self.command("show-text", text, ms)

    def position(self) -> float:
        return float(self.props.get("time-pos") or 0.0)

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.command("quit", timeout=2)
            except (RuntimeError, OSError):
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
