# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""A minimal RTSP/HTTP client for the AirPlay control channel.

AirPlay's control channel is HTTP/1.1 and RTSP/1.0 requests on one persistent
TCP connection. After pairing the channel is ChaCha20-Poly1305 encrypted; the
connection takes a :class:`~luma_cast_airplay.hap_session.HapSession` and wraps
the socket transparently.

Every failure surfaces as :class:`ReceiverClosed`, which records what we had
sent, what we had received and how the connection ended (reset, orderly close,
timeout, undecryptable or plaintext reply), so callers can explain it.

Wire logging goes to the ``luma-cast-airplay.rtsp`` logger at DEBUG: request and
status lines, headers, plist bodies with key material redacted, and TLV8
pairing bodies as item names and lengths only.

Luma-original. Uses only asyncio and the stdlib.
"""

from __future__ import annotations

import asyncio
import logging
import plistlib
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from . import tlv8
from .hap_session import ChannelDecryptError, PlaintextReplyError

LOG = logging.getLogger("luma-cast-airplay.rtsp")

# Plist keys that carry key material; never logged.
REDACTED_PLIST_KEYS = {"shk", "ekey", "eiv", "key", "iv"}


def _redact(value):
    if isinstance(value, dict):
        return {k: ("<redacted>" if k in REDACTED_PLIST_KEYS else _redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    return value


def describe_body(uri: str, headers: Dict[str, str], body: bytes) -> str:
    if not body:
        return "no body"
    ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
    if "/pair-" in uri or ("octet-stream" in ctype and body[:1] in (b"\x00", b"\x06", b"\x07")):
        return f"TLV8 {tlv8.describe(body)}"
    if "plist" in ctype or body.startswith(b"bplist"):
        try:
            text = repr(_redact(plistlib.loads(body)))
            return f"plist {text[:1500]}{'…' if len(text) > 1500 else ''}"
        except Exception:  # noqa: BLE001
            return f"<{len(body)} bytes, not a valid plist>"
    return f"<{len(body)} bytes {ctype or 'untyped'}>"


class ReceiverClosed(ConnectionError):
    """The receiver ended or broke the exchange.

    ``kind``: ``reset`` (TCP RST / connection lost), ``closed`` (orderly close,
    EOF), ``closed-before-send`` (the receiver had already closed when we
    wrote), ``timeout``, ``decrypt`` (reply failed authentication) or
    ``plaintext-reply`` (receiver answered unencrypted on an encrypted channel).
    ``phase``: ``connect``, ``send``, ``headers`` or ``body``.
    """

    def __init__(self, kind: str, phase: str, request_line: str, encrypted: bool,
                 detail: str = "", received_bytes: int = 0) -> None:
        self.kind = kind
        self.phase = phase
        self.request_line = request_line
        self.encrypted = encrypted
        self.detail = detail
        self.received_bytes = received_bytes
        super().__init__(str(self))

    def __str__(self) -> str:
        channel = "encrypted" if self.encrypted else "plaintext"
        text = f"{self.kind} during {self.phase} of '{self.request_line}' ({channel} channel"
        text += f", {self.received_bytes} reply bytes)"
        return text + (f": {self.detail}" if self.detail else "")

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "phase": self.phase,
            "request": self.request_line,
            "encrypted": self.encrypted,
            "reply_bytes": self.received_bytes,
            "detail": self.detail,
        }


@dataclass
class Response:
    protocol: str
    code: int
    message: str
    headers: Dict[str, str]
    body: bytes

    def header(self, name: str, default: str = "") -> str:
        lname = name.lower()
        return next((v for k, v in self.headers.items() if k.lower() == lname), default)

    def plist(self) -> dict:
        if not self.body:
            return {}
        return plistlib.loads(self.body)


class RtspConnection:
    def __init__(self, host: str, port: int, reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter, timeout: float = 15.0) -> None:
        self.host = host
        self.port = port
        self.reader = reader
        self.writer = writer
        self.timeout = timeout
        self._cseq = 0
        self._plain = b""
        self._received = 0
        self._phase = "headers"
        self._line = ""
        self.send_processor: Optional[Callable[[bytes], bytes]] = None
        self.receive_processor: Optional[Callable[[bytes], bytes]] = None
        self.encrypted = False
        sockname = writer.get_extra_info("sockname")
        self.local_ip: str = sockname[0] if sockname else ""
        self.opened_at = time.monotonic()
        # One entry per request: {"request", "status"|"error", "ms"}.
        self.history: List[dict] = []
        self.last_response: Optional[Response] = None
        # Legacy hook: called with ("send"|"recv", line).
        self.logger: Optional[Callable[[str, str], None]] = None

    @classmethod
    async def connect(cls, host: str, port: int, timeout: float = 10.0,
                      request_timeout: float = 15.0) -> "RtspConnection":
        LOG.debug("connecting to %s:%s", host, port)
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        conn = cls(host, port, reader, writer, request_timeout)
        LOG.debug("connected %s:%s from %s", host, port, conn.local_ip)
        return conn

    @property
    def closed(self) -> bool:
        return self.writer is None or self.writer.is_closing()

    def close(self) -> None:
        if self.writer is not None and not self.writer.is_closing():
            try:
                self.writer.close()
            except Exception:  # noqa: BLE001
                pass
            LOG.debug("closed connection to %s:%s", self.host, self.port)

    def enable_encryption(self, session) -> None:
        """Route all further traffic through a HAP ChaCha20 session."""
        self.send_processor = session.encrypt
        self.receive_processor = session.decrypt
        self.encrypted = True
        LOG.debug("control channel is now encrypted (ChaCha20-Poly1305)")

    async def request(self, method: str, uri: str, *, body: bytes = b"",
                      headers: Optional[Dict[str, str]] = None,
                      protocol: str = "RTSP/1.0",
                      timeout: Optional[float] = None) -> Response:
        self._cseq += 1
        hdrs = {"CSeq": str(self._cseq), "User-Agent": "Luma-Cast/1.0"}
        if headers:
            hdrs.update({k: str(v) for k, v in headers.items()})
        if body or method in ("POST", "SETUP"):
            hdrs["Content-Length"] = str(len(body))
        line = f"{method} {uri} {protocol}"
        self._line = line
        head = line + "\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"

        LOG.debug(">> %s", line)
        for k, v in hdrs.items():
            LOG.debug(">>   %s: %s", k, v)
        LOG.debug(">>   body: %s", describe_body(uri, hdrs, body))
        if self.logger:
            self.logger("send", line)

        started = time.monotonic()
        entry = {"request": line, "encrypted": self.encrypted}
        self.history.append(entry)
        try:
            response = await self._exchange(head.encode() + body, timeout or self.timeout)
        except ReceiverClosed as exc:
            entry["error"] = exc.kind
            entry["ms"] = round((time.monotonic() - started) * 1000)
            LOG.debug("!! %s", exc)
            raise
        entry["status"] = response.code
        entry["ms"] = round((time.monotonic() - started) * 1000)
        self.last_response = response
        LOG.debug("<< %s %s %s (%d ms)", response.protocol, response.code, response.message, entry["ms"])
        for k, v in response.headers.items():
            LOG.debug("<<   %s: %s", k, v)
        LOG.debug("<<   body: %s", describe_body(uri, response.headers, response.body))
        if self.logger:
            self.logger("recv", f"{response.protocol} {response.code} {response.message}")
        return response

    async def _exchange(self, raw: bytes, timeout: float) -> Response:
        if self.closed:
            raise ReceiverClosed("closed-before-send", "send", self._line, self.encrypted,
                                 "the connection was already closed")
        if self.send_processor:
            raw = self.send_processor(raw)
        self._received = 0
        self._phase = "send"
        try:
            if self.reader.at_eof():
                raise ReceiverClosed(
                    "closed-before-send", "send", self._line, self.encrypted,
                    "the receiver had already closed its side after the previous reply",
                )
            self.writer.write(raw)
            await asyncio.wait_for(self.writer.drain(), timeout)
            self._phase = "headers"
            return await asyncio.wait_for(self._read_response(), timeout)
        except ReceiverClosed:
            raise
        except asyncio.TimeoutError as exc:
            raise ReceiverClosed("timeout", self._phase, self._line, self.encrypted,
                                 f"no complete reply within {timeout:.0f} s",
                                 self._received) from exc
        except PlaintextReplyError as exc:
            raise ReceiverClosed("plaintext-reply", self._phase, self._line, self.encrypted,
                                 exc.first_line, self._received) from exc
        except ChannelDecryptError as exc:
            raise ReceiverClosed("decrypt", self._phase, self._line, self.encrypted,
                                 str(exc), self._received) from exc
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError) as exc:
            kind = "closed-before-send" if self._phase == "send" and self.reader.at_eof() else "reset"
            raise ReceiverClosed(kind, self._phase, self._line, self.encrypted,
                                 f"{type(exc).__name__}: {exc}", self._received) from exc
        except OSError as exc:
            raise ReceiverClosed("reset", self._phase, self._line, self.encrypted,
                                 f"{type(exc).__name__}: {exc}", self._received) from exc

    async def post(self, uri: str, body: bytes = b"", headers=None,
                   protocol: str = "RTSP/1.0", timeout: Optional[float] = None) -> Response:
        return await self.request("POST", uri, body=body, headers=headers,
                                  protocol=protocol, timeout=timeout)

    async def get(self, uri: str, headers=None, protocol: str = "RTSP/1.0") -> Response:
        return await self.request("GET", uri, headers=headers, protocol=protocol)

    async def setup(self, body: dict, headers=None) -> Response:
        h = {"Content-Type": "application/x-apple-binary-plist"}
        if headers:
            h.update(headers)
        return await self.request(
            "SETUP", "rtsp://control", body=plistlib.dumps(body, fmt=plistlib.FMT_BINARY),
            headers=h,
        )

    async def _fill(self, want: int) -> None:
        """Read (and decrypt) until the plaintext buffer holds >= want bytes."""
        while len(self._plain) < want:
            chunk = await self.reader.read(65536)
            if not chunk:
                raise ReceiverClosed("closed", self._phase, self._line, self.encrypted,
                                     "the receiver closed the connection", self._received)
            self._received += len(chunk)
            if self.receive_processor:
                chunk = self.receive_processor(chunk)
            self._plain += chunk

    async def _read_until(self, marker: bytes) -> bytes:
        while marker not in self._plain:
            await self._fill(len(self._plain) + 1)
        idx = self._plain.index(marker) + len(marker)
        out, self._plain = self._plain[:idx], self._plain[idx:]
        return out

    async def _read_response(self) -> Response:
        self._phase = "headers"
        header_blob = await self._read_until(b"\r\n\r\n")
        lines = header_blob.decode("utf-8", "replace").split("\r\n")
        parts = lines[0].strip().split(" ", 2)
        protocol = parts[0] if parts else ""
        code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        message = parts[2] if len(parts) > 2 else ""
        headers: Dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                key, _, value = line.partition(":")
                headers[key.strip()] = value.strip()
        length_text = next((v for k, v in headers.items() if k.lower() == "content-length"), "0")
        length = int(length_text) if length_text.isdigit() else 0
        body = b""
        if length:
            self._phase = "body"
            await self._fill(length)
            body, self._plain = self._plain[:length], self._plain[length:]
        return Response(protocol, code, message, headers, body)
