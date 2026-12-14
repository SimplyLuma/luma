# SPDX-License-Identifier: Apache-2.0
"""When an app was last used here, in the server's time.

Two devices' clocks can't be compared: one has no clock battery, one shares its PC with another system, one is years
off. So a use is never recorded with the wall clock. It is recorded with the boot it happened in and the running time
since that boot (CLOCK_BOOTTIME, which counts sleep), and turned into the server's time with the difference measured
from the Hub's answers (``UseLog.server_time``, called by hub.py).

Everything here is a pair of bounds that hold, never an estimate alone. The Hub's answers carry whole seconds and take
a round trip, a device's oscillator drifts, and a use in a boot that never reached the Hub is only known to lie between
the contact before and the contact after. ``Use.at`` is the middle of the bounds and ``Use.near`` how far the truth can
be from it. ``later`` says which of two uses came last only when their bounds don't touch; otherwise it says None.

Used means: a window of the app was in front and there was input. An app left open isn't used. A shell that can't tell
makes a possible use (``sure`` False): it can lose against another device's use, never win.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
SECOND = 1000
#: The fastest the kernel lets a clock run off (NTP's limit, 500 ppm), so also the most a measured difference drifts.
DRIFT = 500e-6
#: Sleep is added to the running time from the real-time clock, which is read in whole seconds at both ends.
SLEEP_ERROR = 2 * SECOND
#: A measured difference is written down again after this much running time (or at once when a use waits for it).
ANCHOR_EVERY = 600 * SECOND
#: An exchange that took longer measures nothing (a long-poll, a connection that hung).
MAX_TRIP = 10 * SECOND
#: A sleep at least this long, measured from both sides, shows whether this device's running time counts sleep.
SLEEP_SHOWN = 60 * SECOND
#: A time in another device's state may be this far ahead of the server's time here; more is no time at all.
AHEAD = 60 * SECOND
MAX_TIME = 1 << 47                          # ms; the year 6429
#: A web server may write a Date it made up to this long ago.
DATE_AGE = 250
CLOCK = "use-clock"
USES = "app-uses"


# ---------------------------------------------------------------- this device's clocks

def boot_id() -> str:
    """This boot's id. Where the kernel has none, one for this process: its uses are then ordered like a boot's."""
    global _BOOT
    if _BOOT is None:
        try:
            _BOOT = BOOT_ID.read_text(encoding="ascii").strip()
        except (OSError, ValueError):
            _BOOT = ""
        _BOOT = _BOOT or f"process-{uuid.uuid4()}"
    return _BOOT


_BOOT: str | None = None


def boottime() -> int:
    """Milliseconds since this boot, sleep included."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1_000_000
    return time.monotonic_ns() // 1_000_000


def awake() -> int:
    """Milliseconds since this boot without sleep. Nothing ever makes it jump, so it bounds what BOOTTIME says."""
    return time.monotonic_ns() // 1_000_000


# ---------------------------------------------------------------- a use

@dataclass(frozen=True)
class Use:
    device: str
    at: int | None                          # the server's time in ms; None: no usable time
    sure: bool                              # False: the shell couldn't tell whether the app was used or only open
    near: int = 0                           # ms ``at`` can be off, either way

    def record(self) -> dict:
        """For a state in the account; ``parse`` reads it back."""
        return {"device": self.device, "at": self.at, "sure": self.sure, "near": self.near}


def parse(value, now: int | None = None) -> Use | None:
    """The use another device wrote, or None when it isn't one. A time that can't be (damaged, or ahead of ``now``, the
    server's time here) is no usable time: the use stays, its order is unknown."""
    if not isinstance(value, dict) or not isinstance(value.get("device"), str) or not value["device"]:
        return None
    at, near = value.get("at"), value.get("near", SECOND)
    if type(at) is not int or type(near) is not int or not 0 < at < MAX_TIME or not 0 <= near < MAX_TIME \
            or (now is not None and at - near > now + AHEAD):
        at, near = None, 0
    return Use(value["device"], at, value.get("sure") is True, near)


def later(a: Use | None, b: Use | None) -> int | None:
    """1: ``a`` was the later use, -1: ``b`` was, 0: the same device or the same moment, None: it can't be known.

    None for a state nobody used: any sure use is later than it, and two of them have no order. A possible use
    (``sure`` False) lies no later than its time, so it can be the earlier one for certain, never the later one."""
    if a is None and b is None:
        return None
    if a is None or b is None:
        return (1 if a.sure else None) if b is None else (-1 if b.sure else None)
    if a.device == b.device:
        return 0                            # one device's states follow from each other: their parents say which
    if a.at is None or b.at is None:
        return None
    if a.at - a.near > b.at + b.near:
        return 1 if a.sure else None
    if b.at - b.near > a.at + a.near:
        return -1 if b.sure else None
    return 0 if a.at == b.at and not a.near and not b.near and a.sure and b.sure else None


# ---------------------------------------------------------------- what this device remembers

@dataclass(frozen=True)
class Moment:
    boot: str
    bt: int                                 # boottime()
    up: int                                 # awake()


class UseLog:
    """The last use of each app on this device. ``local`` keeps small values (engine.LocalState: get, put).

    The difference to the server's time is kept as an anchor: at this moment of this boot the server's time was between
    ``lo`` and ``hi``. A use waits for the next contact and is then closed from both sides: what the contact before it
    and the one after it say. Until then its time isn't usable, because a sleep the running time missed shows only at a
    contact. So read ``last`` after an answer of the Hub (``waiting`` says whether one is missing).
    """

    def __init__(self, local, device: str, now=None) -> None:
        self.local, self.device = local, device
        self._now = now or (lambda: Moment(boot_id(), boottime(), awake()))
        self._lock = threading.RLock()
        anchor, uses = local.get(CLOCK), local.get(USES)
        self._anchor: dict | None = anchor if _is_anchor(anchor) else None
        self._written = self._anchor
        self._uses: dict[str, dict] = {app: entry for app, entry in uses.items() if _is_entry(entry)} if isinstance(uses, dict) else {}
        self._open = {app for app, entry in self._uses.items() if _open(entry)}

    # -- the server's time
    def server_time(self, ms: int, rtt_ms: int) -> None:
        """An answer of the Hub arrived now: its Date (``ms``, whole seconds) and how long the exchange took. The Date
        was made somewhere in that time, so the server's time now is at least it and at most a second and the round
        trip more."""
        if type(ms) is not int or not 0 < ms < MAX_TIME or not 0 <= rtt_ms <= MAX_TRIP:
            return
        with self._lock:
            now, was = self._now(), self._anchor
            anchor = {"boot": now.boot, "bt": now.bt, "up": now.up, "lo": ms, "hi": ms + SECOND + DATE_AGE + int(rtt_ms),
                      "sleep": bool(was and was.get("sleep"))}
            if was is not None and was["boot"] == now.boot:
                lo, hi = _project(was, now)
                if lo > anchor["hi"] or hi < anchor["lo"]:
                    anchor["sleep"] = False     # no real-time clock, or another system on this PC set it meanwhile
                elif (now.bt - was["bt"]) - (now.up - was["up"]) >= SLEEP_SHOWN:
                    anchor["sleep"] = True
            self._anchor, written = anchor, self._written
            if self._open:
                for app in self._open:
                    entry = self._uses[app]
                    self._uses[app] = {key: self._closed(value) if key != "count" and "boot" in value else value
                                       for key, value in entry.items()}
                self._open = set()
                self.local.put(USES, self._uses)
            if written is None or written["boot"] != now.boot or written.get("sleep") != anchor["sleep"] or \
                    not 0 <= now.bt - written["bt"] < ANCHOR_EVERY:
                self.local.put(CLOCK, anchor)
                self._written = anchor

    def now(self) -> int | None:
        """The server's time now in ms; None while this boot hasn't reached the Hub."""
        with self._lock:
            moment, anchor = self._now(), self._anchor
        return None if anchor is None or anchor["boot"] != moment.boot else sum(_project(anchor, moment)) // 2

    # -- uses
    def seen(self, app: str, *, front: bool | None, input: bool | None, at: Moment | None = None) -> bool:
        """The person is at ``app`` now (or was at ``at``, a moment of this boot). Counts only with its window in front
        and input. None for either: this shell can't tell, so it was possibly used. Whether it counted."""
        if not app or front is False or input is False:
            return False
        sure = bool(front and input)
        with self._lock:
            entry = dict(self._uses.get(app) or {})
            entry["sure" if sure else "maybe"] = self._use(at or self._now())
            if sure:
                entry.pop("maybe", None)        # what was only possible before doesn't matter any more
            entry["count"] = entry.get("count", 0) + 1
            self._uses[app] = entry
            self._open.add(app)
            self.local.put(USES, self._uses)
        return True

    def last(self, app: str) -> Use | None:
        """The last use of the app here; None when nobody used it. A possible use after a sure one widens the bounds:
        the last use lies between the two."""
        with self._lock:
            entry = self._uses.get(app)
        if entry is None:
            return None
        first, final = entry.get("sure") or entry.get("maybe"), entry.get("maybe") or entry.get("sure")
        sure = "sure" in entry
        if "boot" in first or "boot" in final or first["lo"] is None or final["hi"] is None or first["lo"] > final["hi"]:
            return Use(self.device, None, sure)
        return Use(self.device, (first["lo"] + final["hi"]) // 2, sure, (final["hi"] - first["lo"] + 1) // 2)

    def waiting(self, app: str) -> bool:
        """The last use has no time yet: the next answer of the Hub gives it one."""
        with self._lock:
            return app in self._open

    def count(self, app: str) -> int:
        """A number that grows with every use recorded here, possible ones included: kept with a state, it says without
        any clock whether the app was used since."""
        with self._lock:
            return (self._uses.get(app) or {}).get("count", 0)

    def forget(self, app: str) -> None:
        with self._lock:
            self._open.discard(app)
            if self._uses.pop(app, None) is not None:
                self.local.put(USES, self._uses)

    def _use(self, moment: Moment) -> dict:
        """A use at ``moment``: what the last contact says of its time (``lo``, ``hi``), and what holds even if a sleep
        since was counted wrong (``floor``)."""
        use = {"boot": moment.boot, "bt": moment.bt, "up": moment.up, "lo": None, "hi": None, "floor": None}
        anchor = self._anchor
        if anchor is None:
            return use
        if anchor["boot"] != moment.boot:
            use["floor"] = anchor["lo"] + _least(moment.up)     # after that contact, and this boot ran this long
        else:
            use["lo"], use["hi"] = _project(anchor, moment)
            if moment.up >= anchor["up"]:
                use["floor"] = anchor["lo"] + _least(moment.up - anchor["up"])
        return use

    def _closed(self, use: dict) -> dict:
        """The bounds of a use the contact just made gives it."""
        anchor, floor = self._anchor, use["floor"]
        moment = Moment(use["boot"], use["bt"], use["up"])
        before, after = None if use["lo"] is None else (use["lo"], use["hi"]), None
        if moment.boot == anchor["boot"] and moment.up <= anchor["up"]:
            ceiling, after = anchor["hi"] - _least(anchor["up"] - moment.up), _project(anchor, moment)
        else:                                   # an earlier boot: before this one began
            ceiling = anchor["hi"] - _least(anchor["up"])
        if before and after:                    # a sleep between the two contacts counted wrong leaves one of them right
            lo, hi = min(before[0], after[0]), max(before[1], after[1])
        elif (before or after) and anchor["sleep"]:
            lo, hi = before or after
        else:                                   # not known whether sleep is counted here: between the contacts
            lo, hi = floor, ceiling
        if lo is None:
            return {"lo": None, "hi": None}
        lo, hi = lo if floor is None else max(lo, floor), min(hi, ceiling)
        return {"lo": lo, "hi": hi} if lo <= hi else {"lo": None, "hi": None}


def _least(up: int) -> int:
    """The least real time that passed while the clock without sleep counted ``up``."""
    return up - int(up * DRIFT) - 1


def _project(anchor: dict, at: Moment) -> tuple[int, int]:
    """The server's time at another moment of the anchor's boot, if its running time counted every sleep."""
    passed = at.bt - anchor["bt"]
    error = int(abs(passed) * DRIFT) + 1
    if abs(passed - (at.up - anchor["up"])) > SECOND:
        error += SLEEP_ERROR
    return anchor["lo"] + passed - error, anchor["hi"] + passed + error


def _ints(value: dict, *keys: str) -> bool:
    return all(type(value.get(key)) is int for key in keys)


def _is_anchor(value) -> bool:
    return isinstance(value, dict) and isinstance(value.get("boot"), str) and _ints(value, "bt", "up", "lo", "hi")


def _is_entry(value) -> bool:
    """A damaged entry is no use: it isn't believed in parts."""
    if not isinstance(value, dict) or not _ints(value, "count") or not ("sure" in value or "maybe" in value):
        return False
    for use in (value[key] for key in ("sure", "maybe") if key in value):
        if not isinstance(use, dict) or not all(type(use.get(key)) is int or use.get(key) is None for key in ("lo", "hi", "floor")) \
                or (use.get("lo") is None) != (use.get("hi") is None) or "lo" not in use \
                or ("boot" in use and not (isinstance(use["boot"], str) and _ints(use, "bt", "up") and "floor" in use)):
            return False
    return True


def _open(entry: dict) -> bool:
    return any("boot" in entry.get(key, ()) for key in ("sure", "maybe"))
