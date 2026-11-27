# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""A low-latency HLS (LL-HLS) packager and HTTP origin for the screen stream.

This is the clean, no-FairPlay "presentation" path (feasibility (b)): the
sender captures the screen, GStreamer encodes fMP4 CMAF parts, and this module
serves a blocking LL-HLS playlist plus init and part segments over HTTP. The
receiver's ``/play`` request points at ``/screen/master.m3u8`` here.

We keep the LL-HLS parameters honest about latency: parts of ~0.33 s,
``PART-HOLD-BACK`` = 3x part target, which reaches ~1-2 s glass-to-glass on a
current AVPlayer — a *presentation* latency class, not the ~100 ms of true
type-110 mirroring.

The GStreamer capture pipeline lives in ``capture.py`` and feeds parts here; on
a build host with no Mutter ScreenCast the origin can be fed pre-encoded parts
for testing.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Dict, List, Optional

PART_TARGET = 0.33  # seconds
SEGMENT_TARGET = 1.0  # seconds (3 parts)
PART_HOLD_BACK = round(PART_TARGET * 3, 3)


@dataclass
class Part:
    uri: str
    duration: float
    independent: bool
    data: bytes


@dataclass
class Segment:
    seq: int
    parts: List[Part] = field(default_factory=list)
    complete: bool = False

    @property
    def duration(self) -> float:
        return round(sum(p.duration for p in self.parts), 3)


class LLHLSOrigin:
    """Holds the rolling window of CMAF parts and renders the media playlist."""

    def __init__(self, window_segments: int = 8) -> None:
        self.init_segment: bytes = b""
        self.segments: List[Segment] = []
        self._window = window_segments
        self._media_seq = 0
        self._next_seq = 0
        self._waiters: List[asyncio.Future] = []
        # RFC 6381 codecs for the master playlist; the presenter sets it from the stream's SPS.
        self.codecs = "avc1.640028"

    # -- feed side (from capture) --------------------------------------
    def set_init(self, data: bytes) -> None:
        self.init_segment = data

    def start_segment(self) -> Segment:
        seg = Segment(seq=self._next_seq)
        self._next_seq += 1
        self.segments.append(seg)
        while len(self.segments) > self._window:
            self.segments.pop(0)
            self._media_seq += 1
        return seg

    def add_part(self, data: bytes, duration: float, independent: bool) -> None:
        if not self.segments:
            self.start_segment()
        seg = self.segments[-1]
        idx = len(seg.parts)
        part = Part(
            uri=f"seg{seg.seq}.{idx}.m4s",
            duration=duration,
            independent=independent,
            data=data,
        )
        seg.parts.append(part)
        if seg.duration >= SEGMENT_TARGET:
            seg.complete = True
        self._wake()

    def _wake(self) -> None:
        for fut in self._waiters:
            if not fut.done():
                fut.set_result(True)
        self._waiters.clear()

    async def wait_for_change(self, timeout: float = 5.0) -> None:
        loop = asyncio.get_event_loop()
        fut = loop.create_future()
        self._waiters.append(fut)
        try:
            await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            pass

    # -- serve side ----------------------------------------------------
    def part_by_uri(self, uri: str) -> Optional[bytes]:
        for seg in self.segments:
            for part in seg.parts:
                if part.uri == uri:
                    return part.data
        return None

    def segment_by_uri(self, uri: str) -> Optional[bytes]:
        """A complete segment (all its parts) by its playlist URI, e.g. ``seg3.m4s``."""
        for seg in self.segments:
            if seg.complete and uri == f"seg{seg.seq}.m4s":
                return b"".join(part.data for part in seg.parts)
        return None

    def master_playlist(self, base: str = "") -> str:
        return (
            "#EXTM3U\n"
            "#EXT-X-VERSION:9\n"
            f'#EXT-X-STREAM-INF:BANDWIDTH=8000000,CODECS="{self.codecs}"\n'
            f"{base}media.m3u8\n"
        )

    def media_playlist(self) -> str:
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:9",
            f"#EXT-X-TARGETDURATION:{int(round(SEGMENT_TARGET))}",
            f"#EXT-X-PART-INF:PART-TARGET={PART_TARGET}",
            (
                f"#EXT-X-SERVER-CONTROL:CAN-BLOCK-RELOAD=YES,"
                f"PART-HOLD-BACK={PART_HOLD_BACK},CAN-SKIP-UNTIL={SEGMENT_TARGET * 6}"
            ),
            f"#EXT-X-MEDIA-SEQUENCE:{self._media_seq}",
            "#EXT-X-MAP:URI=\"init.mp4\"",
        ]
        for seg in self.segments:
            for part in seg.parts:
                attrs = f'DURATION={part.duration},URI="{part.uri}"'
                if part.independent:
                    attrs += ",INDEPENDENT=YES"
                lines.append(f"#EXT-X-PART:{attrs}")
            if seg.complete:
                lines.append(f"#EXTINF:{seg.duration},")
                lines.append(f"seg{seg.seq}.m4s")
        lines.append("")
        return "\n".join(lines)
