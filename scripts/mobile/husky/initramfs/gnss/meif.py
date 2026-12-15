# SPDX-License-Identifier: Apache-2.0
"""BCM47765 passthrough (MEIF) stream and on-chip fix reports (0x8101)."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Packet:
    timestamp: float
    body: bytes

    @property
    def command(self):
        return int.from_bytes(self.body[:2], "little")


class PacketStream:
    def __init__(self):
        self.pending = bytearray()
        self.timestamp = None
        self.escape_timestamp = None
        self.invalid = 0

    def feed(self, timestamp, chunk):
        """Reassemble the escaped GLL stream after stripping RPC chunk lengths."""
        for byte in chunk:
            if self.escape_timestamp is not None:
                start = self.escape_timestamp
                self.escape_timestamp = None
                if byte == 0xc1:
                    self.pending.clear()
                    self.timestamp = start
                    continue
                if byte == 0xc0:
                    byte = 0xc0
                else:
                    if byte == 0xc4 and self.timestamp is not None:
                        packet = Packet(self.timestamp, bytes(self.pending))
                        body = packet.body
                        length = int.from_bytes(body[2:4], "little")
                        checksum = int.from_bytes(body[4:6], "little")
                        expected = (sum(body[:4]) + sum(body[6:-2])) & 0xffff
                        if length >= 6 and len(body) == length + 2 and expected == checksum:
                            yield packet
                        else:
                            self.invalid += 1
                    self.timestamp = None
                    self.pending.clear()
                    continue
            elif byte == 0xc0:
                self.escape_timestamp = timestamp
                continue
            if self.timestamp is not None:
                self.pending.append(byte)
                if len(self.pending) > 3072:
                    self.invalid += 1
                    self.timestamp = None
                    self.pending.clear()


@dataclass(frozen=True)
class OnChipFix:
    reason: int
    batch_tag: int
    position_tag: int
    flags: int
    lms: int
    utc_ms: int | None
    sv_count: int | None
    secondary_sv_count: int | None
    horizontal_accuracy_m: int = field(repr=False)
    position: tuple | None = field(default=None, repr=False)


def decode_onchip_fix(packet, *, include_position=False):
    """Decode sky4's MEIF 0x8101 position blob (layout v3).

    Metadata mode skips coordinate fields. Position, when explicitly enabled,
    is a (latitude degrees, longitude degrees, altitude metres) tuple.
    """
    if packet.command != 0x8101 or len(packet.body) < 10:
        raise ValueError("expected an 8101 compact measurement")
    size = int.from_bytes(packet.body[6:8], "little")
    data = packet.body[8:-2]
    if size < 4 or size > len(data) or size % 4:
        raise ValueError("invalid compact measurement size")
    bits = "".join(f"{int.from_bytes(data[i:i + 4], 'little'):032b}"
                   for i in range(0, size, 4))
    offset = 0

    def take(width, *, signed=False, skip=False):
        nonlocal offset
        start = offset
        offset += width
        if offset > len(bits):
            raise ValueError("truncated compact measurement")
        if skip:
            return None
        value = int(bits[start:offset], 2)
        if signed and value & (1 << (width - 1)):
            value -= 1 << width
        return value

    reason, batch_tag, kind = take(4), take(16), take(3)
    if kind != 3:
        return None
    position_tag = take(16)
    take(96, skip=True)  # Three request-state words enabled in sky4.
    if take(2) or not take(1) or take(8) != 3:
        raise ValueError("unsupported compact position layout")
    flags = sum(take(1) << bit for bit in (1, 2, 0, 3, 5, 4, 10, 6, 7, 9, 8))
    horizontal_accuracy = take(10)
    lms = take(32)
    take(48, skip=True)  # Three signed Q6 velocity components.
    latitude = longitude = altitude = None
    if flags & 1:
        latitude = take(32, signed=True, skip=not include_position)
        longitude = take(32, signed=True, skip=not include_position)
        if flags & 2:
            altitude = take(16, signed=True, skip=not include_position)
            take(16, skip=True)  # Vertical uncertainty.
    for bit in (4, 3):
        if flags & (1 << bit):
            take(32, skip=True)  # Q6 quantity and its uncertainty.
    take(80, skip=True)  # Oscillator and quality fields.
    utc_ms = take(16) * 86_400_000 + take(32) if flags & 0x20 else None
    sv_count = take(8) if flags & 0x40 else None
    secondary_sv_count = take(8) if flags & 0x40 else None
    position = None if latitude is None else (latitude / 2**23, longitude / 2**23, altitude)
    return OnChipFix(reason, batch_tag, position_tag, flags, lms, utc_ms,
                     sv_count, secondary_sv_count, horizontal_accuracy, position)
