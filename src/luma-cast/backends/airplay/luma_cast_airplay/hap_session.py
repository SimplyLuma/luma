# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""ChaCha20-Poly1305 framing for the encrypted AirPlay control channel (HAP).

After pair-verify (or transient pair-setup) the RTSP/HTTP control channel is
encrypted the HomeKit way: the byte stream is cut into frames of at most 1024
plaintext bytes. Each frame is a 2-byte little-endian length (also the AEAD
associated data), the ciphertext, and a 16-byte Poly1305 tag. Each direction
has its own key and its own 64-bit little-endian frame counter, used as the
last 8 bytes of a 12-byte nonce whose first 4 bytes are zero.

Luma-original. The algorithm follows the HAP specification and was
cross-checked against pyatv's ``HAPSession`` (MIT); no code copied.
"""

from __future__ import annotations

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

FRAME_LENGTH = 1024
TAG_LENGTH = 16


class ChannelDecryptError(Exception):
    """A frame from the receiver could not be decrypted."""


class PlaintextReplyError(ChannelDecryptError):
    """The receiver answered in plaintext although the channel is encrypted."""

    def __init__(self, first_line: str) -> None:
        super().__init__(f"receiver replied in plaintext: {first_line!r}")
        self.first_line = first_line


def nonce(counter: int) -> bytes:
    return b"\x00\x00\x00\x00" + counter.to_bytes(8, "little")


class HapSession:
    """Transparent encrypt/decrypt for one control channel."""

    def __init__(self, write_key: bytes, read_key: bytes) -> None:
        self._enc = ChaCha20Poly1305(write_key)
        self._dec = ChaCha20Poly1305(read_key)
        self.frames_out = 0
        self.frames_in = 0
        self._rx = b""

    def encrypt(self, data: bytes) -> bytes:
        out = bytearray()
        for offset in range(0, len(data), FRAME_LENGTH):
            frame = data[offset:offset + FRAME_LENGTH]
            length = len(frame).to_bytes(2, "little")
            out += length + self._enc.encrypt(nonce(self.frames_out), frame, length)
            self.frames_out += 1
        return bytes(out)

    def decrypt(self, data: bytes) -> bytes:
        """Feed raw socket bytes; return whatever plaintext is now complete.

        Partial frames are buffered, so callers may pass arbitrary chunks.
        """
        self._rx += data
        out = bytearray()
        while len(self._rx) >= 2:
            length = int.from_bytes(self._rx[:2], "little")
            if length > FRAME_LENGTH or length == 0:
                head = self._rx[:64]
                if head.startswith((b"RTSP/", b"HTTP/")):
                    raise PlaintextReplyError(
                        head.split(b"\r\n", 1)[0].decode("ascii", "replace")
                    )
                raise ChannelDecryptError(
                    f"invalid encrypted frame length {length} (frame {self.frames_in})"
                )
            need = 2 + length + TAG_LENGTH
            if len(self._rx) < need:
                break
            try:
                out += self._dec.decrypt(nonce(self.frames_in), self._rx[2:need], self._rx[:2])
            except InvalidTag as exc:
                raise ChannelDecryptError(
                    f"encrypted frame {self.frames_in} failed authentication "
                    "(control keys do not match the receiver's)"
                ) from exc
            self.frames_in += 1
            self._rx = self._rx[need:]
        return bytes(out)
