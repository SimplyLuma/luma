# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""HomeKit TLV8 encoding used by AirPlay HAP pairing.

TLV8 is the HomeKit Accessory Protocol type-length-value format: a one-byte
type, a one-byte length and the value. A value longer than 255 bytes is split
into consecutive items of the same type; every fragment but the last is exactly
255 bytes long. Luma-original.
"""

from __future__ import annotations

from typing import Dict


class Tag:
    METHOD = 0x00
    IDENTIFIER = 0x01
    SALT = 0x02
    PUBLIC_KEY = 0x03
    PROOF = 0x04
    ENCRYPTED_DATA = 0x05
    STATE = 0x06  # SeqNo
    ERROR = 0x07
    RETRY_DELAY = 0x08
    CERTIFICATE = 0x09
    SIGNATURE = 0x0A
    PERMISSIONS = 0x0B
    FRAGMENT_DATA = 0x0C
    FRAGMENT_LAST = 0x0D
    NAME = 0x11
    FLAGS = 0x13
    SEPARATOR = 0xFF


TAG_NAMES: Dict[int, str] = {
    value: name.title().replace("_", "")
    for name, value in vars(Tag).items()
    if not name.startswith("_")
}

# HAP pairing flags (the Flags item is sent as a single byte by current senders).
FLAG_TRANSIENT = 0x10
FLAG_SPLIT = 0x01000000


class Error:
    UNKNOWN = 1
    AUTHENTICATION = 2
    BACKOFF = 3
    MAX_PEERS = 4
    MAX_TRIES = 5
    UNAVAILABLE = 6
    BUSY = 7


ERROR_TEXT: Dict[int, str] = {
    Error.UNKNOWN: "unknown error",
    Error.AUTHENTICATION: "authentication failed (wrong or expired code)",
    Error.BACKOFF: "too many attempts, the receiver asks us to wait",
    Error.MAX_PEERS: "the receiver has no room for another pairing",
    Error.MAX_TRIES: "too many failed attempts",
    Error.UNAVAILABLE: "pairing is not available right now",
    Error.BUSY: "the receiver is busy with another pairing",
}

# Items whose values are small, non-secret numbers and are safe to log.
_LOGGABLE_VALUES = {Tag.STATE, Tag.METHOD, Tag.ERROR, Tag.FLAGS, Tag.RETRY_DELAY}


class TLVError(ValueError):
    """The bytes are not well-formed TLV8."""


def error_text(code: int) -> str:
    return ERROR_TEXT.get(code, f"error {code}")


def encode(items: Dict[int, bytes]) -> bytes:
    out = bytearray()
    for tag, value in items.items():
        value = bytes(value)
        if not value:
            out += bytes([tag, 0])
            continue
        for offset in range(0, len(value), 255):
            chunk = value[offset:offset + 255]
            out += bytes([tag, len(chunk)]) + chunk
    return bytes(out)


def decode(data: bytes) -> Dict[int, bytes]:
    result: Dict[int, bytes] = {}
    offset = 0
    last_tag = None
    last_length = 0
    data = bytes(data)
    while offset < len(data):
        if offset + 2 > len(data):
            raise TLVError(f"truncated TLV8 item header at byte {offset}")
        tag = data[offset]
        length = data[offset + 1]
        end = offset + 2 + length
        if end > len(data):
            raise TLVError(
                f"TLV8 item 0x{tag:02x} claims {length} bytes, only {len(data) - offset - 2} left"
            )
        value = data[offset + 2:end]
        if tag == last_tag and last_length == 255:
            result[tag] += value  # continuation fragment
        else:
            result[tag] = value
        last_tag, last_length = tag, length
        offset = end
    return result


def describe(data: bytes) -> str:
    """A log-safe summary: item names and lengths; values only for small,
    non-secret fields (State, Method, Error, Flags, RetryDelay)."""
    try:
        items = decode(data)
    except TLVError as exc:
        return f"<undecodable TLV8, {len(data)} bytes: {exc}>"
    parts = []
    for tag, value in items.items():
        name = TAG_NAMES.get(tag, f"0x{tag:02x}")
        if tag in _LOGGABLE_VALUES and len(value) <= 4:
            parts.append(f"{name}={int.from_bytes(value, 'little')}")
        else:
            parts.append(f"{name}[{len(value)}]")
    return " ".join(parts) or "<empty TLV8>"
