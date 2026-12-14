# SPDX-License-Identifier: Apache-2.0
"""Whether a state that an older version of Luma sent began anew, and how much of what is here it would replace.

A device with this version says itself when an app was emptied and knows when it was installed again (AppData._fresh). An
older one may have installed the app again and sent that as a change, so its states are compared. The same line for all apps."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .apptargets import SQLITE_SUFFIXES

INSTALLED = 315_532_800 * 10 ** 9   # files dated before 1980 came with the app (Flatpak dates its files 1970), nobody made them
LARGE = 1024 * 1024


@dataclass
class Compared:
    much: bool = False      # more than half of what is here goes, or all of it is replaced
    gone: bool = False      # something of it is gone, or only a part or another database of it is left
    empty: bool = False     # it holds nothing of what there was
    anew: bool = False      # it doesn't come from what was there: the app began anew


def made(entry: dict | None) -> bool:
    """A file with contents that were written on a device."""
    return bool(entry) and entry["t"] == "f" and entry["s"] > 0 and entry["mt"] >= INSTALLED     # type: ignore[index]


def sqlite_changes(head: bytes) -> int | None:
    """The change counter in a SQLite file's header. It only grows: a lower one is another database, not an edited one."""
    return int.from_bytes(head[24:28], "big") if head.startswith(b"SQLite format 3\0") and len(head) >= 28 else None


def counts_writes(head: bytes) -> bool:
    """Whether every write to this SQLite file changes its counter: with a log beside it (WAL) that only grows now and then."""
    return head[18:20] == b"\x01\x01"


def same_pages(ours: bytes, theirs: bytes) -> bool:
    """Whether two databases have half of the first one's pages in common, as one and the same has before and after a change."""
    size = int.from_bytes(ours[16:18], "big")
    size = 65536 if size == 1 else max(size, 512)
    pages = range(0, len(ours), size)
    return 2 * sum(ours[at:at + size] == theirs[at:at + size] for at in pages) >= len(pages)


def settings_rows(dumps: dict[str, str]) -> dict[tuple[str, str, str], str]:
    """Every setting the dumps hold: {(path, group, key): value}."""
    out, group = {}, ""
    for path, dump in dumps.items():
        for line in dump.splitlines():
            if line.startswith("["):
                group = line.strip()
            elif "=" in line:
                key, value = line.split("=", 1)
                out[(path, group, key.strip())] = value
    return out


def habit(before: dict[str, dict], now: dict[str, dict]) -> dict:
    """What a change of this app tells about it: whether it leaves any of its files as it was, and which it wrote."""
    old, new = ({rel: entry for rel, entry in rows.items() if made(entry)} for rows in (before, now))
    changed = [rel for rel, entry in new.items() if old.get(rel, {}).get("h") != entry["h"]]
    if not old or not changed and old.keys() <= new.keys():
        return {}
    return {"lasting": any(new.get(rel, {}).get("h") == entry["h"] for rel, entry in old.items()), "changed": changed if len(changed) <= 1000 else []}


def compare(before: dict[str, dict], here: dict[str, dict], there: dict[str, dict], dconf: tuple[dict, dict, dict], *, follows: bool,
            habits: dict, start: Callable[[str, str], bytes]) -> Compared:
    """``before``: the state ``there`` was sent after; ``here``: what it would replace; ``dconf``: their settings, in this
    order; ``follows``: whether it was sent right after ``before``; ``habits``: habit(); ``start(side, path)``: the first
    MiB of a file of "before", "here" or "there", b"" where it can't be read.

    Much: more than half of the files, of their bytes or of the settings goes (a file is gone, or has less than half of its
    size), or every file is replaced.

    Empty: files were synced and it has none; for an app without files, the same of its settings.

    Anew: not one file is as it was, most of the contents are nowhere in it, and it can't come from what was there: a
    database has fewer changes than it had, or as many and was written again all the same, and none has more. Or, right
    after ``before`` (``follows``), a database that doesn't count every write has most pages others; or half of the files are gone by name, of an
    app that leaves some alone when it is used. The files of the last change don't count then, if half are others. What an
    app writes the same at each start is no content that was kept, if a database with other content says that it began anew.
    A database says it alone, whatever other files stayed, if it is another one (fewer changes, most pages others) and
    smaller; as large as it was, it replaces much. An app without files: most settings are gone, and no other is as it was. Any doubt says no: then it is a change."""
    def counts(rel: str) -> bool:           # not a CPU's own binaries, nor logs
        return not (rel.endswith(SQLITE_SUFFIXES) or any(rows.get(rel, {}).get("arch") or rows.get(rel, {}).get("large") for rows in (before, here, there)))
    out, mine = Compared(), {rel: entry for rel, entry in here.items() if made(entry) and counts(rel)}
    gone, replaced, databases, more, other, reset = set(), set(), set(), False, False, False
    for rel, entry in mine.items():
        new, old = there.get(rel), before.get(rel)
        if new and (new.get("h") == entry["h"] or old and new.get("h") == old.get("h")) or new is None and old is None:
            continue                        # the same, or only changed here
        if new is None or new["t"] != "f" or 2 * new["s"] < entry["s"]:
            gone.add(rel)
        if new is None or new["t"] != "f":
            continue
        blocks = {piece[0] for piece in (old or {}).get("p") or []}
        if entry["s"] <= LARGE or not blocks or 2 * len(blocks & {piece[0] for piece in new.get("p") or []}) < len(blocks):
            replaced.add(rel)
        if not old or (ours := start("here" if old.get("h") == entry["h"] else "before", rel)) is None:
            continue
        theirs = start("there", rel)
        after, counted = sqlite_changes(theirs), sqlite_changes(ours)
        if after is None or counted is None:
            continue
        more |= after > counted
        if after <= counted:                # the same number says nothing: its changes may still be in its log
            gone.add(rel)
        written = after == counted and counts_writes(ours) and counts_writes(theirs) and \
            not any((rows.get(f"{rel}-journal") or {}).get("s") for rows in (before, there))        # one cut off in the middle
        if after < counted or written or follows and after == counted and not same_pages(ours, theirs):
            databases.add(rel)
            other = True
            if after < counted and not same_pages(ours, theirs):        # a new one beside files that stayed
                reset, out.much = reset or new["s"] < before[rel]["s"], True

    def most(files: set[str]) -> bool:
        return 2 * len(files) > len(mine) or 2 * sum(mine[rel]["s"] for rel in files) > sum(entry["s"] for entry in mine.values())
    had, own, left = (settings_rows(dumps or {}) for dumps in dconf)
    unset = {key for key in own.keys() & had.keys() if key not in left}
    out.gone = bool(gone or unset)
    out.much = out.much or most(gone) or bool(mine) and gone | replaced == mine.keys() or 2 * len(unset) > len(own)
    out.anew = reset
    held = {rel: entry for rel, entry in before.items() if made(entry) and counts(rel)}
    if held:
        contents = {entry.get("h") for entry in there.values()}
        lasting = habits.get("lasting")
        if lasting is None:                 # no change seen yet: a file that wasn't written on the last day it was used
            dates = [entry["mt"] for entry in held.values()]
            lasting = max(dates) - min(dates) > 86400 * 10 ** 9

        def anew(files: set[str]) -> bool:
            lost = {rel for rel in files if held[rel]["h"] not in contents}
            told = {rel for rel in files if not other or there.get(rel, {}).get("h") != held[rel]["h"]}
            kept = any(there.get(rel, {}).get("h") == held[rel]["h"] and there[rel]["mt"] == held[rel]["mt"] for rel in files)
            return 2 * len(files) >= len(held) and not kept and 2 * len(lost) > len(told) and \
                2 * sum(held[rel]["s"] for rel in lost) > sum(held[rel]["s"] for rel in told) and (
                    bool(databases) and not more
                    or follows and bool(lasting) and 2 * sum(not made(there.get(rel)) for rel in files) >= len(files))
        out.empty = not any(made(entry) and counts(rel) for rel, entry in there.items())
        out.anew = reset or anew(set(held)) or follows and anew(held.keys() - set(habits.get("changed") or ()))
    elif had:
        out.empty = not left and not any(made(entry) for entry in there.values())
        out.anew = reset or 2 * len(had.keys() - left.keys()) > len(had) and not had.items() & left.items()
    return out
