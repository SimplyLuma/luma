# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Full screen mirroring (AirPlay stream type 110) — GATED, pending counsel.

This module holds the *interoperability* framing and stream cipher for true
low-latency mirroring, which is understood end to end (see
``docs/research/airplay-sender.md`` §1.4). It is compiled/enabled only when the
build flag ``LUMA_CAST_AIRPLAY_MIRROR`` is set, and even then it will refuse to
run until the FairPlay question is resolved, because:

* Against legacy / fp-setup receivers the stream AES key must be delivered as a
  FairPlay-encrypted ``ekey``. Producing a valid ``ekey`` needs Apple's FairPlay
  *client* code, which Luma does not have and will not extract. **No open
  sender-side FairPlay exists** (the projects that mirror to real Apple TVs all
  carry Apple-derived white-box tables — forbidden). So this path stays off.
* Against transient-paired AirPlay 2 receivers it is **unproven** whether a
  type-110 stream can be keyed from the pairing secret without ``fp-setup``.
  That is the owner's real-device probe (``tools/airplay_probe.py``).

The stream *cipher* itself is open and implemented here (AES-128-CTR with a key
derived by SHA-512 over the stream id and the session key, exactly as the
receiver derives it — see UxPlay ``mirror_buffer_init_aes``). Only the key
*delivery* is blocked. No FairPlay/playfair/Apple material is present in this
file or anywhere in this backend.
"""

from __future__ import annotations

import hashlib
import os
import struct
from dataclasses import dataclass

MIRROR_STREAM_TYPE = 110


def enabled() -> bool:
    return os.environ.get("LUMA_CAST_AIRPLAY_MIRROR") == "1"


def derive_stream_keys(session_key: bytes, stream_connection_id: int):
    """Derive the AES-128-CTR key and IV for the mirror video stream.

    Matches the receiver: key = SHA512("AirPlayStreamKey"+id || session_key),
    iv = SHA512("AirPlayStreamIV"+id || session_key), first 16 bytes each.
    """
    key_seed = f"AirPlayStreamKey{stream_connection_id}".encode()
    iv_seed = f"AirPlayStreamIV{stream_connection_id}".encode()
    key = hashlib.sha512(key_seed + session_key).digest()[:16]
    iv = hashlib.sha512(iv_seed + session_key).digest()[:16]
    return key, iv


def frame_video_packet(payload: bytes, ntp_timestamp: int, payload_type: int = 0x00) -> bytes:
    """Frame one mirror packet: length(LE) + type + option + NTP ts + payload.

    Layout mirrors what the receiver parses (UxPlay ``raop_rtp_mirror``):
    ``[0:4]`` payload length little-endian, ``[4:8]`` type/option, ``[8:16]``
    NTP timestamp, then the (encrypted) length-prefixed NAL payload.
    """
    header = struct.pack("<I", len(payload))
    header += bytes([payload_type, 0x00, 0x00, 0x00])
    header += struct.pack(">Q", ntp_timestamp)
    header += b"\x00" * (128 - len(header))
    return header + payload


class MirrorNotAvailable(RuntimeError):
    pass


def require_available() -> None:
    if not enabled():
        raise MirrorNotAvailable(
            "AirPlay full mirroring is disabled: build with LUMA_CAST_AIRPLAY_MIRROR=1 "
            "and resolve the FairPlay/transient-key counsel question first "
            "(see docs/research/airplay-sender.md)."
        )
    raise MirrorNotAvailable(
        "AirPlay full mirroring is gated pending counsel review and the real-device "
        "probe result. It cannot be enabled from source alone."
    )
