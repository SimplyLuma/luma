# SPDX-License-Identifier: MPL-2.0
"""Which bridge runs, and how it admits a sender.

A bridged sender can never be verified as one of the person's devices or a
contact (ADR-059 section 6), so outside room mode a bridge admits a session
only through something the person controls: a code shown on this screen, or
the person's own account on the service. Open LAN discovery that admits
anyone without asking is used only in room mode without a room code.
"""

from __future__ import annotations

from dataclasses import dataclass

from .settings import ReceiverSettings

# How each bridge can admit a sender outside open LAN discovery.
#   "code":    a code shown on this screen (AirPlay PIN, YouTube TV code)
#   "account": the person's own account on the service
#   None:      the protocol has no admission step (UPnP)
ADMISSION = {
    "airplay": "code",
    "youtube": "code",
    "spotify": "account",
    "jellyfin": "account",
    "plex": "account",
    "dlna": None,
}


@dataclass(frozen=True)
class Decision:
    run: bool
    reason: str
    # Advertise to everyone on the LAN and admit without asking.
    open_lan: bool = False
    # Code every new sender must enter ("" = none); "random" = per session.
    code: str = ""

    def __str__(self) -> str:
        return self.reason


def decide(bridge: str, s: ReceiverSettings) -> Decision:
    if bridge not in ADMISSION:
        return Decision(False, f"unknown bridge {bridge}")
    if not s.bridge_enabled(bridge):
        return Decision(False, f"{bridge} turned off")
    if s.reach == "nobody":
        return Decision(False, "reach is Nobody")
    admission = ADMISSION[bridge]
    if s.room_mode and not s.room_code:
        return Decision(True, "room mode", open_lan=True)
    if s.room_mode:
        if admission == "code":
            return Decision(True, "room mode with room code", code=s.room_code)
        if admission == "account":
            return Decision(True, "room mode with room code: own account only")
        return Decision(False, "room code set and UPnP cannot ask for it")
    if admission == "code":
        return Decision(True, "code shown on screen", code="random")
    if admission == "account":
        return Decision(True, "own account only")
    return Decision(False, "UPnP cannot ask first: room mode only")
