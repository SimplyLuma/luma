# SPDX-License-Identifier: Apache-2.0
"""The shape of appuse.py (when an app was used) until it is merged here: no use is ever seen. Goes away with it."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Use:
    device: str
    at: int | None          # the server's time in ms; None: no time that can be trusted
    sure: bool


def later(a: Use | None, b: Use | None) -> int | None:
    """1 when a is later, -1 when b is, 0 for one device or the same time, None when the order can't be known."""
    if a is None or b is None:
        return None if a is b else (1 if b is None else -1)
    if a.device == b.device or a == b:
        return 0
    if a.at is None or b.at is None or not (a.sure and b.sure):
        return None
    return (a.at > b.at) - (a.at < b.at)
