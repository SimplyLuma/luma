# SPDX-License-Identifier: MPL-2.0
"""Jellyfin cast target: luma_beam_in.media.jellyfin, playing in mpv.

Admission is the person's own account: the bridge signs in with a Jellyfin
Quick Connect code shown on this screen and approved from their account, then
appears as a cast target in Jellyfin apps for that server. The server comes
from [jellyfin] server= in receiver.conf; LAN discovery (UDP 7359) is used only
in room mode without a room code, because outside it a forged discovery reply
could point the screen at someone else's server.

[jellyfin] options: server=URL, mpv-args=extra mpv arguments.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PREFIX = "beam-event "


def command(s, decision, state_dir):
    argv = [sys.executable, "-s", "-m", "luma_beam_in.media.jellyfin",
            "--state-dir", str(state_dir), "--name", s.display_name]
    if s.option("jellyfin", "server"):
        argv += ["--server", s.option("jellyfin", "server")]
    if decision.open_lan:
        argv.append("--discover")
    if s.room_mode:
        argv.append("--fullscreen")
    if s.option("jellyfin", "mpv-args"):
        argv += ["--mpv-args", s.option("jellyfin", "mpv-args")]
    return argv


def environment(s, decision, state_dir):
    return {"PYTHONPATH": str(Path(__file__).resolve().parents[2])}


def watch(line):
    if not line.startswith(PREFIX):
        return None
    try:
        event = json.loads(line[len(PREFIX):])
    except ValueError:
        return None
    if not isinstance(event, dict) or not isinstance(event.get("kind"), str):
        return None
    return event
