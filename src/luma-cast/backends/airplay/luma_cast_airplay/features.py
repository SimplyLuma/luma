# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Decode AirPlay ``features`` and ``flags`` mDNS TXT fields.

The bit meanings follow the community OpenAirplay specification
(<https://openairplay.github.io/airplay-spec/>) and pyatv's ``AirPlayFlags``
(MIT). This file is Luma-original: it is a plain lookup table plus helpers, it
contains no third-party code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

# Feature bit -> short name. 64-bit field, advertised low-word-first as
# "0xLLLLLLLL,0xHHHHHHHH".
FEATURE_BITS: Dict[int, str] = {
    0: "video",
    1: "photo",
    2: "video_fairplay",
    3: "video_volume_control",
    4: "video_http_live_streams",
    5: "slideshow",
    7: "screen",  # mirroring
    8: "screen_rotate",
    9: "audio",
    11: "audio_redundant",
    12: "fpsapv2_5_aes_gcm",
    14: "authentication_4",  # FairPlay
    15: "metadata_1",
    16: "metadata_2",
    17: "metadata_0",
    18: "audio_format_1",
    19: "audio_format_2",
    20: "audio_format_3",
    21: "audio_format_4",
    23: "authentication_1",  # RSA
    26: "authentication_8",  # MFi
    27: "legacy_pairing",
    30: "raop",
    32: "is_carplay",
    33: "video_play_queue",
    34: "airplay_from_cloud",
    35: "tls_psk",
    38: "unified_media_control",
    40: "buffered_audio",
    41: "ptp",
    42: "screen_multi_codec",  # HEVC mirror
    43: "system_pairing",
    44: "valeria_screen_sender",
    46: "hk_pairing_access_control",
    48: "coreutils_pairing_encryption",  # transient
    49: "airplay_video_v2",
    50: "metadata_3",
    51: "unified_pair_setup_mfi",
    52: "set_peers_extended_message",
    54: "ap_sync",
    55: "wol",
    56: "wol2",
    58: "hangdog_remote_control",
    59: "audio_stream_connection_setup",
    60: "audio_metadata_control",
    61: "rfc2198_redundancy",
}

# Status flag bit -> short name (the `flags`/`sf` field, 32 bits).
FLAG_BITS: Dict[int, str] = {
    2: "audio_cable_attached",
    3: "pin_required",
    6: "airplay_from_cloud",
    7: "password_required",
    9: "one_time_pairing_required",
    10: "setup_for_hk_access_control",
    11: "supports_relay",
    17: "receiver_session_active",
}


def parse_features(value: str) -> int:
    """Parse a features string ("0xL,0xH" or a single "0x..") to a 64-bit int."""
    if value is None:
        return 0
    value = value.strip()
    if "," in value:
        low, high = value.split(",", 1)
        return (int(high, 0) << 32) | (int(low, 0) & 0xFFFFFFFF)
    return int(value, 0)


def parse_flags(value: str) -> int:
    if not value:
        return 0
    return int(value, 0)


def feature_names(features: int) -> Dict[str, bool]:
    return {name: bool(features >> bit & 1) for bit, name in FEATURE_BITS.items()}


def flag_names(flags: int) -> Dict[str, bool]:
    return {name: bool(flags >> bit & 1) for bit, name in FLAG_BITS.items()}


class PairingKind:
    """How the sender must authenticate to this receiver."""

    TRANSIENT = "transient"
    HAP = "hap"  # persistent HomeKit pairing (password / access control)
    LEGACY = "legacy"
    NONE = "none"


@dataclass(frozen=True)
class Capabilities:
    """What a receiver can do, and how to reach it, distilled from its TXT."""

    supports_screen: bool
    supports_hevc_mirror: bool
    supports_audio: bool
    supports_hls_video: bool
    supports_ptp: bool
    pairing: str
    password_required: bool
    pin_required: bool

    @property
    def can_present_via_playurl(self) -> bool:
        """The clean, no-FairPlay path: pair (transient/HAP) then /play HLS."""
        return self.supports_hls_video and self.pairing in (
            PairingKind.TRANSIENT,
            PairingKind.HAP,
            PairingKind.NONE,
        )

    @property
    def can_play_audio(self) -> bool:
        return self.supports_audio


def capabilities_from_txt(txt: Dict[str, str]) -> Capabilities:
    """Distil a device's mDNS TXT record into :class:`Capabilities`.

    Pairing selection matches pyatv's ``extract_credentials`` (MIT): a device
    that advertises system-pairing (43) or coreutils/transient (48) is reached
    with transient pairing; a device that has been set up for HomeKit access
    control needs persistent HAP; otherwise legacy or none.
    """

    features = parse_features(txt.get("features", txt.get("ft", "0x0")))
    flags = parse_flags(txt.get("flags", txt.get("sf", "0x0")))
    f = feature_names(features)
    fl = flag_names(flags)

    if fl.get("password_required") or fl.get("setup_for_hk_access_control"):
        pairing = PairingKind.HAP
    elif f.get("coreutils_pairing_encryption") or f.get("system_pairing"):
        pairing = PairingKind.TRANSIENT
    elif f.get("legacy_pairing"):
        pairing = PairingKind.LEGACY
    else:
        pairing = PairingKind.NONE

    return Capabilities(
        supports_screen=f.get("screen", False),
        supports_hevc_mirror=f.get("screen_multi_codec", False),
        supports_audio=f.get("audio", False),
        supports_hls_video=f.get("video_http_live_streams", False),
        supports_ptp=f.get("ptp", False),
        pairing=pairing,
        password_required=fl.get("password_required", False),
        pin_required=fl.get("pin_required", False),
    )
