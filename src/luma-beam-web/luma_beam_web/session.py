# SPDX-License-Identifier: MPL-2.0
"""Rooms and the signalling state machine of the browser receiver (README, Signalling).

No GStreamer or network code: a Peer turns incoming JSON messages into outgoing
ones and calls back into the gateway once the room code is proven and the sender
approved the browser.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Callable

from . import spake2

PROTOCOL_VERSION = 1
ID_A = b"luma-beam-web/1 receiver"
MAX_FAILURES = 3
MAX_MESSAGE = 64 * 1024


def new_code(digits: int = 6) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(digits))


def sender_identity(room_id: str) -> bytes:
    return b"luma-beam-web/1 sender " + room_id.encode()


def signalling_key(ke: bytes) -> bytes:
    return spake2.hkdf(ke, b"", b"luma-beam-web/1 signalling", 32)


def mac_input(direction: str, kind: str, seq: int, payload: str) -> bytes:
    return f"{direction}\n{kind}\n{seq}\n{payload}".encode()


def payload_of(message: dict) -> str:
    kind = message.get("t")
    if kind in ("offer", "answer"):
        return str(message.get("sdp", ""))
    if kind == "ice":
        return f"{int(message.get('mline', 0))}\n{message.get('candidate', '')}"
    if kind == "allow":
        return json.dumps(message.get("input", False))
    return ""


@dataclass
class Room:
    """One browser-receiver room on this sender. The code rotates after
    MAX_FAILURES wrong attempts and whenever the sender asks for a new one."""

    digits: int = 6
    sender_name: str = "Luma"
    allow_input: bool = False
    on_code_changed: Callable[[str], None] | None = None
    room_id: str = field(default_factory=lambda: secrets.token_hex(8))
    code: str = ""
    failures: int = 0

    def __post_init__(self):
        if not 4 <= self.digits <= 10:
            raise ValueError("room codes have 4 to 10 digits")
        if not self.code:
            self.code = new_code(self.digits)

    def rotate(self) -> str:
        self.code = new_code(self.digits)
        self.failures = 0
        if self.on_code_changed:
            self.on_code_changed(self.code)
        return self.code

    def record_attempt(self) -> None:
        """Every SPAKE2 run lets the peer test one guess, so each counts until
        a confirmation succeeds."""
        self.failures += 1
        if self.failures >= MAX_FAILURES:
            self.rotate()

    def record_success(self) -> None:
        self.failures = 0


class ProtocolError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Peer:
    """One browser's signalling session.

    States: new -> keyed (SPAKE2 sent) -> authenticated (code proven) ->
    approved (sender said yes) -> closed. The gateway gets on_approved(peer),
    on_answer(peer, sdp) and on_ice(peer, mline, candidate); it calls
    send_offer, send_ice and close.
    """

    def __init__(self, room: Room, send: Callable[[dict], None], *, approve: Callable[["Peer", Callable[[bool], None]], None],
                 on_approved: Callable[["Peer"], None], on_answer: Callable[["Peer", str], None],
                 on_ice: Callable[["Peer", int, str], None], on_closed: Callable[["Peer", str], None]):
        self.room, self._send = room, send
        self._approve, self._on_approved = approve, on_approved
        self._on_answer, self._on_ice, self._on_closed = on_answer, on_ice, on_closed
        self.state = "new"
        self.name = "Browser"
        self.peer_id = secrets.token_hex(4)
        self.started = time.monotonic()
        self._spake: spake2.Party | None = None
        self._keys: spake2.Keys | None = None
        self._ks = b""
        self._code_used = ""
        self._seq_out = 0
        self._seq_in = 0

    # sending ---------------------------------------------------------------
    def start(self) -> None:
        self._send({"t": "welcome", "v": PROTOCOL_VERSION, "room": self.room.room_id,
                    "name": self.room.sender_name, "digits": self.room.digits})

    def _send_signed(self, message: dict) -> None:
        if self.state not in ("authenticated", "approved"):
            raise ProtocolError("not authenticated")
        self._seq_out += 1
        message["seq"] = self._seq_out
        message["mac"] = hmac.new(self._ks, mac_input("s2b", message["t"], self._seq_out, payload_of(message)),
                                  hashlib.sha256).hexdigest()
        self._send(message)

    def send_offer(self, sdp: str) -> None:
        self._send_signed({"t": "offer", "sdp": sdp})

    def send_ice(self, mline: int, candidate: str) -> None:
        self._send_signed({"t": "ice", "mline": mline, "candidate": candidate})

    def send_input_allowed(self, allowed: bool) -> None:
        self._send_signed({"t": "allow", "input": bool(allowed)})

    def close(self, reason: str) -> None:
        if self.state == "closed":
            return
        self._send({"t": "bye", "reason": reason})
        self.state = "closed"
        self._on_closed(self, reason)

    # receiving -------------------------------------------------------------
    def receive_text(self, text: str) -> None:
        try:
            if len(text) > MAX_MESSAGE:
                raise ProtocolError("message too large")
            try:
                message = json.loads(text)
            except ValueError as error:
                raise ProtocolError("not JSON") from error
            if not isinstance(message, dict):
                raise ProtocolError("not an object")
            self._dispatch(message)
        except (ProtocolError, KeyError, TypeError, ValueError) as error:
            self.close(error.reason if isinstance(error, ProtocolError) else "malformed message")

    def receive(self, message: dict) -> None:
        try:
            self._dispatch(message)
        except (ProtocolError, KeyError, TypeError, ValueError) as error:
            self.close(error.reason if isinstance(error, ProtocolError) else "malformed message")

    def _dispatch(self, message: dict) -> None:
        kind = message.get("t")
        if self.state == "closed":
            return
        if kind == "bye":
            self.state = "closed"
            self._on_closed(self, "receiver left")
            return
        if self.state == "new" and kind == "hello":
            self._hello(message)
        elif self.state == "keyed" and kind == "confirm":
            self._confirm(message)
        elif self.state in ("authenticated", "approved") and kind in ("answer", "ice"):
            self._verify(message)
            if self.state != "approved":
                raise ProtocolError(f"{kind} before approval")
            if kind == "answer":
                self._on_answer(self, str(message["sdp"]))
            else:
                self._on_ice(self, int(message.get("mline", 0)), str(message.get("candidate", "")))
        else:
            raise ProtocolError(f"unexpected {kind!r} in state {self.state}")

    def _hello(self, message: dict) -> None:
        if message.get("v") != PROTOCOL_VERSION:
            raise ProtocolError("unsupported version")
        try:
            p_a = bytes.fromhex(str(message.get("pA", "")))
        except ValueError as error:
            raise ProtocolError("bad pA") from error
        name = str(message.get("name", "Browser")).strip()
        self.name = "".join(ch for ch in name if ch.isprintable())[:64] or "Browser"
        self._code_used = self.room.code
        self.room.record_attempt()
        w = spake2.password_scalar(self._code_used)
        self._spake = spake2.Party("B", w, ID_A, sender_identity(self.room.room_id))
        try:
            self._keys = self._spake.finish(p_a)
        except spake2.Spake2Error as error:
            raise ProtocolError("bad pA") from error
        self.state = "keyed"
        self._send({"t": "spake", "pB": self._spake.message.hex(), "cB": self._keys.confirmation("B").hex()})

    def _confirm(self, message: dict) -> None:
        assert self._keys is not None
        try:
            c_a = bytes.fromhex(str(message.get("cA", "")))
        except ValueError:
            c_a = b""
        if not hmac.compare_digest(c_a, self._keys.confirmation("A")):
            raise ProtocolError("wrong code")
        self.room.record_success()
        self._ks = signalling_key(self._keys.ke)
        self.state = "authenticated"
        self._send({"t": "waiting"})
        self._approve(self, self._decided)

    def _decided(self, allowed: bool) -> None:
        if self.state != "authenticated":
            return
        if not allowed:
            self.close("declined")
            return
        self.state = "approved"
        self._send_signed({"t": "allow", "input": bool(self.room.allow_input)})
        self._on_approved(self)

    def _verify(self, message: dict) -> None:
        seq = message.get("seq")
        if not isinstance(seq, int) or seq != self._seq_in + 1:
            raise ProtocolError("bad sequence")
        expected = hmac.new(self._ks, mac_input("b2s", message["t"], seq, payload_of(message)), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(str(message.get("mac", "")), expected):
            raise ProtocolError("bad mac")
        self._seq_in = seq
