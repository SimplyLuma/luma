# SPDX-License-Identifier: Apache-2.0
"""Clearing Recently Deleted: pages leave it for good after 30 days, or when the person says so.

The 30 days are counted, never read off the calendar, so a clock that is set wrong cannot clear anything
early. The library keeps the seconds that have passed as far as this computer can prove them:

- since the last look in the same boot, by the boot clock, which also runs in sleep and which setting the
  clock does not move;
- across a restart, by the wall clock when it was set from the network at both ends, and otherwise only
  the time since this boot. Time that cannot be proven is not counted: a page then stays longer.
- After more than a week without a look (the computer was off, or an older copy of the library was put
  back) nothing is cleared for another week.

A page's own count starts at the first look that finds it deleted, and again when its text or its deletion
changed since. So it starts when this device learns of a deletion, however old that is.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import sys
import time

#: Pages leave Recently Deleted for good only while this is on: after 30 days, by Delete Now and by Delete All. Off,
#: nothing of it shows and nothing is counted, so the 30 days begin when it is turned on.
CLEARING = True

KEEP_DAYS = 30
DAY = 86400
#: No look for this long, and nothing is cleared for as long again.
AWAY = 7 * DAY
#: Looks closer together than this, with nothing new among the pages, write nothing.
WRITE_EVERY = 3600
CLOCK_KEY = "deletion-clock"
SINCE_KEY = "deleted-since:"
OFFERED_KEY = "sync-clears"
STANDALONE = "notes-app"


@dataclass(frozen=True)
class Clock:
    """What this computer can say about time now."""
    boot: str            # this boot's id
    running: float       # seconds since it began, sleep included
    wall: float | None   # the date, when it was set from the network; None when nothing vouches for it


def _network_time() -> bool:
    """Whether the kernel's clock is kept by a time service. Setting the clock by hand clears this."""
    try:
        status = ctypes.create_string_buffer(512)       # struct timex with modes=0: only reads
        return 0 <= ctypes.CDLL(None, use_errno=True).adjtimex(status) < 5
    except (AttributeError, OSError):
        return False


def clock_now() -> Clock:
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        running = time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        boot, running = "", 0.0
    return Clock(boot, running, time.time() if _network_time() else None)


def _read(store, key: str) -> dict:
    row = store.connection.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    try:
        value = json.loads(row[0]) if row else {}
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def _counted(known: dict, now: Clock) -> dict:
    """The library's clock moved on to `now`: {elapsed, boot, running, wall, at, hold}; at = elapsed when the wall
    clock was last proven, hold = nothing is cleared before this much has elapsed."""
    before = elapsed = float(known.get("elapsed", 0))
    if now.boot and known.get("boot") == now.boot:
        elapsed += max(0.0, now.running - float(known.get("running", 0)))
    elif known:
        elapsed += max(0.0, now.running)                # this boot began after the last look
        if now.wall is not None and known.get("wall") is not None:
            elapsed = max(elapsed, float(known["at"]) + now.wall - float(known["wall"]))
    found = {"elapsed": elapsed, "boot": now.boot, "running": now.running, "wall": known.get("wall"),
             "at": known.get("at", elapsed), "hold": float(known.get("hold", 0))}
    if now.wall is not None:
        found.update(wall=now.wall, at=elapsed)
    if known and elapsed - before > AWAY:
        found["hold"] = elapsed + AWAY
    return found


def _look(store, now: Clock | None) -> dict:
    return _counted(_read(store, CLOCK_KEY), now or clock_now())


def _stamp(deleted_at: str, modified_at: str) -> str:
    return f"{deleted_at}|{modified_at}"


def _starts(store, elapsed: float) -> dict[str, tuple[str, float]]:
    """{page: (its stamp, the count it started at)} of every deleted page; one not seen yet starts now."""
    known = {key.removeprefix(SINCE_KEY): value for key, value in store.connection.execute(
        "SELECT key,value FROM metadata WHERE key LIKE ?", (SINCE_KEY + "%",))}
    found = {}
    for note_id, deleted_at, modified_at in store.connection.execute(
            "SELECT id,deleted_at,modified_at FROM notes WHERE deleted_at IS NOT NULL"):
        stamp, start = _stamp(deleted_at, modified_at), elapsed
        try:
            seen = json.loads(known.get(note_id, "{}"))
            if seen.get("stamp") == stamp:
                start = min(elapsed, float(seen["elapsed"]))
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        found[note_id] = stamp, start
    return found


def offered(store, by: str | None) -> None:
    """Sync says after each pass whether the account passes Delete Now on: the sign-in it went by, or None."""
    known = store.connection.execute("SELECT value FROM metadata WHERE key=?", (OFFERED_KEY,)).fetchone()
    if by != (known and known[0]):
        with store.connection:
            store.connection.execute("DELETE FROM metadata WHERE key=?", (OFFERED_KEY,))
            if by:
                store.connection.execute("INSERT INTO metadata(key,value) VALUES(?,?)", (OFFERED_KEY, by))


def not_offered(path: Path) -> None:
    """This library does not sync now (Notes is off, or it is another account's). A Notes window in a sandbox sees
    neither, only what the library says."""
    try:
        library = sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=rw", uri=True)
        try:
            with library:
                library.execute("DELETE FROM metadata WHERE key=?", (OFFERED_KEY,))
        finally:
            library.close()
    except sqlite3.Error:
        pass        # no library yet, or one from before it kept this


def reaches_every_device(store) -> bool:
    """Whether Delete Now here deletes the page from the account and the other devices too: signed in, sync on, and
    the account takes it (``offered``). The question says so only then, and only then is it passed on."""
    known = store.connection.execute("SELECT value FROM metadata WHERE key=?", (OFFERED_KEY,)).fetchone()
    if known is None:
        return False
    if known[0] == STANDALONE:
        return True     # its library of the account is open only while signed in
    from .connect_library import held_row
    from .connect_services import enabled_services
    from .connect_sync import ConnectError, connect_data_directory, hub_url, load_identity
    try:
        identity = load_identity()
        return (identity is not None and known[0] == f"{hub_url(identity.hub)}|{identity.device_id}"
                and bool(enabled_services(connect_data_directory()).get("notes")) and not held_row("notes").get("held"))
    except (ConnectError, OSError, ValueError):
        return False


def days_left(store, now: Clock | None = None) -> dict[str, int]:
    """{page: full days it still has}, at least 1 while it is there; nothing while no page is cleared. Reads only."""
    if not CLEARING:
        return {}
    clock = _look(store, now)
    least = max(0.0, clock["hold"] - clock["elapsed"])
    return {note_id: max(1, round(max(least, KEEP_DAYS * DAY - (clock["elapsed"] - start)) / DAY))
            for note_id, (_stamp_, start) in _starts(store, clock["elapsed"]).items()}


def days_left_line(days: int) -> str:
    return "1 day left" if days == 1 else f"{days} days left"


def clear_due(store, now: Clock | None = None) -> list[str]:
    """Count the time that passed and clear the pages whose 30 days are over. Pages with a notice the person
    has not answered stay."""
    if not CLEARING:
        return []
    with store.connection:
        store.connection.execute("BEGIN IMMEDIATE")
        known = _read(store, CLOCK_KEY)
        clock = _counted(known, now or clock_now())
        starts = _starts(store, clock["elapsed"])
        kept = {key.removeprefix(SINCE_KEY) for (key,) in store.connection.execute(
            "SELECT key FROM metadata WHERE key LIKE ?", (SINCE_KEY + "%",))}
        fresh = {i: start for i, start in starts.items() if start[1] == clock["elapsed"]}       # just begun
        new = fresh or kept != starts.keys()
        if known.get("boot") == clock["boot"] and not new and clock["elapsed"] - float(known["elapsed"]) < WRITE_EVERY:
            return []
        put = [(CLOCK_KEY, json.dumps(clock, sort_keys=True))]
        put += [(SINCE_KEY + i, json.dumps({"stamp": s, "elapsed": e}, sort_keys=True)) for i, (s, e) in fresh.items()]
        store.connection.executemany("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)", put)
        store.connection.executemany("DELETE FROM metadata WHERE key=?", [(SINCE_KEY + i,) for i in kept - starts.keys()])
    if clock["elapsed"] < clock["hold"]:
        due = {}
    else:
        waiting = store.deletion_notices()
        due = {i: s for i, (s, start) in starts.items()
               if clock["elapsed"] - start >= KEEP_DAYS * DAY and i not in waiting}
    cleared = store.clear_deleted(due) if due else []
    store.remove_cleared_files()
    if cleared:
        print(f"luma-notes: {len(cleared)} page(s) left Recently Deleted after {KEEP_DAYS} days", file=sys.stderr)
    return cleared
