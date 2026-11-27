# SPDX-License-Identifier: Apache-2.0
"""Hybrid logical clocks for records that are last-writer-wins (ADR-054 §2.3).

A clock is ``[wall ms, counter, device]``. Each category keeps its own last
tick in the device's local state, so a tick is always ahead of this device's
previous one and of any clock it has seen for the record. Clocks compare as
lists: the wall time, then the counter, then the device id breaks a tie.
"""
from __future__ import annotations

import time


def tick(local, key: str, device: str, seen: list | None = None) -> list:
    last = local.get(key, [0, 0])
    known = [last[:2]] + ([seen[:2]] if seen else [])
    wall = max([int(time.time() * 1000)] + [k[0] for k in known])
    counter = max([k[1] + 1 for k in known if k[0] == wall], default=0)
    local.put(key, [wall, counter])
    return [wall, counter, device]


def valid(clock) -> bool:
    return (isinstance(clock, list) and len(clock) == 3 and isinstance(clock[0], int) and isinstance(clock[1], int)
            and isinstance(clock[2], str))


def newer(a, b) -> bool:
    """a is a later clock than b (b may be None: anything is newer than nothing)."""
    return valid(a) and (not valid(b) or a > b)
