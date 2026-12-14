# SPDX-License-Identifier: Apache-2.0
"""Clearing Recently Deleted: pages leave it for good after 30 days, or when the person says so.

The 30 days are counted, never read off the calendar, so a clock that is set wrong cannot clear anything
early. The library keeps the seconds that have passed as far as this computer can prove them:

- since the last look in the same boot, by the boot clock, which also runs in sleep and which setting the
  clock does not move;
- across a restart, by the wall clock when it was set from the network at both ends, and otherwise only
  the time since this boot. Time that cannot be proven is not counted: a page then stays longer.

A page's own count starts at the first look that finds it deleted, and again when its text or its deletion
changed since. So it starts when this device learns of a deletion, however old that is.

A page the person may not have had the chance to look at is held for a week more:

- one that is due within a week after no look for more than a week (the computer was off, the clock jumped, an older
  copy of the library was put back): from that look on;
- one with a notice, as it has words the account never got: after its 30 days, but not before a Notes window showed
  the notice. Shown late or never, it goes 90 days after this device learned of the deletion.

That hold is written down with the page and given once, so no look ever renews it. Only when it ran out with nobody
looking (a library put back from then), the page gets the time it had left, at least a day; that once, too.

The safety copies beside the library (``notes.sqlite3.before-*``) are removed after 30 counted days as well.

Any write in the library starts a sync. So with nothing in Recently Deleted no look writes anything.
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
#: A page whose notice was never shown goes after this many.
LATEST_DAYS = 90
DAY = 86400
#: No look for this long, and what would go soon is held for as long, once.
AWAY = 7 * DAY
#: The clock is written this often while there are deleted pages. The copies do without: their time is as provable later.
WRITE_EVERY = 3600
CLOCK_KEY = "deletion-clock"
SINCE_KEY = "deleted-since:"
COPY = "copy"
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
    """The library's clock moved on to `now`: {elapsed, boot, running, wall, at}; at = elapsed when the wall clock was
    last proven."""
    before = elapsed = float(known.get("elapsed", 0))
    if now.boot and known.get("boot") == now.boot:
        elapsed += max(0.0, now.running - float(known.get("running", 0)))
    elif known:
        elapsed += max(0.0, now.running)                # this boot began after the last look
        if now.wall is not None and known.get("wall") is not None:
            elapsed = max(elapsed, float(known["at"]) + now.wall - float(known["wall"]))
    found = {"elapsed": elapsed, "boot": now.boot, "running": now.running, "wall": known.get("wall"),
             "at": known.get("at", elapsed)}
    if now.wall is not None:
        found.update(wall=now.wall, at=elapsed)
    return found


def _seen(store) -> dict[str, str]:
    return {key.removeprefix(SINCE_KEY): value for key, value in store.connection.execute(
        "SELECT key,value FROM metadata WHERE key LIKE ?", (SINCE_KEY + "%",))}


def _counts(store, stamps: dict[str, str], known: dict, clock: dict, shown=()) -> tuple[dict[str, dict], dict[str, float]]:
    """{page or copy: what is written down for it} for each of ``stamps``, and {page or copy: the seconds it has left}.
    Written down: its stamp, the count it started at (``elapsed``), the one its notice was ``shown`` at (now, for those in
    ``shown``), the one its ``hold`` ends at, and the one that hold was ``moved`` at."""
    elapsed, seen, unanswered = clock["elapsed"], _seen(store), store.deletion_notices()
    looked = float(known.get("elapsed", elapsed))
    rows, left = {}, {}
    for name, stamp in stamps.items():
        row = {"stamp": stamp, "elapsed": elapsed}
        try:
            before = json.loads(seen.get(name, "{}"))
            if before.get("stamp") == stamp:
                row["elapsed"] = min(elapsed, float(before["elapsed"]))
                row.update({key: float(before[key]) for key in ("shown", "hold", "moved") if key in before})
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        if name in shown:
            row.setdefault("shown", elapsed)
        noticed = name in unanswered or "shown" in row
        has = _ends(row, noticed) - elapsed
        if stamp == COPY:
            pass
        elif "hold" not in row:
            if elapsed - looked > AWAY > has:
                row["hold"] = elapsed + AWAY
            elif noticed and has <= AWAY:
                row["hold"] = elapsed + has
        elif elapsed - looked > DAY > has and "moved" not in row:
            row.update(hold=elapsed + max(DAY, row["hold"] - looked), moved=elapsed)
        rows[name], left[name] = row, _ends(row, noticed) - elapsed
    return rows, left


def _ends(row: dict, noticed: bool) -> float:
    ends = row["elapsed"] + KEEP_DAYS * DAY
    if "hold" in row:
        return max(ends, row["hold"])
    if noticed:
        return min(max(ends, row.get("shown", float("inf"))) + AWAY, row["elapsed"] + LATEST_DAYS * DAY)
    return ends


def _new_rows(store, rows: dict[str, dict]) -> list[tuple[str, str]]:
    seen = _seen(store)
    return [(SINCE_KEY + name, text) for name, row in rows.items()
            if (text := json.dumps(row, sort_keys=True)) != seen.get(name)]


def notice_shown(store, note_ids, now: Clock | None = None) -> None:
    """A Notes window shows the notice about these pages. The clock stays as the last look left it: the next one has to
    see how long ago that was."""
    if not CLEARING:
        return
    with store.connection:
        store.connection.execute("BEGIN IMMEDIATE")
        known, pages = _read(store, CLOCK_KEY), store.deleted_stamps()
        rows, _left = _counts(store, {i: pages[i] for i in note_ids if i in pages}, known,
                              _counted(known, now or clock_now()), shown=note_ids)
        store.connection.executemany("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)", _new_rows(store, rows))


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


def _known_whole(store, note_id: str, deleted_at: str) -> bool:
    """Whether Delete Now can name the version of this page the account has, text and details: it refuses the page
    otherwise. Not so for one deleted before this was kept, or whose details never all came here."""
    memory = store.account_deletion(note_id)
    if memory and memory.get("at") == deleted_at:
        return bool(memory.get("synced") and memory.get("synced_meta"))
    synced = store.last_synced(note_id)
    return bool(synced.get("etag") and synced.get("meta") and not synced.get("lossy"))


def reaches_every_device(store, stamps: dict[str, str]) -> bool:
    """Whether Delete Now here deletes these pages ({id: stamp}) from the account and the other devices too: signed in,
    sync on, and the account takes every one of them. The question says so only then, and only then is it passed on."""
    return _offered_now(store) and all(_known_whole(store, i, stamp.partition("|")[0]) for i, stamp in stamps.items())


def _offered_now(store) -> bool:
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
    known = _read(store, CLOCK_KEY)
    _rows, left = _counts(store, store.deleted_stamps(), known, _counted(known, now or clock_now()))
    return {note_id: max(1, round(seconds / DAY)) for note_id, seconds in left.items()}


def days_left_line(days: int) -> str:
    return "1 day left" if days == 1 else f"{days} days left"


def clear_due(store, now: Clock | None = None) -> list[str]:
    """Count the time that passed and clear the pages whose 30 days, and hold if they have one, are over."""
    if not CLEARING:
        return []
    with store.connection:
        store.connection.execute("BEGIN IMMEDIATE")
        known = _read(store, CLOCK_KEY)
        clock = _counted(known, now or clock_now())
        pages = store.deleted_stamps()
        rows, left = _counts(store, {**pages, **dict.fromkeys(store.copies(), COPY)}, known, clock)
        due = {name for name, seconds in left.items() if seconds <= 0}
        new, gone = _new_rows(store, rows), _seen(store).keys() - rows.keys()
        late = bool(pages) and (known.get("boot") != clock["boot"]
                                or clock["elapsed"] - float(known["elapsed"]) >= WRITE_EVERY)
        if new or late:
            new.append((CLOCK_KEY, json.dumps(clock, sort_keys=True)))
        store.connection.executemany("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)", new)
        store.connection.executemany("DELETE FROM metadata WHERE key=?", [(SINCE_KEY + name,) for name in gone])
    cleared = store.clear_deleted({name: pages[name] for name in due & pages.keys()})
    store.remove_copies(due - pages.keys())
    if not cleared and store.untidy():
        store.tidy()
    if cleared:
        print(f"luma-notes: {len(cleared)} page(s) left Recently Deleted after {KEEP_DAYS} days", file=sys.stderr)
    return cleared
