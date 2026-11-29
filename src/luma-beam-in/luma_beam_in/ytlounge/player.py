# SPDX-License-Identifier: MPL-2.0
"""mpv driven over its JSON IPC socket; mpv's ytdl hook runs yt-dlp."""

from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from pathlib import Path

from .lounge import IDLE, LOADING, PAUSED, PLAYING

MPV = "/usr/bin/mpv"
YTDLP = "/usr/bin/yt-dlp"
DEFAULT_FORMAT = "bv*[height<=?1080]+ba/b"
OBSERVED = ("pause", "time-pos", "duration", "volume", "mute", "idle-active")


def mpv_argv(sock: Path, fullscreen: bool, ytdl_format: str, extra: list[str], mpv: str = MPV) -> list[str]:
    argv = [mpv, "--idle=yes", "--no-terminal", "--no-config", "--force-window=no",
            f"--input-ipc-server={sock}", "--keep-open=no", "--hwdec=auto-safe",
            "--ytdl=yes", f"--ytdl-format={ytdl_format or DEFAULT_FORMAT}",
            f"--script-opts=ytdl_hook-ytdl_path={YTDLP}", "--title=YouTube on Beam"]
    if fullscreen:
        argv.append("--fs")
    return argv + list(extra)


class Mpv:
    def __init__(self, argv: list[str], sock: Path, on_event=lambda kind: None, log=print):
        self.argv = argv
        self.sock_path = sock
        self.on_event = on_event
        self.log = log
        self.props = {"pause": False, "time-pos": 0.0, "duration": 0.0, "volume": 100.0,
                      "mute": False, "idle-active": True}
        self.loading = False
        self.proc = None
        self.sock = None
        self.lock = threading.Lock()
        self.stopping = False

    def start(self) -> None:
        try:
            self.sock_path.unlink()
        except FileNotFoundError:
            pass
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(self.sock_path))
                break
            except OSError:
                s.close()
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("mpv did not start")
                time.sleep(0.1)
        self.sock = s
        for i, name in enumerate(OBSERVED, 1):
            self._send({"command": ["observe_property", i, name]})
        threading.Thread(target=self._reader, args=(s,), daemon=True).start()

    def terminate(self) -> None:
        self.stopping = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def _send(self, msg: dict) -> None:
        data = (json.dumps(msg) + "\n").encode()
        with self.lock:
            try:
                if self.sock:
                    self.sock.sendall(data)
            except OSError as err:
                self.log(f"youtube: mpv ipc: {err}")

    def _reader(self, s: socket.socket) -> None:
        buf = b""
        while True:
            try:
                data = s.recv(65536)
            except OSError:
                data = b""
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    self._event(json.loads(line))
                except ValueError:
                    pass
        if not self.stopping:
            # mpv quit (window closed or crashed): start a fresh one, report idle.
            self.log("youtube: mpv exited; restarting")
            self.props.update({"idle-active": True, "time-pos": 0.0})
            self.loading = False
            self.on_event("error")
            if self.proc:
                self.proc.wait()
            time.sleep(1)
            try:
                self.start()
            except RuntimeError as err:
                self.log(f"youtube: {err}")

    def _event(self, ev: dict) -> None:
        kind = ev.get("event")
        if kind == "property-change":
            name, value = ev.get("name"), ev.get("data")
            if name in self.props:
                old = self.props[name]
                if value is None:
                    value = 0.0 if name in ("time-pos", "duration") else old
                self.props[name] = value
                if name in ("pause", "idle-active") and value != old:
                    self.on_event("state")
                elif name in ("volume", "mute") and value != old:
                    self.on_event("volume")
                elif name == "duration" and value != old:
                    self.on_event("state")
        elif kind == "playback-restart":
            seek = not self.loading
            self.loading = False
            self.on_event("seek" if seek else "state")
        elif kind == "end-file":
            reason = ev.get("reason")
            if reason == "eof":
                self.loading = False
                self.on_event("ended")
            elif reason == "error":
                self.loading = False
                self.log(f"youtube: playback error: {ev.get('file_error', '')}")
                self.on_event("error")

    # Commands ------------------------------------------------------------------

    def load(self, video_id: str, start: float = 0.0) -> None:
        self.loading = True
        self.props.update({"idle-active": False, "time-pos": start, "duration": 0.0, "pause": False})
        options = {"start": f"{start:.3f}"} if start > 0 else {}
        self._send({"command": {"name": "loadfile", "url": f"https://www.youtube.com/watch?v={video_id}",
                                "flags": "replace", "options": options}})
        self._send({"command": ["set_property", "pause", False]})

    def play(self) -> None:
        self._send({"command": ["set_property", "pause", False]})

    def pause(self) -> None:
        self._send({"command": ["set_property", "pause", True]})

    def seek(self, seconds: float) -> None:
        self._send({"command": ["seek", seconds, "absolute"]})

    def stop(self) -> None:
        self.loading = False
        self._send({"command": ["stop"]})

    def set_volume(self, volume: int, muted: bool) -> None:
        self._send({"command": ["set_property", "volume", max(0, min(volume, 100))]})
        self._send({"command": ["set_property", "mute", muted]})

    def status(self) -> dict:
        p = self.props
        if p["idle-active"] and not self.loading:
            state = IDLE
        elif self.loading:
            state = LOADING
        else:
            state = PAUSED if p["pause"] else PLAYING
        return {"state": state, "position": float(p["time-pos"] or 0), "duration": float(p["duration"] or 0),
                "volume": int(round(float(p["volume"] or 0))), "muted": bool(p["mute"])}

