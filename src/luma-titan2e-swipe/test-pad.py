# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Packet replay and validation, with no real hardware or input side effects."""

import runpy
import struct

r = runpy.run_path("titan-pad-reader")


def contact(idx, x, y, active=True):
    return bytes(
        [
            x & 255,
            y & 255,
            72,
            (x >> 8) | ((y >> 8) << 4),
            idx | (0x10 if active else 0),
        ]
    )


def frame(*pts, button=False, report=255):
    pay = (bytes(5) if button else b"") + b"".join(pts)
    return (
        struct.pack("<HBB", 0x55 + sum(pay), report, len(pts) + 16 * button) + pay
    ).ljust(9, b"\0")


one = contact(1, 1080, 600)
two = contact(2, 0, 35)
parse = r["parse"]
assert parse(frame(one)) == [[1, 1080, 600, 72]]
assert parse(frame(one, two, button=True)) == [[1, 1080, 600, 72], [2, 0, 35, 72]]
assert parse(frame(one, report=254)) is None
assert parse(frame()) == [] and parse(frame(contact(1, 200, 333, False))) == []
corrupt = bytes(2) + frame(one)[2:]
for bad in [
    b"",
    frame(one)[:-1],
    corrupt,
    frame(one, one),
    frame(one, two, two),
    frame(contact(1, 1081, 33)),
    frame(contact(1, 0, 601)),
]:
    try:
        parse(bad)
    except ValueError:
        continue
    raise AssertionError("Bad packet accepted")


class Bus:
    def __init__(self, *items):
        self.log = []
        self.items = list(items)

    def write(self, b):
        self.log.append(b)
        return len(b)

    def read(self, n):
        self.log.append(n)
        return self.items.pop(0)


b = Bus(frame(one, two)[:9], frame(one, two)[9:])
assert r["read_report"](b) == parse(frame(one, two))
assert b.log == [r["REPORT"], 9, 5, r["DONE"]]
b = Bus(corrupt, frame(one))
assert r["read_report"](b) == [[1, 1080, 600, 72]]
assert b.log == [r["REPORT"], 9, r["REPORT"], 9, r["DONE"]]
b = Bus(corrupt, corrupt)
try:
    r["read_report"](b)
except ValueError:
    assert b.log[-1] == r["DONE"]
else:
    raise AssertionError("Missing failure")
assert r["read_report"](Bus(bytes(9))) is None


def events(*items):
    return b"".join(struct.pack("llHHi", 0, 0, *i) for i in items)


class Keys:
    def __init__(self, *items):
        self.items = list(items)

    def read(self, n):
        return self.items.pop(0) if self.items else None


assert r["pressed"](Keys(events((4, 4, 30), (1, 30, 1), (0, 0, 0))))
assert r["pressed"](Keys(events((1, 30, 0)), events((1, 31, 1), (0, 0, 0))))
assert not r["pressed"](Keys(events((1, 30, 0), (1, 31, 2), (0, 0, 0))))
assert not r["pressed"](Keys())
print("key presses: down only, not release or repeat OK")
print(
    "reports: boundaries, two contacts, release, button, checksum, duplicate, ACK and retry OK"
)
