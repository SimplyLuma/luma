# SPDX-License-Identifier: MPL-2.0
"""SPAKE2 (RFC 9382), P256-SHA256-HKDF-HMAC, for the browser receiver's room code.

The browser side (web/beam-crypto.mjs) implements the same suite; both are checked
against the RFC's Appendix B vectors. Arithmetic is plain affine big-integer code:
scalars are ephemeral and used once per join attempt.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import struct
from dataclasses import dataclass

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
G = (
    0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
)
# RFC 9382 section 6, P-256 point generation seeds (compressed SEC1).
M_COMPRESSED = bytes.fromhex("02886e2f97ace46e55ba9dd7242579f2993b64e16ef3dcab95afd497333d8fa12f")
N_COMPRESSED = bytes.fromhex("03d8bbd6c639c62937b04d997f38c3770719c629d7014d49a24b4f98baa1292b49")

Point = tuple[int, int] | None  # None is the point at infinity


class Spake2Error(ValueError):
    pass


def _add(p1: Point, p2: Point) -> Point:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if (y1 + y2) % P == 0:
            return None
        lam = (3 * x1 * x1 + A) * pow(2 * y1, -1, P) % P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (lam * lam - x1 - x2) % P
    return x3, (lam * (x1 - x3) - y1) % P


def _neg(p: Point) -> Point:
    return None if p is None else (p[0], (-p[1]) % P)


def mul(k: int, p: Point) -> Point:
    result: Point = None
    addend = p
    k %= N_ORDER
    while k:
        if k & 1:
            result = _add(result, addend)
        addend = _add(addend, addend)
        k >>= 1
    return result


def on_curve(p: Point) -> bool:
    if p is None:
        return False
    x, y = p
    return 0 <= x < P and 0 <= y < P and (y * y - (x * x * x + A * x + B)) % P == 0


def decode(data: bytes) -> Point:
    if len(data) == 65 and data[0] == 4:
        point = (int.from_bytes(data[1:33], "big"), int.from_bytes(data[33:], "big"))
    elif len(data) == 33 and data[0] in (2, 3):
        x = int.from_bytes(data[1:], "big")
        y = pow((x * x * x + A * x + B) % P, (P + 1) // 4, P)
        if (y & 1) != (data[0] & 1):
            y = P - y
        point = (x, y)
    else:
        raise Spake2Error("bad point encoding")
    if not on_curve(point):
        raise Spake2Error("point not on P-256")
    return point


def encode(p: Point) -> bytes:
    if p is None:
        raise Spake2Error("cannot encode the identity")
    return b"\x04" + p[0].to_bytes(32, "big") + p[1].to_bytes(32, "big")


M = decode(M_COMPRESSED)
N = decode(N_COMPRESSED)


def hkdf(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt or bytes(32), ikm, hashlib.sha256).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def password_scalar(code: str) -> int:
    """w for a room code. No memory-hard function: a code is single-use and the
    exchange admits only online guesses (see README, Security)."""
    digits = "".join(ch for ch in code if ch.isdigit())
    wide = hkdf(digits.encode(), b"luma-beam-web/1", b"room code", 40)
    return int.from_bytes(wide, "big") % N_ORDER


def _lp(data: bytes) -> bytes:
    return struct.pack("<Q", len(data)) + data


@dataclass(frozen=True)
class Keys:
    ke: bytes
    kc_a: bytes
    kc_b: bytes
    transcript: bytes

    def confirmation(self, side: str) -> bytes:
        key = self.kc_a if side == "A" else self.kc_b
        return hmac.new(key, self.transcript, hashlib.sha256).digest()


def key_schedule(id_a: bytes, id_b: bytes, p_a: bytes, p_b: bytes, k: bytes, w: int, aad: bytes = b"") -> Keys:
    tt = _lp(id_a) + _lp(id_b) + _lp(p_a) + _lp(p_b) + _lp(k) + _lp(w.to_bytes(32, "big"))
    digest = hashlib.sha256(tt).digest()
    ke, ka = digest[:16], digest[16:]
    kc = hkdf(ka, b"", b"ConfirmationKeys" + aad, 32)
    return Keys(ke=ke, kc_a=kc[:16], kc_b=kc[16:], transcript=tt)


class Party:
    """One side of SPAKE2. side is "A" (the browser) or "B" (the sender)."""

    def __init__(self, side: str, w: int, id_a: bytes, id_b: bytes, scalar: int | None = None):
        if side not in ("A", "B"):
            raise ValueError(side)
        self.side, self.w, self.id_a, self.id_b = side, w, id_a, id_b
        self._x = scalar if scalar is not None else secrets.randbelow(N_ORDER - 1) + 1
        mask = M if side == "A" else N
        self.message = encode(_add(mul(self._x, G), mul(w, mask)))

    def finish(self, peer_message: bytes) -> Keys:
        peer = decode(peer_message)
        unmask = N if self.side == "A" else M
        k = mul(self._x, _add(peer, _neg(mul(self.w, unmask))))  # cofactor h = 1 on P-256
        if k is None:
            raise Spake2Error("degenerate shared point")
        if self.side == "A":
            return key_schedule(self.id_a, self.id_b, self.message, peer_message, encode(k), self.w)
        return key_schedule(self.id_a, self.id_b, peer_message, self.message, encode(k), self.w)
