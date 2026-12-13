# SPDX-License-Identifier: Apache-2.0
"""BCM47765 host transport: SSI framing, patch download and firmware start.

Frame layout, sequence seeds and the post-download sequence were worked out
from the receiver's traffic; evidence in the Luma husky bring-up notes.
"""

import errno
import os
import re
import select
import struct
import time


START = b"\xb0\x00"


END = b"\xb0\x01"


ESCAPES = {0xB0: 3, 0x11: 4, 0x13: 5}


UNESCAPE = {value: key for key, value in ESCAPES.items()}


DEVICE = "/dev/gnss0"


class ProtocolError(Exception):
    pass


def crc8(data, value=0):
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = ((value << 1) ^ (0x4D if value & 0x80 else 0)) & 0xFF
    return value


def checksum(data):
    value = crc8(data)
    return ((value << 4) | (value >> 4)) & 0xFF


def frame(seq, flags, fields=b"", payload=b""):
    """Encode only the short frame shapes used by the gate 2 host."""
    if len(payload) > 255:
        # Field 0x40 holds the length high byte; it sorts after fields 1/2/4/8/0x10/0x20.
        if len(payload) > 0x7FFF or flags & ~0x3F:
            raise ProtocolError("outgoing frame too long")
        flags |= 0x40
        fields += bytes((len(payload) >> 8,))
    body = bytes((seq, len(payload) & 0xFF, flags & 0xFF))
    if flags & 0xFF00:
        body = body[:2] + bytes((body[2] | 0x80, flags >> 8))
    body += fields + payload
    body += bytes((checksum(body[1:]),))
    escaped = bytearray(START)
    for byte in body:
        if byte in ESCAPES:
            escaped.extend((0xB0, ESCAPES[byte]))
        else:
            escaped.append(byte)
    return bytes(escaped) + END


def decode(body):
    if len(body) < 4 or checksum(body[1:-1]) != body[-1]:
        raise ProtocolError("invalid transport frame length or CRC")
    seq, length, flags = body[:3]
    index = 3
    if flags & 0x80:
        if len(body) < 5:
            raise ProtocolError("truncated extended flags")
        flags = (flags & 0x7F) | (body[index] << 8)
        index += 1
    fields = {}
    for flag in (1, 2, 4, 8, 0x10, 0x20, 0x40, 0x100, 0x200):
        if flags & flag:
            if index >= len(body) - 1:
                raise ProtocolError("truncated transport fields")
            fields[flag] = body[index]
            index += 1
    payload = body[index:-1]
    if flags & ~0x37F or len(payload) != length + (fields.get(0x40, 0) << 8):
        raise ProtocolError("unexpected transport flags or length")
    return seq, fields, payload


class Reader:
    def __init__(self, fd):
        self.fd = fd
        self.pending = b""

    def packet(self, deadline):
        while True:
            if self.pending and self.pending[:2] not in (START, START[:1]):
                raise ProtocolError("unexpected transport start")
            end = self.pending.find(END, 2)
            if end > 2072:
                raise ProtocolError("transport frame exceeds bound")
            if end >= 0:
                wire, self.pending = self.pending[2:end], self.pending[end + 2:]
                body = bytearray()
                index = 0
                while index < len(wire):
                    byte = wire[index]
                    index += 1
                    if byte == 0xB0:
                        if index == len(wire) or wire[index] not in UNESCAPE:
                            raise ProtocolError("invalid transport escape")
                        byte = UNESCAPE[wire[index]]
                        index += 1
                    elif byte in (0x11, 0x13):
                        raise ProtocolError("unescaped transport byte")
                    body.append(byte)
                return decode(body)
            if len(self.pending) > 2072:
                raise ProtocolError("transport frame exceeds bound")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
                raise ProtocolError("reply timeout")
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            if not chunk:
                raise ProtocolError("GNSS stream closed")
            self.pending += chunk


def send(fd, kind, data):
    started = time.monotonic()
    try:
        count = os.write(fd, data)
    except OSError as exc:
        if exc.errno == errno.EAGAIN:
            raise ProtocolError("SSI zero credit before progress") from None
        raise ProtocolError(f"write failed, errno={exc.errno}") from None
    if count != len(data):
        raise ProtocolError(f"short write bytes={count}, aborting exchange")


def split_rpcs(payload):
    rpcs, offset = [], 0
    while offset < len(payload):
        if offset + 2 > len(payload):
            raise ProtocolError("truncated RPC header")
        if payload[offset + 1] & 0x80:
            if offset + 3 > len(payload):
                raise ProtocolError("truncated RPC length")
            length = ((payload[offset + 1] & 0x7F) << 8) | payload[offset + 2]
            body = offset + 3
        else:
            length, body = payload[offset + 1], offset + 2
        if body + length > len(payload):
            raise ProtocolError("unexpected version RPC length")
        rpcs.append((payload[offset], payload[body:body + length]))
        offset = body + length
    return rpcs


def rpc(rpc_id, body):
    if len(body) > 0x7FFF:
        raise ProtocolError("RPC body too long")
    if len(body) > 0x7F:
        return bytes((rpc_id, 0x80 | len(body) >> 8, len(body) & 0xFF)) + body
    return bytes((rpc_id, len(body))) + body


def sync(fd, rx):
    """Autobaud and remote sync; returns (next seq, next reliable id, peer id)."""
    # Stock config specifies 10 ms before autobaud; the post-burst delay is our own.
    time.sleep(0.010)
    send(fd, "autobaud", b"\x80" * 16)
    time.sleep(0.020)
    send(fd, "sync-request", frame(0, 0x300, b"\0\0", b"\0\1"))
    started = time.monotonic()
    _, fields, payload = rx.packet(started + 1)
    if set(fields) - {0x10, 0x20, 0x100, 0x200} or 0x100 not in fields:
        raise ProtocolError("unexpected sync flags")
    if len(payload) != 8 or payload[:2] != b"\1\1":
        raise ProtocolError("unexpected sync response")
    # See lhd 0x43cfc-0x43d4c for the returned sequence seeds.
    return (payload[2] + 1) & 0xFF, (payload[4] + 1) & 0xFF, payload[6]


def transact(fd, rx, state, label, request, want, want_len=None, skip=()):
    """One reliable request; waits for its ACK and the reply RPC `want`.
    Returns (new state, reply body)."""
    seq, tx_id, peer_id = state
    send(fd, label, frame(seq, 2, bytes((tx_id,)), request))
    seq = (seq + 1) & 0xFF
    started = time.monotonic()
    deadline = started + 1
    ack = False
    reply = None
    while not (ack and reply is not None):
        peer_seq, fields, payload = rx.packet(deadline)
        if set(fields) - {1, 2, 4, 0x40}:
            raise ProtocolError(f"unexpected {label} flags or transport NAK")
        if 4 in fields:
            if ack or fields[4] != tx_id:
                raise ProtocolError(f"unexpected {label} ACK sequence")
            ack = True
        if not payload:
            if 4 not in fields or 2 in fields:
                raise ProtocolError(f"unexpected empty {label} frame")
            continue
        rpcs = split_rpcs(payload)
        if set(i for i, _ in rpcs) - {want, *skip}:
            raise ProtocolError(f"unexpected {label} RPC")
        match = [x for i, x in rpcs if i == want and (want_len is None or len(x) == want_len)]
        if not match:
            if 2 in fields:
                raise ProtocolError(f"reliable frame without {label} reply")
            continue  # shortcut: unreliable skip RPCs (0x47, reply to 0x46) are not decoded yet
        if reply is not None:
            raise ProtocolError(f"unexpected {label} RPC")
        if 2 in fields:
            if fields[2] != peer_id:
                raise ProtocolError("unexpected reliable reply sequence")
            send(fd, f"{label.replace('get-', '')}-reply-ack", frame(seq, 5, bytes((peer_seq, peer_id))))
            seq = (seq + 1) & 0xFF
            peer_id = (peer_id + 1) & 0xFF
        reply = match[0]
    return (seq, (tx_id + 1) & 0xFF, peer_id), reply


def version(fd, rx=None):
    rx = rx or Reader(fd)
    state = sync(fd, rx)
    # Cold RequestVersion adds RPC 0x46 with two bytes before empty GetVersion.
    return rx, *transact(fd, rx, state, "get-version", b"\x46\x02\0\x03\0\0", 3, 12, skip={0x47})


# Captured from stock lhd on Luma 2026-12-11 (out/husky-gnss8-20261211/test/gpsd-run1):
# after the last memory write, one unreliable frame: 0x37 call ROM 0x00014f3d,
# two 0x34, six 4-byte register writes, 0x37 call PatchAddress 0x00800141.
# shortcut: valid only for ROM 408635 + this SensorHub_A0 patch; derive per ROM if another ever appears.
POST_DOWNLOAD = bytes.fromhex(
    "37143d4f0100000000000000000000000000000000003402000034020300"
    "050afc00414004000d60bcbc050ae8004140040000010000050aec004140040000000000"
    "050ae80041400400ffffffff050aec0041400400ffffffff050afc004140040000000000"
    "37144101800000000000000000000000000000000000")


ROM_VERSION = bytes.fromhex("a07647053b3c060000000000")


WINDOW = 8


def load(fd, path):
    """Open replacement for stock lhd's download: patch, start, resync."""
    fields, records = parse_patch(path)
    if fields[b"AsicVersion"] != b"0x004776A0" or fields[b"PatchAddress"] != b"0x00800141":
        raise ProtocolError("patch is not the SensorHub_A0 image this sequence was captured with")
    rx, (seq, tx_id, peer_id), reply = version(fd)
    if reply != ROM_VERSION:
        raise ProtocolError("ROM version differs from the captured sequence")
    started = time.monotonic()
    pending = {}
    queue = list(records)
    while queue or pending:
        while queue and len(pending) < WINDOW:
            record = queue.pop(0)
            body = record[:4] + struct.pack("<H", len(record) - 4) + record[4:]
            os_write_frame(fd, frame(seq, 2, bytes((tx_id,)), rpc(5, body)))
            pending[tx_id] = time.monotonic()
            seq, tx_id = (seq + 1) & 0xFF, (tx_id + 1) & 0xFF
        _, fields_, payload = rx.packet(time.monotonic() + 1)
        if 8 in fields_ or payload or 4 not in fields_ or fields_[4] not in pending:
            raise ProtocolError(f"unexpected frame during download fields={sorted(fields_)} len={len(payload)}")
        del pending[fields_[4]]
    os_write_frame(fd, frame(seq, 0, payload=POST_DOWNLOAD))
    time.sleep(0.14)  # stock resyncs 142 ms after the start frame
    rx = Reader(fd)
    state = sync(fd, rx)
    state, reply = transact(fd, rx, state, "ext-version", b"\x3a\x00", 0x3B)
    if b"CSP Hub Lib" not in reply:
        raise ProtocolError("running firmware did not identify itself")
    return rx, state


def os_write_frame(fd, data):
    """Bulk frames: write without per-frame logging."""
    count = os.write(fd, data)
    if count != len(data):
        raise ProtocolError(f"short write bytes={count}, aborting download")


def parse_patch(path):
    """Return (header fields, record bodies) of a validated 0x00010003 patch.
    Every record must be type 0xf1 (address + data), the only type stock sends."""
    with open(path, "rb") as source:
        raw = source.read(1_000_001)
    if len(raw) > 1_000_000:
        raise ProtocolError("patch exceeds file size bound")
    header, marker, body = raw.partition(b"<Blob=")
    expected = (
        b"FormatVersion", b"Crc", b"BlobLength", b"AsicVersion", b"ChangeList",
        b"PatchLevel", b"PostPatchLevel", b"CustomerVersion", b"Name",
        b"Type", b"PatchAddress",
    )
    matches = re.findall(rb"<([A-Za-z]+)=([^<>\r\n]+)>", header)
    if (not marker or tuple(key for key, _ in matches) != expected
            or re.sub(rb"<[A-Za-z]+=[^<>\r\n]+>", b"", header).strip()):
        raise ProtocolError("unexpected patch header")
    fields = dict(matches)
    if fields[b"FormatVersion"] != b"0x00010003" or not body.rstrip().endswith(b">"):
        raise ProtocolError("unsupported patch format")
    try:
        blob = bytes.fromhex(body.rstrip()[:-1].decode("ascii"))
        words = [int(fields[key], 16 if key == b"AsicVersion" else 10) for key in expected[2:7]]
        words += [fields[b"Type"][0], int(fields[b"PatchAddress"], 16)]
        crc_prefix = struct.pack("<7I", *words)
        for key in (b"CustomerVersion", b"Name"):
            if len(fields[key]) > 32:
                raise ValueError
            crc_prefix += fields[key].ljust(32, b"\0")
        declared_crc = int(fields[b"Crc"], 10)
    except (UnicodeError, ValueError, struct.error):
        raise ProtocolError("invalid patch fields") from None
    if len(blob) != words[0] or crc8(blob, crc8(crc_prefix)) != declared_crc:
        raise ProtocolError("patch length or CRC mismatch")
    offset = 0
    records = []
    while offset < len(blob):
        if len(blob) - offset < 3 or blob[offset] != 0xF1:
            raise ProtocolError("invalid patch record header")
        length = int.from_bytes(blob[offset + 1:offset + 3], "little")
        if length < 5:
            raise ProtocolError("invalid patch record length")
        records.append(blob[offset + 3:offset + 3 + length])
        offset += 3 + length
    if offset != len(blob) or not records:
        raise ProtocolError("invalid patch record length")
    return fields, records
