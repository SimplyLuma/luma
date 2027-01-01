# SPDX-License-Identifier: Apache-2.0
"""One step, once: the choice made before Settings and Quick Options were about the same service.

Until December 2026 Settings › Nearby changed luma-nearbyd, which only beams, and Quick Options changed
luma-nearby-hand, which takes the files. Somebody who chose Nobody in one of them had a device that was open through
the other. At the first start that knows of this, each service gets the stricter of the two, never the looser, and
hand.json says that it was done ("settled").

An older version of this service keeps "settled" in hand.json but writes the file in its own form (State.save), so
after a downgrade, in which the two may part again, the step is taken again.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

REACHES = ("nobody", "my-devices", "contacts", "everyone")  # from strict to loose


def stricter(*reaches: str) -> str:
    return min(reaches, key=REACHES.index)


def beam_settings_path() -> Path:
    """luma-nearbyd's settings.json (its store.rs state_dir)."""
    own = os.environ.get("LUMA_NEARBY_STATE_DIR")
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return (Path(own) if own else Path(state) / "luma-nearbyd") / "settings.json"


def read_beam(path: Path) -> dict | None:
    """What luma-nearbyd was told, or None when it never was: it writes the file only when something is changed.
    ValueError or OSError when there is a file that can't be read."""
    try:
        d = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if not isinstance(d, dict) or d.get("reach") not in REACHES:
        raise ValueError(f"{path}: no reach in it")
    back = d.get("previous_reach")
    return {"reach": d["reach"], "previous": back if back in REACHES else "my-devices",
            "reverts_at": int(d.get("reach_reverts_at") or 0), "ask_first": bool(d.get("ask_first", True)),
            "room_mode": bool(d.get("room_mode", False))}


def lasting(d: dict) -> str:
    """The choice that holds when a ten-minute Everyone is over."""
    return d["previous"] if d["reach"] == "everyone" and d["reverts_at"] else d["reach"]


def everyone_now(d: dict, now: float) -> bool:
    return d["reach"] == "everyone" and (not d["reverts_at"] or now < d["reverts_at"])


def settle(d: dict, beam: dict | None, *, used: bool, again: bool, now: float | None = None) -> None:
    """Changes `d` (hand.json) in place. used: hand.json was there; again: the step was taken before a downgrade.

    d["beam"] is what luma-nearbyd still has to be told, d["tell"] what the person will find changed."""
    now = time.time() if now is None else now
    # Left over from before the downgrade. What it says may have been chosen anew since.
    waiting = d.pop("beam", None)
    d.pop("tell", None)
    before = "everyone" if everyone_now(d, now) else lasting(d)
    before_ask = d["ask_first"] or before == "everyone"
    d["settled"] = {"at": int(now), "files": before if used else "", "beam": beam["reach"] if beam else ""}
    if not beam:
        if waiting and waiting == lasting(d):
            d["beam"] = waiting  # still the choice here, and luma-nearbyd was never told any
        return
    files, screen = lasting(d), lasting(beam)
    goal = stricter(files, screen)
    if d["reverts_at"] and everyone_now(d, now) and everyone_now(beam, now):
        d["previous"] = goal  # both are open to everyone at this moment: that runs out as promised
    else:
        d.update(reach=goal, previous=goal, reverts_at=0)
    d["ask_first"] = bool(d["ask_first"] or beam["ask_first"])
    # Beam follows only a choice somebody made. With no hand.json there was none, and My devices here with Contacts
    # there is how both come from the factory. Room mode is a choice about Beam alone, made on Beam's own page,
    # unless the choice here was already on its way to it.
    factory = files == "my-devices" and screen == "contacts" and not again
    if used and not factory and (not beam["room_mode"] or waiting == goal) and beam["reach"] != goal:
        d["beam"] = goal
    if used:
        seen = {"reach": d["reach"] if d["reach"] != before else "",
                "ask": (d["ask_first"] or d["reach"] == "everyone") != before_ask, "beam": d.get("beam") or ""}
        if any(seen.values()):
            d["tell"] = seen
