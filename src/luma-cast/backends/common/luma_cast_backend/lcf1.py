# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""LCF1: the encoded-frame hand-off between the luma-cast core and a backend.

Contract: docs/architecture/luma-cast-backends.md, section 5.1. Every message is
a 32-byte little-endian header followed by the payload.
"""

from __future__ import annotations

import json
import os
import struct
from dataclasses import dataclass
from typing import BinaryIO, Iterator, Optional

MAGIC = b"LCF1"
HEADER = struct.Struct("<4sBBHqqII")
HEADER_SIZE = HEADER.size  # 32
MAX_PAYLOAD = 16 * 1024 * 1024

KIND_VIDEO = 1
KIND_AUDIO = 2
KIND_FORMAT = 3
KIND_EOS = 4

FLAG_KEYFRAME = 0x01
FLAG_DISCONTINUITY = 0x02

assert HEADER_SIZE == 32


class ProtocolError(Exception):
    """The byte stream is not valid LCF1."""


@dataclass
class Frame:
    kind: int
    flags: int
    pts: int  # nanoseconds on the shared stream clock
    capture_time: int  # CLOCK_MONOTONIC nanoseconds, 0 if unknown
    sequence: int
    payload: bytes

    @property
    def keyframe(self) -> bool:
        return bool(self.flags & FLAG_KEYFRAME)

    @property
    def discontinuity(self) -> bool:
        return bool(self.flags & FLAG_DISCONTINUITY)

    def format(self) -> dict:
        if self.kind != KIND_FORMAT:
            raise ValueError("not a format frame")
        return json.loads(self.payload.decode("utf-8"))


def pack(kind: int, payload: bytes, *, flags: int = 0, pts: int = 0,
         capture_time: int = 0, sequence: int = 0) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload larger than 16 MiB")
    return HEADER.pack(MAGIC, kind, flags, 0, pts, capture_time,
                       len(payload), sequence) + payload


def pack_format(media: dict, *, pts: int = 0, sequence: int = 0) -> bytes:
    return pack(KIND_FORMAT, json.dumps(media, separators=(",", ":")).encode(),
                pts=pts, sequence=sequence)


def _read_exact(stream: BinaryIO, size: int) -> Optional[bytes]:
    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            if remaining == size:
                return None
            raise ProtocolError("stream ended inside a message")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(stream: BinaryIO) -> Optional[Frame]:
    """Read one message; None at a clean end of file."""
    header = _read_exact(stream, HEADER_SIZE)
    if header is None:
        return None
    magic, kind, flags, _reserved, pts, capture, size, seq = HEADER.unpack(header)
    if magic != MAGIC:
        raise ProtocolError(f"bad magic {magic!r}")
    if size > MAX_PAYLOAD:
        raise ProtocolError(f"payload of {size} bytes exceeds 16 MiB")
    if kind not in (KIND_VIDEO, KIND_AUDIO, KIND_FORMAT, KIND_EOS):
        raise ProtocolError(f"unknown kind {kind}")
    payload = _read_exact(stream, size) if size else b""
    if payload is None:
        raise ProtocolError("stream ended before the payload")
    return Frame(kind, flags, pts, capture, seq, payload)


def frames(stream: BinaryIO) -> Iterator[Frame]:
    """Iterate until end of stream (kind 4 or EOF)."""
    while True:
        frame = read_frame(stream)
        if frame is None:
            return
        yield frame
        if frame.kind == KIND_EOS:
            return


def open_fd(fd: int) -> BinaryIO:
    """Wrap a received socket fd; the returned object owns it."""
    return os.fdopen(fd, "rb", buffering=1024 * 1024)


class Writer:
    """Test-side writer that keeps per-kind sequence numbers."""

    def __init__(self, stream: BinaryIO):
        self._stream = stream
        self._seq = {KIND_VIDEO: 0, KIND_AUDIO: 0, KIND_FORMAT: 0, KIND_EOS: 0}

    def write(self, kind: int, payload: bytes, **kw) -> None:
        seq = self._seq[kind]
        self._seq[kind] = seq + 1
        self._stream.write(pack(kind, payload, sequence=seq, **kw))

    def write_format(self, media: dict, pts: int = 0) -> None:
        self.write(KIND_FORMAT,
                   json.dumps(media, separators=(",", ":")).encode(), pts=pts)

    def flush(self) -> None:
        self._stream.flush()
