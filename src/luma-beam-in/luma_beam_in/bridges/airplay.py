# SPDX-License-Identifier: MPL-2.0
"""AirPlay receiver: UxPlay (Fedora's uxplay package), run as a separate process.

Admission: room mode without a room code admits every sender. Otherwise UxPlay
asks each new sender for a 4-digit PIN (the room code, or a random one per
connection shown on this screen); senders that paired are kept in a register,
like a saved device after a one-time code (ADR-059 section 2.4).
"""

from __future__ import annotations

import re
import shlex

UXPLAY = "/usr/bin/uxplay"


def command(s, decision, state_dir):
    argv = [UXPLAY, "-n", s.display_name, "-nh", "-p",
            "-key", str(state_dir / "key.pem"),
            "-reg", str(state_dir / "register"),
            "-dacp", str(state_dir / "dacp")]
    if decision.code == "random":
        argv.append("-pin")
    elif decision.code:
        argv.append(f"-pin{decision.code}")
    if s.room_mode:
        argv.append("-fs")
    argv += shlex.split(s.option("airplay", "extra-args"))
    return argv


_PIN = re.compile(r"\bPIN\b\D{0,12}(\d{4})\b", re.I)
_CONNECT = re.compile(r"connection request from ([^\s(]+)|Client identified as User-Agent:\s*(.+)", re.I)
_DEVICE = re.compile(r"deviceID\s*[=:]\s*([0-9A-Fa-f:]+)")
_START = re.compile(r"(Begin streaming|raop_rtp_mirror starting mirroring|start audio connection)", re.I)
_STOP = re.compile(r"(Connection closed|Stopped mirroring|reset: no data|Teardown)", re.I)


def watch(line):
    if (m := _PIN.search(line)) and "must" in line.lower():
        return {"kind": "code", "code": m.group(1), "label": "AirPlay"}
    if (m := _CONNECT.search(line)):
        return {"kind": "connect", "sender": (m.group(1) or m.group(2) or "").strip()}
    if _START.search(line):
        return {"kind": "session", "mode": "mirror"}
    if _STOP.search(line):
        return {"kind": "idle"}
    return None
