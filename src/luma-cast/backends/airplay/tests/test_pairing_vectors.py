# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Known-answer tests for the pairing primitives: SRP-6a (RFC 5054 Appendix B),
ChaCha20-Poly1305 (RFC 8439 §2.8.2) and the HAP frame layout, HKDF-SHA512
(against an independent RFC 5869 construction) and TLV8."""

import hashlib
import hmac
import os
import sys

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luma_cast_airplay import hap_session, pairing, srp, tlv8  # noqa: E402


def h(text: str) -> bytes:
    return bytes.fromhex("".join(text.split()))


# ---- SRP-6a: RFC 5054 Appendix B (1024-bit group, SHA-1) -----------------
RFC5054_N = int("".join("""
    EEAF0AB9 ADB38DD6 9C33F80A FA8FC5E8 60726187 75FF3C0B 9EA2314C
    9C256576 D674DF74 96EA81D3 383B4813 D692C6E0 E0D5D8E2 50B98BE4
    8E495C1D 6089DAD1 5DC7D7B4 6154D6B6 CE8EF4AD 69B15D49 82559B29
    7BCF1885 C529F566 660E57EC 68EDBC3C 05726CC0 2FD4CBF4 976EAA9A
    FD5138FE 8376435B 9FC61D2F C0EB06E3""".split()), 16)
RFC5054 = dict(
    I=b"alice", P=b"password123", s=h("BEB25379 D1A8581E B5A72767 3A2441EE"),
    k=h("7556AA04 5AEF2CDD 07ABAF0F 665C3E81 8913186F"),
    x=h("94B7555A ABE9127C C58CCF49 93DB6CF8 4D16C124"),
    a=h("60975527 035CF2AD 1989806F 0407210B C81EDC04 E2762A56 AFD529DD DA2D4393"),
    A=h("""61D5E490 F6F1B795 47B0704C 436F523D D0E560F0 C64115BB 72557EC4
           4352E890 3211C046 92272D8B 2D1A5358 A2CF1B6E 0BFCF99F 921530EC
           8E393561 79EAE45E 42BA92AE ACED8251 71E1E8B9 AF6D9C03 E1327F44
           BE087EF0 6530E69F 66615261 EEF54073 CA11CF58 58F0EDFD FE15EFEA
           B349EF5D 76988A36 72FAC47B 0769447B"""),
    B=h("""BD0C6151 2C692C0C B6D041FA 01BB152D 4916A1E7 7AF46AE1 05393011
           BAF38964 DC46A067 0DD125B9 5A981652 236F99D9 B681CBF8 7837EC99
           6C6DA044 53728610 D0C6DDB5 8B318885 D7D82C7F 8DEB75CE 7BD4FBAA
           37089E6F 9C6059F3 88838E7A 00030B33 1EB76840 910440B1 B27AAEAE
           EB4012B7 D7665238 A8E3FB00 4B117B58"""),
    u=h("CE38B959 3487DA98 554ED47D 70A7AE5F 462EF019"),
    S=h("""B0DC82BA BCF30674 AE450C02 87745E79 90A3381F 63B387AA F271A10D
           233861E3 59B48220 F7C4693C 9AE12B0A 6F67809F 0876E2D0 13800D6C
           41BB59B6 D5979B5C 00A172B4 A2A5903A 0BDCAF8A 709585EB 2AFAFA8F
           3499B200 210DCC1F 10EB3394 3CD67FC8 8A2F39A4 BE5BEC4E C0A3212D
           C346D7E4 74B29EDE 8A469FFE CA686E5A"""),
)


def test_srp_rfc5054_appendix_b_vectors():
    group = srp.Group(RFC5054_N, 2, "sha1")
    v = RFC5054
    client = srp.SRPClient(group, v["I"], v["P"], a=int.from_bytes(v["a"], "big"))
    assert client.public == v["A"]
    A, M1 = client.process(v["s"], v["B"])
    assert A == v["A"]
    assert client.k == int.from_bytes(v["k"], "big")
    assert client.x == int.from_bytes(v["x"], "big")
    assert client.u == int.from_bytes(v["u"], "big")
    assert client._premaster == int.from_bytes(v["S"], "big")
    # K and M1 per the SRP-6a/HAP definitions over the RFC premaster secret.
    K = hashlib.sha1(v["S"]).digest()
    assert client.K == K
    hx = bytes(p ^ q for p, q in zip(hashlib.sha1(srp.int_to_bytes(RFC5054_N)).digest(),
                                     hashlib.sha1(b"\x02").digest()))
    assert M1 == hashlib.sha1(hx + hashlib.sha1(b"alice").digest() + v["s"] + v["A"] + v["B"] + K).digest()
    assert client.verify_M2(hashlib.sha1(v["A"] + M1 + K).digest())
    assert not client.verify_M2(b"\x00" * 20)


def test_srp_rejects_illegal_server_value():
    client = srp.SRPClient(srp.GROUP_3072_SHA512, b"Pair-Setup", b"3939")
    with pytest.raises(srp.SRPError):
        client.process(os.urandom(16), srp.pad(srp.GROUP_3072_SHA512.N, srp.GROUP_3072_SHA512))


def test_hap_group_is_rfc5054_3072_with_generator_5():
    g = srp.GROUP_3072_SHA512
    assert g.N.bit_length() == 3072 and g.g == 5 and g.hash_name == "sha512"
    # RFC 3526 / RFC 5054 3072-bit MODP prime: 2^3072 - 2^3008 - 1 + 2^64 * floor(2^2942 pi + 1690314)
    assert g.N >> 3008 == (1 << 64) - 1 and g.N & ((1 << 64) - 1) == (1 << 64) - 1
    assert pow(2, g.N - 1, g.N) == 1  # Fermat probable-prime check


# ---- ChaCha20-Poly1305: RFC 8439 §2.8.2 + HAP framing ------------------------
RFC8439_PLAINTEXT = (b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip "
                     b"for the future, sunscreen would be it.")
RFC8439_KEY = bytes(range(0x80, 0xA0))
RFC8439_NONCE = h("07000000") + h("4041424344454647")
RFC8439_AAD = h("50515253c0c1c2c3c4c5c6c7")
RFC8439_CT = h("""d31a8d34648e60db7b86afbc53ef7ec2 a4aded51296e08fea9e2b5a736ee62d6
                  3dbea45e8ca9671282fafb69da92728b 1a71de0a9e060b2905d6a5b67ecd3b36
                  92ddbd7f2d778b8c9803aee328091b58 fab324e4fad675945585808b4831d7bc
                  3ff4def08e4b7a9de576d26586cec64b 6116""")
RFC8439_TAG = h("1ae10b594f09e26a7e902ecbd0600691")


def test_chacha20_poly1305_rfc8439_vector():
    sealed = ChaCha20Poly1305(RFC8439_KEY).encrypt(RFC8439_NONCE, RFC8439_PLAINTEXT, RFC8439_AAD)
    assert sealed == RFC8439_CT + RFC8439_TAG


def test_hap_nonce_layout():
    assert hap_session.nonce(0) == bytes(12)
    assert hap_session.nonce(1) == b"\x00\x00\x00\x00\x01" + bytes(7)
    assert hap_session.nonce(0x0102) == b"\x00\x00\x00\x00\x02\x01" + bytes(6)


def test_hap_frames_split_at_1024_and_bind_the_length():
    wkey, rkey = bytes(range(32)), bytes(range(32, 64))
    session = hap_session.HapSession(write_key=wkey, read_key=rkey)
    data = bytes(i % 251 for i in range(1500))
    wire = session.encrypt(data)
    assert len(wire) == (2 + 1024 + 16) + (2 + 476 + 16)
    assert wire[:2] == b"\x00\x04"
    first, second = wire[:1042], wire[1042:]
    assert second[:2] == (476).to_bytes(2, "little")
    # Decrypt each frame independently of HapSession.
    aead = ChaCha20Poly1305(wkey)
    assert aead.decrypt(bytes(4) + (0).to_bytes(8, "little"), first[2:], first[:2]) == data[:1024]
    assert aead.decrypt(bytes(4) + (1).to_bytes(8, "little"), second[2:], second[:2]) == data[1024:]
    assert session.frames_out == 2


def test_hap_decrypt_reassembles_byte_by_byte_and_rejects_tampering():
    wkey, rkey = os.urandom(32), os.urandom(32)
    sender = hap_session.HapSession(write_key=wkey, read_key=rkey)
    receiver = hap_session.HapSession(write_key=rkey, read_key=wkey)
    message = b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n\r\n" + os.urandom(3000)
    wire = sender.encrypt(message)
    out = b"".join(receiver.decrypt(wire[i:i + 1]) for i in range(len(wire)))
    assert out == message

    tampered = bytearray(sender.encrypt(b"hello"))
    tampered[5] ^= 1
    with pytest.raises(hap_session.ChannelDecryptError):
        receiver.decrypt(bytes(tampered))


def test_hap_decrypt_detects_a_plaintext_reply():
    session = hap_session.HapSession(write_key=os.urandom(32), read_key=os.urandom(32))
    with pytest.raises(hap_session.PlaintextReplyError) as caught:
        session.decrypt(b"RTSP/1.0 470 Connection Authorization Required\r\nCSeq: 5\r\n\r\n")
    assert caught.value.first_line == "RTSP/1.0 470 Connection Authorization Required"


# ---- HKDF-SHA512 control keys ----------------------------------------------------
def _rfc5869_hkdf_sha512(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha512).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha512).digest()
        out += block
        counter += 1
    return out[:length]


def test_control_keys_match_independent_hkdf():
    shared = bytes(range(64))
    session = pairing.control_session(shared)
    write = _rfc5869_hkdf_sha512(b"Control-Salt", shared, b"Control-Write-Encryption-Key", 32)
    read = _rfc5869_hkdf_sha512(b"Control-Salt", shared, b"Control-Read-Encryption-Key", 32)
    assert write != read
    probe = session.encrypt(b"x")
    assert ChaCha20Poly1305(write).decrypt(bytes(12), probe[2:], probe[:2]) == b"x"
    peer = hap_session.HapSession(write_key=read, read_key=write)
    assert session.decrypt(peer.encrypt(b"reply")) == b"reply"


# ---- TLV8 ---------------------------------------------------------------------------
def test_tlv8_exact_bytes_and_fragment_boundaries():
    assert tlv8.encode({tlv8.Tag.METHOD: b"\x00", tlv8.Tag.STATE: b"\x01",
                        tlv8.Tag.FLAGS: b"\x10"}) == h("000100 060101 130110")
    assert tlv8.encode({tlv8.Tag.STATE: b""}) == b"\x06\x00"
    for size in (254, 255, 256, 510, 511, 768):
        value = os.urandom(size)
        wire = tlv8.encode({tlv8.Tag.PUBLIC_KEY: value, tlv8.Tag.STATE: b"\x03"})
        assert len(wire) == size + 2 * (-(-size // 255)) + 3
        assert tlv8.decode(wire) == {tlv8.Tag.PUBLIC_KEY: value, tlv8.Tag.STATE: b"\x03"}
    # Two separate short items of the same tag are not merged.
    assert tlv8.decode(h("0101aa 0101bb")) == {0x01: b"\xbb"}


def test_tlv8_truncated_input_raises():
    with pytest.raises(tlv8.TLVError):
        tlv8.decode(b"\x03\x10abc")
    with pytest.raises(tlv8.TLVError):
        tlv8.decode(b"\x06")


def test_tlv8_describe_hides_values():
    wire = tlv8.encode({tlv8.Tag.STATE: b"\x03", tlv8.Tag.PUBLIC_KEY: b"\xAB" * 384,
                        tlv8.Tag.PROOF: b"\xCD" * 64})
    text = tlv8.describe(wire)
    assert text == "State=3 PublicKey[384] Proof[64]"
    assert tlv8.describe(tlv8.encode({tlv8.Tag.ERROR: b"\x02"})) == "Error=2"


def test_credentials_repr_never_shows_the_secret_seed():
    creds = pairing.Credentials(b"ID", b"\x11" * 32, b"TV", b"\x22" * 32)
    assert "11" * 8 not in repr(creds)
    assert pairing.Credentials.from_hex(creds.to_hex()) == creds
