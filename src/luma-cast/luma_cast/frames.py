# SPDX-License-Identifier: MPL-2.0
"""LCF1: the encoded-frame hand-off between the core and a backend.

See docs/architecture/luma-cast-backends.md section 5.1. Pure Python, no
GObject imports, so backends written in Python and the tests can share it.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass

MAGIC = b"LCF1"
HEADER = struct.Struct("<4sBBHqqII")
HEADER_SIZE = HEADER.size  # 32
MAX_PAYLOAD = 16 * 1024 * 1024

KIND_VIDEO = 1
KIND_AUDIO = 2
KIND_FORMAT = 3
KIND_END = 4

FLAG_KEYFRAME = 1
FLAG_DISCONTINUITY = 2

assert HEADER_SIZE == 32


@dataclass(frozen=True)
class Frame:
    kind: int
    flags: int
    pts: int
    capture_time: int
    sequence: int
    payload: bytes

    @property
    def keyframe(self) -> bool:
        return bool(self.flags & FLAG_KEYFRAME)

    def format(self) -> dict:
        return json.loads(self.payload.decode("utf-8"))


def pack(kind: int, payload: bytes, *, flags: int = 0, pts: int = 0, capture_time: int = 0,
         sequence: int = 0) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("payload larger than 16 MiB")
    return HEADER.pack(MAGIC, kind, flags, 0, pts, capture_time, len(payload), sequence) + payload


def pack_format(description: dict, *, sequence: int = 0) -> bytes:
    return pack(KIND_FORMAT, json.dumps(description, separators=(",", ":")).encode("utf-8"),
                sequence=sequence)


class Reader:
    """Incremental parser: feed() bytes, iterate frames()."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self._buffer += data
        frames = []
        while len(self._buffer) >= HEADER_SIZE:
            magic, kind, flags, _reserved, pts, capture, size, sequence = HEADER.unpack_from(self._buffer)
            if magic != MAGIC:
                raise ValueError("stream is not LCF1 (bad magic)")
            if size > MAX_PAYLOAD:
                raise ValueError("LCF1 payload too large")
            if len(self._buffer) < HEADER_SIZE + size:
                break
            payload = bytes(self._buffer[HEADER_SIZE:HEADER_SIZE + size])
            del self._buffer[:HEADER_SIZE + size]
            frames.append(Frame(kind, flags, pts, capture, sequence, payload))
        return frames
