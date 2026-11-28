# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""AirPlay sender pairing: transient and HomeKit (HAP) pair-setup/pair-verify.

* **Transient** (``X-Apple-HKP: 4``): SRP-6a M1–M4 with the fixed code 3939
  and ``Flags = Transient``. No ``/pair-pin-start``, nothing persisted. The SRP
  session key keys the encrypted control channel.
* **HomeKit PIN pairing** (``X-Apple-HKP: 3``): ``/pair-pin-start`` makes the
  receiver show a code; SRP-6a (3072-bit, SHA-512) with that code, then M5/M6
  exchange Ed25519 long-term keys under ChaCha20-Poly1305. The result is a
  persistent :class:`Credentials`.
* **Pair-verify**: X25519 + Ed25519 mutual authentication with a stored
  credential; the X25519 secret keys the encrypted control channel.

Control-channel keys, for both paths:
``HKDF-SHA512(salt="Control-Salt", info="Control-Write-Encryption-Key")`` for
what the sender writes and ``"Control-Read-Encryption-Key"`` for what it reads.

Clean-room interoperability implementation from public HAP/AirPlay
documentation, cross-checked against pyatv (MIT) and pair_ap (MIT); no
third-party code is copied. No FairPlay material anywhere — see ``mirror.py``
and ``docs/research/airplay-sender.md``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Awaitable, Callable, Dict, Optional

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import tlv8
from .hap_session import HapSession
from .srp import GROUP_3072_SHA512, SRPClient, SRPError

TRANSIENT_PIN = "3939"

HKP_HOMEKIT = 3
HKP_TRANSIENT = 4

CONTROL_SALT = "Control-Salt"
CONTROL_WRITE_INFO = "Control-Write-Encryption-Key"
CONTROL_READ_INFO = "Control-Read-Encryption-Key"


def pairing_headers(hkp: int) -> Dict[str, str]:
    return {
        "User-Agent": "AirPlay/320.20 Luma-Cast/1.0",
        "Connection": "keep-alive",
        "X-Apple-HKP": str(hkp),
        "Content-Type": "application/octet-stream",
    }


class PairingError(Exception):
    """Pairing failed. ``code`` is the HAP TLV error code when the receiver sent one."""

    def __init__(self, message: str, *, step: str = "", code: Optional[int] = None) -> None:
        super().__init__(message)
        self.step = step
        self.code = code

    @property
    def wrong_code(self) -> bool:
        return self.code == tlv8.Error.AUTHENTICATION


def hkdf(salt: str, info: str, shared: bytes, length: int = 32) -> bytes:
    return HKDF(
        algorithm=hashes.SHA512(), length=length, salt=salt.encode(), info=info.encode(),
    ).derive(shared)


def control_session(shared: bytes) -> HapSession:
    """The encrypted control channel cipher for a pairing shared secret."""
    return HapSession(
        write_key=hkdf(CONTROL_SALT, CONTROL_WRITE_INFO, shared),
        read_key=hkdf(CONTROL_SALT, CONTROL_READ_INFO, shared),
    )


def _pad_nonce(label: bytes) -> bytes:
    return b"\x00" * (12 - len(label)) + label


@dataclass
class Credentials:
    """A persistent HomeKit pairing with one receiver."""

    client_id: bytes  # our pairing identifier
    ltsk: bytes  # our Ed25519 long-term private seed (32 bytes) - secret
    atv_id: bytes  # the receiver's pairing identifier
    atv_ltpk: bytes  # the receiver's Ed25519 long-term public key

    def to_hex(self) -> str:
        return ":".join(b.hex() for b in (self.client_id, self.ltsk, self.atv_id, self.atv_ltpk))

    @classmethod
    def from_hex(cls, text: str) -> "Credentials":
        parts = text.split(":")
        if len(parts) != 4:
            raise ValueError("bad credential format")
        return cls(*(bytes.fromhex(p) for p in parts))

    def __repr__(self) -> str:  # never print the secret seed
        return f"Credentials(client_id={self.client_id!r}, atv_id={self.atv_id!r})"


# async def post(path, body: bytes, headers: dict) -> bytes (raises on HTTP errors)
PostFn = Callable[[str, bytes, Dict[str, str]], Awaitable[bytes]]


def _parse(raw: bytes, step: str, expect_state: int, *required: int) -> Dict[int, bytes]:
    try:
        items = tlv8.decode(raw)
    except tlv8.TLVError as exc:
        raise PairingError(f"{step}: receiver reply is not TLV8 ({exc})", step=step) from exc
    if tlv8.Tag.ERROR in items:
        code = items[tlv8.Tag.ERROR][0] if items[tlv8.Tag.ERROR] else tlv8.Error.UNKNOWN
        raise PairingError(f"{step}: receiver refused: {tlv8.error_text(code)}", step=step, code=code)
    state = items.get(tlv8.Tag.STATE, b"")
    if state and state[0] != expect_state:
        raise PairingError(f"{step}: expected state {expect_state}, got {state[0]}", step=step)
    missing = [tlv8.TAG_NAMES.get(t, hex(t)) for t in required if t not in items]
    if missing:
        raise PairingError(f"{step}: reply lacks {', '.join(missing)}", step=step)
    return items


def _srp_exchange(srp: SRPClient, m2: Dict[int, bytes], step: str) -> bytes:
    try:
        A, M1 = srp.process(m2[tlv8.Tag.SALT], m2[tlv8.Tag.PUBLIC_KEY])
    except SRPError as exc:
        raise PairingError(f"{step}: {exc}", step=step) from exc
    return tlv8.encode({tlv8.Tag.STATE: b"\x03", tlv8.Tag.PUBLIC_KEY: A, tlv8.Tag.PROOF: M1})


class TransientPairing:
    """SRP M1–M4 with the fixed transient code; nothing is persisted."""

    def __init__(self, post: PostFn) -> None:
        self._post = post
        self.headers = pairing_headers(HKP_TRANSIENT)
        self.session_key: bytes = b""
        self.shared_secret: bytes = b""

    async def run(self) -> bytes:
        m1 = tlv8.encode({
            tlv8.Tag.METHOD: b"\x00",
            tlv8.Tag.STATE: b"\x01",
            tlv8.Tag.FLAGS: bytes([tlv8.FLAG_TRANSIENT]),
        })
        m2 = _parse(await self._post("/pair-setup", m1, self.headers),
                    "transient M2", 2, tlv8.Tag.SALT, tlv8.Tag.PUBLIC_KEY)
        srp = SRPClient(GROUP_3072_SHA512, b"Pair-Setup", TRANSIENT_PIN.encode())
        m3 = _srp_exchange(srp, m2, "transient M3")
        m4 = _parse(await self._post("/pair-setup", m3, self.headers),
                    "transient M4", 4, tlv8.Tag.PROOF)
        if not srp.verify_M2(m4[tlv8.Tag.PROOF]):
            raise PairingError("transient M4: the receiver's SRP proof is wrong", step="transient M4")
        self.session_key = srp.K
        self.shared_secret = srp.K[:32]
        return self.shared_secret

    def control(self) -> HapSession:
        return control_session(self.session_key)


class HapPairSetup:
    """HomeKit pair-setup with the code shown on the receiver.

    ``start()`` asks the receiver to show its code; ``finish(pin)`` runs M1–M6
    and returns persistent :class:`Credentials`.
    """

    def __init__(self, post: PostFn, hkp_type: int = HKP_HOMEKIT) -> None:
        self._post = post
        self.headers = pairing_headers(hkp_type)
        self._signing = Ed25519PrivateKey.generate()
        self._pairing_id = str(uuid.uuid4()).upper().encode()

    async def start(self) -> None:
        await self._post("/pair-pin-start", b"", self.headers)

    async def finish(self, pin: str) -> Credentials:
        m1 = tlv8.encode({tlv8.Tag.METHOD: b"\x00", tlv8.Tag.STATE: b"\x01"})
        m2 = _parse(await self._post("/pair-setup", m1, self.headers),
                    "pair-setup M2", 2, tlv8.Tag.SALT, tlv8.Tag.PUBLIC_KEY)
        srp = SRPClient(GROUP_3072_SHA512, b"Pair-Setup", pin.encode())
        m3 = _srp_exchange(srp, m2, "pair-setup M3")
        m4 = _parse(await self._post("/pair-setup", m3, self.headers),
                    "pair-setup M4", 4, tlv8.Tag.PROOF)
        if not srp.verify_M2(m4[tlv8.Tag.PROOF]):
            raise PairingError("pair-setup M4: the receiver's SRP proof is wrong", step="pair-setup M4")

        K = srp.K
        encrypt_key = hkdf("Pair-Setup-Encrypt-Salt", "Pair-Setup-Encrypt-Info", K)
        controller_x = hkdf("Pair-Setup-Controller-Sign-Salt", "Pair-Setup-Controller-Sign-Info", K)
        ltpk = self._signing.public_key().public_bytes_raw()
        signature = self._signing.sign(controller_x + self._pairing_id + ltpk)
        sub = tlv8.encode({
            tlv8.Tag.IDENTIFIER: self._pairing_id,
            tlv8.Tag.PUBLIC_KEY: ltpk,
            tlv8.Tag.SIGNATURE: signature,
        })
        chacha = ChaCha20Poly1305(encrypt_key)
        m5 = tlv8.encode({
            tlv8.Tag.STATE: b"\x05",
            tlv8.Tag.ENCRYPTED_DATA: chacha.encrypt(_pad_nonce(b"PS-Msg05"), sub, None),
        })
        m6 = _parse(await self._post("/pair-setup", m5, self.headers),
                    "pair-setup M6", 6, tlv8.Tag.ENCRYPTED_DATA)
        try:
            inner = tlv8.decode(chacha.decrypt(_pad_nonce(b"PS-Msg06"), m6[tlv8.Tag.ENCRYPTED_DATA], None))
        except (InvalidTag, tlv8.TLVError) as exc:
            raise PairingError("pair-setup M6: could not decrypt the receiver's identity",
                               step="pair-setup M6") from exc
        try:
            atv_id = inner[tlv8.Tag.IDENTIFIER]
            atv_ltpk = inner[tlv8.Tag.PUBLIC_KEY]
            atv_sig = inner[tlv8.Tag.SIGNATURE]
        except KeyError as exc:
            raise PairingError("pair-setup M6: receiver identity incomplete", step="pair-setup M6") from exc
        accessory_x = hkdf("Pair-Setup-Accessory-Sign-Salt", "Pair-Setup-Accessory-Sign-Info", K)
        try:
            Ed25519PublicKey.from_public_bytes(atv_ltpk).verify(atv_sig, accessory_x + atv_id + atv_ltpk)
        except (InvalidSignature, ValueError) as exc:
            raise PairingError("pair-setup M6: receiver signature invalid", step="pair-setup M6") from exc

        return Credentials(
            client_id=self._pairing_id,
            ltsk=self._signing.private_bytes_raw(),
            atv_id=atv_id,
            atv_ltpk=atv_ltpk,
        )


class HapPairVerify:
    """HomeKit pair-verify with a stored credential."""

    def __init__(self, post: PostFn, credentials: Credentials, hkp_type: int = HKP_HOMEKIT) -> None:
        self._post = post
        self._cred = credentials
        self._priv = X25519PrivateKey.generate()
        self._pub = self._priv.public_key().public_bytes_raw()
        self.headers = pairing_headers(hkp_type)
        self.shared: bytes = b""

    async def run(self) -> bytes:
        m1 = tlv8.encode({tlv8.Tag.STATE: b"\x01", tlv8.Tag.PUBLIC_KEY: self._pub})
        m2 = _parse(await self._post("/pair-verify", m1, self.headers),
                    "pair-verify M2", 2, tlv8.Tag.PUBLIC_KEY, tlv8.Tag.ENCRYPTED_DATA)
        server_pub = m2[tlv8.Tag.PUBLIC_KEY]
        try:
            shared = self._priv.exchange(X25519PublicKey.from_public_bytes(server_pub))
        except ValueError as exc:
            raise PairingError("pair-verify M2: bad receiver key", step="pair-verify M2") from exc
        chacha = ChaCha20Poly1305(hkdf("Pair-Verify-Encrypt-Salt", "Pair-Verify-Encrypt-Info", shared))
        try:
            inner = tlv8.decode(chacha.decrypt(_pad_nonce(b"PV-Msg02"), m2[tlv8.Tag.ENCRYPTED_DATA], None))
            atv_id = inner[tlv8.Tag.IDENTIFIER]
            atv_sig = inner[tlv8.Tag.SIGNATURE]
        except (InvalidTag, tlv8.TLVError, KeyError) as exc:
            raise PairingError("pair-verify M2: could not read the receiver's identity",
                               step="pair-verify M2") from exc
        if atv_id != self._cred.atv_id:
            raise PairingError("pair-verify M2: a different receiver answered than the one we paired with",
                               step="pair-verify M2")
        try:
            Ed25519PublicKey.from_public_bytes(self._cred.atv_ltpk).verify(
                atv_sig, server_pub + atv_id + self._pub
            )
        except (InvalidSignature, ValueError) as exc:
            raise PairingError("pair-verify M2: receiver signature invalid", step="pair-verify M2") from exc

        our_sig = Ed25519PrivateKey.from_private_bytes(self._cred.ltsk).sign(
            self._pub + self._cred.client_id + server_pub
        )
        sub = tlv8.encode({tlv8.Tag.IDENTIFIER: self._cred.client_id, tlv8.Tag.SIGNATURE: our_sig})
        m3 = tlv8.encode({
            tlv8.Tag.STATE: b"\x03",
            tlv8.Tag.ENCRYPTED_DATA: chacha.encrypt(_pad_nonce(b"PV-Msg03"), sub, None),
        })
        _parse(await self._post("/pair-verify", m3, self.headers), "pair-verify M4", 4)
        self.shared = shared
        return shared

    def control(self) -> HapSession:
        return control_session(self.shared)
