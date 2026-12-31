# SPDX-License-Identifier: Apache-2.0
"""Which panel of a foldable faces the user: the rules, without device access."""
from __future__ import annotations

import struct
from collections.abc import Iterator

INNER, OUTER = "inner", "outer"
PANELS = (INNER, OUTER)

# udev properties the device's rules set on the event devices
HINGE_PROPERTY, PANEL_PROPERTY = "LUMA_FOLD_HINGE", "LUMA_FOLD_PANEL"

# linux/input-event-codes.h
EV_SW, SW_LID = 0x05, 0x00

# linux/input.h: struct input_event on 64-bit (struct timeval, type, code, value)
EVENT = struct.Struct("llHHi")

# asm-generic/ioctl.h: EVIOCGSW(len) = _IOC(_IOC_READ, 'E', 0x1b, len)
_IOC_READ, _IOC_NRSHIFT, _IOC_TYPESHIFT, _IOC_SIZESHIFT, _IOC_DIRSHIFT = 2, 0, 8, 16, 30


def eviocgsw(length: int) -> int:
    """The ioctl request that reads the state of all switches into LENGTH bytes."""
    return ((_IOC_READ << _IOC_DIRSHIFT) | (length << _IOC_SIZESHIFT)
            | (ord("E") << _IOC_TYPESHIFT) | (0x1B << _IOC_NRSHIFT))


def folded_from_switches(state: bytes) -> bool:
    """The hinge state from an EVIOCGSW bitmap: SW_LID set means folded."""
    return bool(state[SW_LID // 8] & (1 << (SW_LID % 8)))


def hinge_events(data: bytes) -> Iterator[bool]:
    """The folded state carried by each SW_LID event in a read of input events."""
    for offset in range(0, len(data) - EVENT.size + 1, EVENT.size):
        _, _, event_type, code, value = EVENT.unpack_from(data, offset)
        if event_type == EV_SW and code == SW_LID:
            yield bool(value)


def facing_panel(folded: bool) -> str:
    """Folded, the outer (cover) panel faces the user; unfolded, the inner one."""
    return OUTER if folded else INNER


def inhibited(panel: str, folded: bool) -> bool:
    """Whether the touchscreen on PANEL is inhibited while the hinge is FOLDED.

    Only the panel facing the user takes touch; the other one faces away
    and would report the hand holding the device.
    """
    if panel not in PANELS:
        raise ValueError(f"unknown panel {panel!r}")
    return panel != facing_panel(folded)
