# SPDX-License-Identifier: MPL-2.0
"""The input back-channel: events a browser receiver sends over the "input" data
channel. Events are validated and normalised here; the sender forwards them to the
Beam session (README, Input back-channel). Pings are answered whether or not input
is allowed, so receivers can measure clock offset and latency."""

from __future__ import annotations

import json
import math
import re
import time

REMOTE_KEYS = frozenset({
    "up", "down", "left", "right", "select", "back", "home", "menu",
    "play", "pause", "play-pause", "stop", "next", "previous", "rewind", "fast-forward",
    "volume-up", "volume-down", "mute",
})
CODE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,31}$")  # UI Events KeyboardEvent.code


def _unit(value) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("not finite")
    return min(1.0, max(0.0, number))


def _delta(value) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("not finite")
    return min(10000.0, max(-10000.0, number))


def normalise(event: dict) -> dict | None:
    """A clean copy of one input event, or None if it is not a valid event."""
    if not isinstance(event, dict):
        return None
    try:
        kind = event.get("k")
        if kind == "pointer":
            phase = event.get("e")
            if phase not in ("move", "down", "up"):
                return None
            return {"k": "pointer", "e": phase, "x": _unit(event["x"]), "y": _unit(event["y"]),
                    "b": int(event.get("b", 0)) & 0x1F}
        if kind == "wheel":
            return {"k": "wheel", "dx": _delta(event.get("dx", 0)), "dy": _delta(event.get("dy", 0))}
        if kind == "key":
            code = str(event.get("code", ""))
            if not CODE.match(code):
                return None
            return {"k": "key", "code": code, "down": bool(event.get("down"))}
        if kind == "touch":
            phase = event.get("e")
            if phase not in ("start", "move", "end", "cancel"):
                return None
            ident = int(event.get("id", 0))
            if not 0 <= ident < 32:
                return None
            return {"k": "touch", "e": phase, "id": ident, "x": _unit(event["x"]), "y": _unit(event["y"])}
        if kind == "remote":
            key = event.get("key")
            return {"k": "remote", "key": key} if key in REMOTE_KEYS else None
    except (KeyError, TypeError, ValueError):
        return None
    return None


class InputChannel:
    """Handles one receiver's data-channel messages. `forward` gets normalised
    events while input is allowed; `reply` sends a string back on the channel."""

    def __init__(self, forward, reply, allowed: bool = False, clock=time.time):
        self.forward, self.reply, self.allowed, self.clock = forward, reply, allowed, clock
        self.dropped = 0

    def receive(self, text: str) -> None:
        if len(text) > 4096:
            self.dropped += 1
            return
        try:
            message = json.loads(text)
        except ValueError:
            self.dropped += 1
            return
        if isinstance(message, dict) and message.get("k") == "ping":
            t0 = message.get("t0")
            if isinstance(t0, (int, float)) and math.isfinite(t0):
                self.reply(json.dumps({"k": "pong", "t0": t0, "t1": self.clock() * 1000.0}))
            return
        if not self.allowed:
            self.dropped += 1
            return
        event = normalise(message)
        if event is None:
            self.dropped += 1
            return
        self.forward(event)
