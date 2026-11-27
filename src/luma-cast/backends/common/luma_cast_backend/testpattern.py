# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""Latency and pixel-check test pattern shared by every backend's tests.

Layout, for any frame size W x H (both at least 320 x 180):

* Top band, rows [0, H // 12): 64 equal cells across ``W // 64`` pixels each,
  most significant bit on the left. Bits 0..47 carry the frame's capture time,
  ``CLOCK_MONOTONIC`` milliseconds modulo 2**48; bits 48..63 carry the frame
  number modulo 2**16. White (235) is 1, black (16) is 0.
* Everything below the band: eight vertical 75% colour bars, left to right
  white, yellow, cyan, green, magenta, red, blue, black.

A receiver-side probe samples the centre of every cell and every bar, so the
pattern survives scaling, chroma subsampling and moderate compression. The
latency of a frame is ``receive CLOCK_MONOTONIC ms - decoded capture ms`` when
the sender and the probe share a clock (same host or container).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

CELLS = 64
TIME_BITS = 48
FRAME_BITS = 16
BARS: Tuple[Tuple[int, int, int], ...] = (
    (191, 191, 191), (191, 191, 0), (0, 191, 191), (0, 191, 0),
    (191, 0, 191), (191, 0, 0), (0, 0, 191), (0, 0, 0),
)
BAR_NAMES = ("white", "yellow", "cyan", "green", "magenta", "red", "blue", "black")
WHITE = 235
BLACK = 16


def monotonic_ms() -> int:
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1_000_000


def band_height(height: int) -> int:
    return max(height // 12, 8)


def encode_bits(capture_ms: int, frame_number: int) -> List[int]:
    value = ((capture_ms & ((1 << TIME_BITS) - 1)) << FRAME_BITS) | (
        frame_number & ((1 << FRAME_BITS) - 1))
    return [(value >> (CELLS - 1 - i)) & 1 for i in range(CELLS)]


def render_rgb(width: int, height: int, capture_ms: int, frame_number: int) -> bytes:
    """Return packed RGB24 (3 bytes per pixel) for one frame."""
    if width < 320 or height < 180:
        raise ValueError("test pattern needs at least 320x180")
    cell = width // CELLS
    band = band_height(height)
    row = bytearray()
    for bit in encode_bits(capture_ms, frame_number):
        v = WHITE if bit else BLACK
        row += bytes((v, v, v)) * cell
    row += bytes((128, 128, 128)) * (width - cell * CELLS)
    bar_w = width // len(BARS)
    body_row = bytearray()
    for i, rgb in enumerate(BARS):
        w = bar_w if i < len(BARS) - 1 else width - bar_w * (len(BARS) - 1)
        body_row += bytes(rgb) * w
    return bytes(row) * band + bytes(body_row) * (height - band)


@dataclass
class Probe:
    capture_ms: int
    frame_number: int
    bars_ok: bool
    bar_errors: Tuple[int, ...]  # max abs channel error per bar
    bits_margin: int  # smallest distance of a cell's luma from the threshold

    def latency_ms(self, receive_ms: Optional[int] = None) -> int:
        now = monotonic_ms() if receive_ms is None else receive_ms
        return (now & ((1 << TIME_BITS) - 1)) - self.capture_ms


def _luma(rgb: Sequence[int]) -> float:
    r, g, b = rgb
    return 0.299 * r + 0.587 * g + 0.114 * b


def decode(width: int, height: int, pixel, *, tolerance: int = 40) -> Optional[Probe]:
    """Decode a frame through ``pixel(x, y) -> (r, g, b)``.

    Returns None when the band does not look like a barcode (for example a
    black frame before the first keyframe).
    """
    cell = width / CELLS
    y = band_height(height) // 2
    value = 0
    margin = 255
    for i in range(CELLS):
        lum = _luma(pixel(int(cell * i + cell / 2), y))
        bit = 1 if lum > 128 else 0
        margin = min(margin, int(abs(lum - 128)))
        value = (value << 1) | bit
    if margin < 30:
        return None
    by = band_height(height) + (height - band_height(height)) // 2
    bar_w = width / len(BARS)
    errors = []
    for i, want in enumerate(BARS):
        got = pixel(int(bar_w * i + bar_w / 2), by)
        errors.append(max(abs(int(g) - w) for g, w in zip(got, want)))
    return Probe(
        capture_ms=value >> FRAME_BITS,
        frame_number=value & ((1 << FRAME_BITS) - 1),
        bars_ok=all(e <= tolerance for e in errors),
        bar_errors=tuple(errors),
        bits_margin=margin,
    )


def decode_rgb(buf: bytes, width: int, height: int, *, stride: Optional[int] = None,
               bpp: int = 3, order: str = "RGB", tolerance: int = 40) -> Optional[Probe]:
    """Decode packed RGB/BGR(x) memory."""
    stride = stride or width * bpp
    idx = [order.index(c) for c in "RGB"]

    def pixel(x: int, y: int):
        o = y * stride + x * bpp
        return (buf[o + idx[0]], buf[o + idx[1]], buf[o + idx[2]])

    return decode(width, height, pixel, tolerance=tolerance)


def decode_ppm(path: str, **kw) -> Optional[Probe]:
    with open(path, "rb") as f:
        data = f.read()
    # P6\n<w> <h>\n255\n
    parts = data.split(b"\n", 3)
    if parts[0] != b"P6":
        raise ValueError("not a binary PPM")
    w, h = (int(v) for v in parts[1].split())
    return decode_rgb(parts[3], w, h, **kw)
