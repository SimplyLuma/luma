# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Unit tests for the AirPlay sender backend (no network, no bus)."""

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luma_cast_airplay import features, hls, mirror, srp, tlv8  # noqa: E402
from luma_cast_airplay.features import PairingKind  # noqa: E402


# ---- features -----------------------------------------------------------
def test_parse_features_two_words():
    # Roku onn from the owner's LAN: 0x7F8AD0,0x38BCF46
    value = features.parse_features("0x7F8AD0,0x38BCF46")
    names = features.feature_names(value)
    assert names["screen"] is True
    assert names["video_http_live_streams"] is True
    assert names["coreutils_pairing_encryption"] is True  # transient
    assert names["screen_multi_codec"] is True  # HEVC mirror
    assert names["legacy_pairing"] is False


def test_capabilities_transient_tv():
    txt = {"features": "0x7F8AD0,0x38BCF46", "flags": "0x244"}
    caps = features.capabilities_from_txt(txt)
    assert caps.supports_screen and caps.supports_hls_video
    assert caps.pairing == PairingKind.TRANSIENT
    assert caps.can_present_via_playurl is True


def test_capabilities_password_forces_hap():
    txt = {"features": "0x7F8AD0,0x38BCF46", "flags": "0x284"}  # bit7 password
    caps = features.capabilities_from_txt(txt)
    assert caps.password_required is True
    assert caps.pairing == PairingKind.HAP


def test_capabilities_uxplay_legacy_default():
    # UxPlay default advertisement: 0x5A7FFEE6,0x0 -> legacy pairing, no transient
    caps = features.capabilities_from_txt({"features": "0x5A7FFEE6,0x0", "flags": "0x8"})
    assert caps.pairing == PairingKind.LEGACY
    assert caps.pin_required is True


# ---- TLV8 ---------------------------------------------------------------
def test_tlv8_roundtrip_small():
    encoded = tlv8.encode({tlv8.Tag.STATE: b"\x03", tlv8.Tag.METHOD: b"\x00"})
    decoded = tlv8.decode(encoded)
    assert decoded[tlv8.Tag.STATE] == b"\x03"
    assert decoded[tlv8.Tag.METHOD] == b"\x00"


def test_tlv8_fragmentation_over_255():
    big = bytes(range(256)) * 3  # 768 bytes -> 3+ fragments
    encoded = tlv8.encode({tlv8.Tag.PUBLIC_KEY: big})
    decoded = tlv8.decode(encoded)
    assert decoded[tlv8.Tag.PUBLIC_KEY] == big


# ---- SRP end-to-end against a reference server --------------------------
def _srp_server_roundtrip(group, apple_key, username, password):
    """A minimal SRP-6a server side, to prove the client matches spec."""
    import hashlib
    import os as _os

    N, g = group.N, group.g
    H = getattr(hashlib, group.hash_name)

    def h_int(*chunks):
        h = H()
        for c in chunks:
            h.update(c)
        return int.from_bytes(h.digest(), "big")

    def i2b(v):
        return v.to_bytes((v.bit_length() + 7) // 8, "big")

    def pad(v):
        return v.to_bytes((N.bit_length() + 7) // 8, "big")

    salt = _os.urandom(16)
    x = int.from_bytes(H(salt + H(username + b":" + password).digest()).digest(), "big")
    v = pow(g, x, N)
    b = int.from_bytes(_os.urandom(32), "big")
    k = h_int(pad(N), pad(g))
    B = (k * v + pow(g, b, N)) % N

    client = srp.SRPClient(group, username, password, apple_session_key=apple_key)
    A_bytes, M1 = client.process(salt, i2b(B))
    A = int.from_bytes(A_bytes, "big")

    u = h_int(pad(A), pad(B))
    S = pow(A * pow(v, u, N), b, N)
    if apple_key:
        K = H(i2b(S) + b"\x00\x00\x00\x00").digest() + H(i2b(S) + b"\x00\x00\x00\x01").digest()
    else:
        K = H(i2b(S)).digest()

    h_n, h_g = H(i2b(N)).digest(), H(i2b(g)).digest()
    h_xor = bytes(p ^ q for p, q in zip(h_n, h_g))
    server_M1 = H(h_xor + H(username).digest() + salt + i2b(A) + i2b(B) + K).digest()
    assert server_M1 == M1, "client M1 must match server-computed M1"

    M2 = H(i2b(A) + M1 + K).digest()
    assert client.verify_M2(M2)


def test_srp_hap_3072_sha512():
    _srp_server_roundtrip(srp.GROUP_3072_SHA512, False, b"Pair-Setup", b"3939")


def test_srp_apple_session_key_variant():
    _srp_server_roundtrip(srp.GROUP_2048_SHA1, True, b"366B5C24", b"1234")


# ---- LL-HLS playlist ----------------------------------------------------
def test_llhls_playlist_has_low_latency_tags():
    origin = hls.LLHLSOrigin()
    origin.set_init(b"\x00\x00\x00\x18ftypmp42")
    origin.start_segment()
    origin.add_part(b"\x00\x00\x00\x10moofdata", 0.33, True)
    media = origin.media_playlist()
    assert "#EXT-X-PART-INF:PART-TARGET=0.33" in media
    assert "CAN-BLOCK-RELOAD=YES" in media
    assert "PART-HOLD-BACK=" in media
    assert "#EXT-X-PART:" in media
    assert origin.part_by_uri("seg0.0.m4s") == b"\x00\x00\x00\x10moofdata"


# ---- mirror gating ------------------------------------------------------
def test_mirror_disabled_by_default(monkeypatch):
    monkeypatch.delenv("LUMA_CAST_AIRPLAY_MIRROR", raising=False)
    assert mirror.enabled() is False
    with pytest.raises(mirror.MirrorNotAvailable):
        mirror.require_available()


def test_mirror_flag_on_still_refuses(monkeypatch):
    monkeypatch.setenv("LUMA_CAST_AIRPLAY_MIRROR", "1")
    assert mirror.enabled() is True
    # Even with the flag, it refuses pending counsel.
    with pytest.raises(mirror.MirrorNotAvailable):
        mirror.require_available()


def test_mirror_stream_key_matches_receiver_derivation():
    # Receiver (UxPlay) derives key = SHA512("AirPlayStreamKey"+id || aeskey)[:16]
    import hashlib

    session_key = bytes(range(16))
    sid = 42
    key, iv = mirror.derive_stream_keys(session_key, sid)
    exp_key = hashlib.sha512(b"AirPlayStreamKey42" + session_key).digest()[:16]
    exp_iv = hashlib.sha512(b"AirPlayStreamIV42" + session_key).digest()[:16]
    assert key == exp_key and iv == exp_iv


def test_mirror_frame_header_layout():
    pkt = mirror.frame_video_packet(b"payload", ntp_timestamp=0x1122334455667788)
    assert len(pkt) == 128 + len(b"payload")
    import struct

    assert struct.unpack("<I", pkt[0:4])[0] == len(b"payload")
    assert struct.unpack(">Q", pkt[8:16])[0] == 0x1122334455667788


# ---- pairing crypto plumbing (transient handshake, mocked transport) ----
def test_transient_pairing_flow_with_fake_receiver():
    """Drive TransientPairing against an in-process SRP receiver to prove the
    HKDF/SRP/TLV8 wiring produces a matching shared secret."""
    import hashlib
    import os as _os

    from luma_cast_airplay.pairing import TransientPairing

    group = srp.GROUP_3072_SHA512
    N, g = group.N, group.g
    H = hashlib.sha512
    salt = _os.urandom(16)
    username, password = b"Pair-Setup", b"3939"
    x = int.from_bytes(H(salt + H(username + b":" + password).digest()).digest(), "big")
    v = pow(g, x, N)
    b = int.from_bytes(_os.urandom(32), "big")

    def i2b(val):
        return val.to_bytes((val.bit_length() + 7) // 8, "big")

    def pad(val):
        return val.to_bytes((N.bit_length() + 7) // 8, "big")

    k = int.from_bytes(H(pad(N) + pad(g)).digest(), "big")
    B = (k * v + pow(g, b, N)) % N
    state = {}

    async def fake_post(path, body, headers):
        if path == "/pair-pin-start":
            return b""
        req = tlv8.decode(body)
        seq = req[tlv8.Tag.STATE]
        if seq == b"\x01":
            return tlv8.encode({
                tlv8.Tag.STATE: b"\x02",
                tlv8.Tag.SALT: salt,
                tlv8.Tag.PUBLIC_KEY: i2b(B),
            })
        # seq 3: verify client proof, return M2. HAP/transient uses the
        # standard SRP session key K = H(S) (not Apple's legacy double hash).
        A = int.from_bytes(req[tlv8.Tag.PUBLIC_KEY], "big")
        u = int.from_bytes(H(pad(A) + pad(B)).digest(), "big")
        S = pow(A * pow(v, u, N), b, N)
        K = H(i2b(S)).digest()
        state["shared"] = K[:32]
        M2 = H(i2b(A) + req[tlv8.Tag.PROOF] + K).digest()
        return tlv8.encode({tlv8.Tag.STATE: b"\x04", tlv8.Tag.PROOF: M2})

    tp = TransientPairing(fake_post)
    shared = asyncio.run(tp.run())
    assert shared == state["shared"]
    assert len(shared) == 32
