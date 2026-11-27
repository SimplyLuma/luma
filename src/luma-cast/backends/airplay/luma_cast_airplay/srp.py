# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""A compact SRP-6a client for AirPlay pairing.

AirPlay uses SRP-6a in two shapes:

* **HomeKit / transient** (``/pair-setup`` with ``X-Apple-HKP``): RFC 5054
  group 3072, SHA-512, username ``"Pair-Setup"``, password is the on-screen
  code (or the fixed transient code 3939). Session key ``K = H(S)``.
* **Legacy** (``/pair-setup-pin``): RFC 5054 group 2048, SHA-1, with Apple's
  modification that the session key is ``H(S || 00000000) || H(S || 00000001)``.

Both use the RFC 5054 definitions ``k = H(N | PAD(g))``,
``u = H(PAD(A) | PAD(B))``, ``x = H(s | H(I | ":" | P))`` and the proofs
``M1 = H(H(N) xor H(g) | H(I) | s | A | B | K)``, ``M2 = H(A | M1 | K)``.
``tests/test_pairing_vectors.py`` checks this code against the RFC 5054
Appendix B vectors.

Luma-original, over Python integers; no third-party SRP library. Parameter
choices were cross-checked against pyatv (MIT) without copying code.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Tuple

# RFC 5054 Appendix A group parameters (N, g).
_N_2048_HEX = (
    "AC6BDB41324A9A9BF166DE5E1389582FAF72B6651987EE07FC3192943DB56050"
    "A37329CBB4A099ED8193E0757767A13DD52312AB4B03310DCD7F48A9DA04FD50"
    "E8083969EDB767B0CF6095179A163AB3661A05FBD5FAAAE82918A9962F0B93B8"
    "55F97993EC975EEAA80D740ADBF4FF747359D041D5C33EA71D281E446B14773B"
    "CA97B43A23FB801676BD207A436C6481F1D2B9078717461A5B9D32E688F87748"
    "544523B524B0D57D5EA77A2775D2ECFA032CFBDBF52FB3786160279004E57AE6"
    "AF874E7303CE53299CCC041C7BC308D82A5698F3A8D0C38271AE35F8E9DBFBB6"
    "94B5C803D89F7AE435DE236D525F54759B65E372FCD68EF20FA7111F9E4AFF73"
)
_N_3072_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74"
    "020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437"
    "4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05"
    "98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB"
    "9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718"
    "3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D04507A33"
    "A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864"
    "D87602733EC86A64521F2B18177B200CBBE117577A615D6C770988C0BAD946E2"
    "08E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF"
)


@dataclass(frozen=True)
class Group:
    N: int
    g: int
    hash_name: str

    def hash(self):
        return hashlib.new(self.hash_name)

    @property
    def size(self) -> int:
        return (self.N.bit_length() + 7) // 8


GROUP_3072_SHA512 = Group(int(_N_3072_HEX, 16), 5, "sha512")
GROUP_2048_SHA1 = Group(int(_N_2048_HEX, 16), 2, "sha1")


def int_to_bytes(value: int) -> bytes:
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def pad(value: int, group: Group) -> bytes:
    return value.to_bytes(group.size, "big")


def H(group: Group, *chunks: bytes) -> bytes:
    h = group.hash()
    for c in chunks:
        h.update(c)
    return h.digest()


def H_int(group: Group, *chunks: bytes) -> int:
    return int.from_bytes(H(group, *chunks), "big")


class SRPError(ValueError):
    pass


class SRPClient:
    """SRP-6a client for one pairing exchange.

    Intermediate values (``k``, ``x``, ``u``) are kept on the instance so the
    RFC vectors can be checked; nothing here is ever logged.
    """

    def __init__(self, group: Group, username: bytes, password: bytes,
                 apple_session_key: bool = False, a: int | None = None) -> None:
        self.group = group
        self.username = username
        self.password = password
        self._apple_session_key = apple_session_key
        self.a = a if a is not None else int.from_bytes(os.urandom(32), "big")
        self.A = pow(group.g, self.a, group.N)
        self.k = 0
        self.x = 0
        self.u = 0
        self._premaster = 0
        self.K: bytes = b""
        self.M1: bytes = b""

    @property
    def public(self) -> bytes:
        return int_to_bytes(self.A)

    def _session_key(self, S: int) -> bytes:
        group = self.group
        s_bytes = int_to_bytes(S)
        if self._apple_session_key:
            return H(group, s_bytes, b"\x00\x00\x00\x00") + H(group, s_bytes, b"\x00\x00\x00\x01")
        return H(group, s_bytes)

    def process(self, salt: bytes, B_bytes: bytes) -> Tuple[bytes, bytes]:
        """Consume the receiver's (salt, B); return (A, M1) to send back."""
        group = self.group
        N, g = group.N, group.g
        B = int.from_bytes(B_bytes, "big")
        if B % N == 0:
            raise SRPError("receiver sent an illegal SRP public value (B mod N == 0)")

        self.k = H_int(group, pad(N, group), pad(g, group))
        self.u = H_int(group, pad(self.A, group), pad(B, group))
        if self.u == 0:
            raise SRPError("SRP scrambling parameter u is zero")

        inner = H(group, self.username, b":", self.password)
        self.x = int.from_bytes(H(group, salt, inner), "big")

        base = (B - self.k * pow(g, self.x, N)) % N
        self._premaster = pow(base, self.a + self.u * self.x, N)
        self.K = self._session_key(self._premaster)

        h_xor = bytes(p ^ q for p, q in zip(H(group, int_to_bytes(N)), H(group, int_to_bytes(g))))
        self.M1 = H(group, h_xor, H(group, self.username), salt,
                    int_to_bytes(self.A), int_to_bytes(B), self.K)
        return self.public, self.M1

    def verify_M2(self, M2: bytes) -> bool:
        """Verify the receiver's proof M2 = H(A | M1 | K) in constant time."""
        expected = H(self.group, int_to_bytes(self.A), self.M1, self.K)
        return hmac.compare_digest(expected, bytes(M2))
