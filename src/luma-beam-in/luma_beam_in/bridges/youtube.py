# SPDX-License-Identifier: MPL-2.0
"""YouTube receiver: Luma's own lounge screen (luma_beam_in.ytlounge) playing
with mpv and yt-dlp from Fedora.

Admission: room mode without a room code advertises over DIAL/SSDP and admits
every YouTube sender on the LAN. Otherwise the screen has no DIAL server and a
sender links only with the "Link with TV code" pairing code shown on this
screen (YouTube's codes are its own 12 digits, so a 4-digit room code cannot
stand in for one). Linked senders keep access to that screen, like a saved
device after a one-time code (ADR-059 section 2.4); removing the bridge's state
directory unlinks them all.

Options ([youtube] in receiver.conf): format (yt-dlp format), dial-port,
mpv-args.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

from .. import state

PREFIX = "@beam "
EVENTS = ("code", "connect", "disconnect", "session", "idle")


def command(s, decision, state_dir):
    argv = [sys.executable, "-sP", "-m", "luma_beam_in.ytlounge",
            "--name", s.display_name, "--state", str(state_dir),
            "--mode", "open" if decision.open_lan else "code"]
    if s.room_mode:
        argv.append("--fullscreen")
    if port := s.option("youtube", "dial-port").strip():
        argv += ["--dial-port", str(int(port))]
    if fmt := s.option("youtube", "format").strip():
        argv += ["--format", fmt]
    for arg in shlex.split(s.option("youtube", "mpv-args")):
        argv.append(f"--mpv-arg={arg}")
    return argv


def environment(s, decision, state_dir):
    root = str(Path(__file__).resolve().parents[2])
    path = os.environ.get("PYTHONPATH")
    return {
        "PYTHONPATH": root + (os.pathsep + path if path else ""),
        # yt-dlp's cache; home is not writable in the bridge sandbox.
        "XDG_CACHE_HOME": str(Path(state_dir) / "cache"),
    }


def _remember_code(code: str) -> None:
    path = state.runtime_dir() / "youtube.json"
    try:
        current = json.loads(path.read_text())
    except (OSError, ValueError):
        current = {"state": "advertising"}
    current.pop("bridge", None)
    current.pop("time", None)
    current["code"] = code
    state.set_state("youtube", **current)


def watch(line):
    if not line.startswith(PREFIX):
        return None
    try:
        event = json.loads(line[len(PREFIX):])
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    kind = event.get("kind")
    if kind in ("code", "code-refresh") and event.get("code"):
        _remember_code(str(event["code"]))
    return event if kind in EVENTS else None
