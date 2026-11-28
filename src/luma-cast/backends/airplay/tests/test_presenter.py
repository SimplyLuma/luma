# SPDX-License-Identifier: MPL-2.0
"""The /play presentation path: MP4 box splitting, CMAF part metadata, codec strings, playlists."""

import os
import struct
import sys

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

from luma_cast_airplay import hls, presenter  # noqa: E402


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def full(version: int, flags: int) -> bytes:
    return bytes([version]) + flags.to_bytes(3, "big")


def make_init(timescale=90000, default_duration=3000) -> bytes:
    mdhd = box(b"mdhd", full(0, 0) + struct.pack(">IIII", 0, 0, timescale, 0) + b"\x00" * 4)
    trak = box(b"trak", box(b"mdia", mdhd))
    trex = box(b"trex", full(0, 0) + struct.pack(">IIIII", 1, 1, default_duration, 0, 0x00010000))
    moov = box(b"moov", trak + box(b"mvex", trex))
    return box(b"ftyp", b"iso6\x00\x00\x00\x00") + moov


def make_fragment(samples: int, sync_first: bool, duration=3000) -> bytes:
    tfhd = box(b"tfhd", full(0, 0x8) + struct.pack(">II", 1, duration))
    first_flags = 0x02000000 if sync_first else 0x00010000
    trun = box(b"trun", full(0, 0x4) + struct.pack(">II", samples, first_flags))
    moof = box(b"moof", box(b"traf", tfhd + trun))
    return moof + box(b"mdat", b"\x00" * 32)


def test_splitter_handles_arbitrary_chunks():
    stream = make_init() + make_fragment(10, True)
    splitter = presenter.BoxSplitter()
    boxes = []
    for i in range(0, len(stream), 7):
        boxes += splitter.feed(stream[i:i + 7])
    assert [k for k, _ in boxes] == ["ftyp", "moov", "moof", "mdat"]
    assert b"".join(b for _, b in boxes) == stream


def test_packager_emits_init_then_parts_with_duration_and_sync():
    inits, parts = [], []
    packager = presenter.CmafPackager(inits.append, lambda d, s, i: parts.append((d, s, i)))
    packager.feed(make_init() + make_fragment(10, True) + make_fragment(10, False))
    assert len(inits) == 1 and inits[0][4:8] == b"ftyp" and b"moov" in inits[0]
    assert len(parts) == 2
    assert parts[0][1] == 0.333 and parts[0][2] is True      # 10 x 3000 / 90000
    assert parts[1][2] is False
    assert parts[0][0][4:8] == b"moof"


def test_codecs_string_from_sps():
    access_unit = b"\x00\x00\x00\x01\x09\xf0" + b"\x00\x00\x00\x01\x67\x42\xc0\x1f\xaa" + b"\x00\x00\x01\x68\xce"
    assert presenter.codecs_from_annexb(access_unit) == "avc1.42c01f"
    assert presenter.codecs_from_annexb(b"\x00\x00\x01\x41\x9a") is None


def test_origin_serves_whole_segments_and_master_codecs():
    origin = hls.LLHLSOrigin()
    origin.codecs = "avc1.640028"
    origin.set_init(make_init())
    origin.start_segment()
    for _ in range(3):
        origin.add_part(make_fragment(10, True), 0.34, True)
    assert 'CODECS="avc1.640028"' in origin.master_playlist()
    assert origin.segments[0].complete
    assert origin.segment_by_uri("seg0.m4s") == b"".join(p.data for p in origin.segments[0].parts)
    assert "seg0.m4s" in origin.media_playlist()
