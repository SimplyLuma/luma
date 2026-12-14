# SPDX-License-Identifier: Apache-2.0
"""What happens when an app's state changed on one device or on two: the rule alone.

An app's folder is one state. It is taken whole or not at all; only separate files without a database are combined.
No I/O, no clock and no randomness here: the same three states always give the same answer, on every device.

How the states are built (appdata.py):

* ``files`` holds files and links as *this* CPU sees them, no folders. A database is one entry of kind "db" whose digest
  is its content; its -wal, -shm and -journal have no entry. An app's dconf path is one entry of kind "settings", named
  "dconf:/org/example/App/" (a file's path never ends in "/").
* ``left_out`` names what the state doesn't carry. For "large" the file's entry stays in ``files`` (name, size, digest).
  A path may be a folder: then it stands for everything in it.
* ``used`` is the latest use that is *in* the state: the device's own use since the state it came from, else what that
  state said. So a state that is only written by the app in the background hands on the use before it, and a use that
  was already in the common state never counts again.
* ``emptied``: the person deleted its last files inside the app (AppData._emptied). Only then is a state without files one.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum

from .appuse import Use, later

LARGE, EXCLUDED, DEVICE, UNREADABLE = "large", "excluded", "device", "unreadable"


@dataclass(frozen=True)
class Entry:
    digest: str                         # SHA-256 of the bytes; a database's of its content; a link's target
    size: int = 0
    mode: int = 0o600
    kind: str = "file"                  # file | link | db | settings | "": from before version 3, which had no name for a database


@dataclass(frozen=True)
class State:
    id: str                             # content_id(); "": nothing there
    parent: str = ""                    # the state this one was made from; "": the first
    device: str = ""
    used: Use | None = None
    files: Mapping[str, Entry] = field(default_factory=dict)
    left_out: Mapping[str, str] = field(default_factory=dict)      # path -> large | excluded | device | unreadable
    emptied: bool = False
    tied: frozenset[str] = frozenset()      # folders with a lock or journal in them: their files may be one database


class Act(Enum):
    NOTHING = "nothing"
    SEND = "send"                       # this device's state, whole, is the common one now
    TAKE = "take"                       # the account's state, whole
    COMBINE = "combine"                 # both sides' files, per ``combined``
    HOLD = "hold"                       # both stay as they are; ``reason`` says why


@dataclass(frozen=True)
class Decision:
    """``combined``: every path of the combined state and the side it comes from; a path that isn't in it was deleted.

    ``reason``: unchanged | same-result | one-side | first-sync | used-here | used-there | used-last | unknown-order |
    nobody-used | separate-files, and where nothing may happen now: missing-folder | app-open | large-database |
    unreadable."""
    act: Act
    keep: str = ""                      # "" | local | remote: the side kept whole as another version
    combined: Mapping[str, str] = field(default_factory=dict)
    reason: str = ""


def content_id(files: Mapping[str, Entry], left_out: Mapping[str, str] | None = None, emptied: bool = False) -> str:
    """The name of a state: what is in it, not when or where it was made. "" for nothing."""
    if not files and not emptied:
        return ""
    body = [sorted((rel, e.digest, e.size if e.kind != "db" else 0, e.mode, e.kind or "file") for rel, e in files.items()),
            sorted(rel for rel, why in (left_out or {}).items() if why == LARGE)]
    if files and emptied:               # settings beside a folder the person emptied: not the settings alone
        body.append("emptied")          # type: ignore[arg-type]
    return hashlib.sha256(json.dumps(body, separators=(",", ":")).encode("utf-8", "surrogatepass")).hexdigest()[:32]


def in_folder(files: Iterable[str]) -> bool:
    """Whether any of these is in the app's folder: settings kept elsewhere are "dconf:/path/"."""
    return any(not rel.startswith("dconf:") for rel in files)


def covered(rel: str, paths: Iterable[str]) -> bool:
    """Whether the path, or a folder it is in, is one of these."""
    found = paths if isinstance(paths, (Mapping, set, frozenset)) else set(paths)
    if rel in found:
        return True
    at = rel.rfind("/", 0, len(rel) - 1)
    while at > 0:
        if rel[:at] in found:
            return True
        at = rel.rfind("/", 0, at)
    return False


def _same(a: Entry | None, b: Entry | None) -> bool:
    if a is None or b is None:
        return a is b
    # A database's size is its file's, not its content's: the same rows can take more or less room.
    # A state from before version 3 doesn't know what is a database (""): the other side does.
    return (a.digest, a.mode) == (b.digest, b.mode) and (a.kind == b.kind or not a.kind or not b.kind)


def changes(base: State | None, side: State) -> dict[str, Entry | None]:
    """What the side changed since the common state: path -> its entry there, None where it was deleted. What the side
    leaves out was never deleted there; what it knew but never had is in its files, as the account has it (AppData.look)."""
    before: Mapping[str, Entry] = base.files if base else {}
    out: dict[str, Entry | None] = {rel: entry for rel, entry in side.files.items() if not _same(before.get(rel), entry)}
    for rel in before:
        if rel not in side.files and not covered(rel, side.left_out):
            out[rel] = None
    return out


def _missing(base: State | None, side: State) -> bool:
    """A folder that is missing or suddenly empty is no change, whatever was in it; settings lie elsewhere and say nothing
    about it."""
    return base is not None and not in_folder(side.files) and not side.emptied and in_folder(base.files)


def _unreadable(side: State) -> bool:
    """A folder that can't be read whole is no state: the rest of it would go out alone, or beside an old version of that
    part, and what comes in would take its place unseen."""
    return UNREADABLE in side.left_out.values()


def _same_result(local: State, remote: State, ours: dict, theirs: dict) -> bool:
    return all(_same(local.files.get(rel), remote.files.get(rel)) for rel in {*ours, *theirs})


def _without_large_database(local: State, remote: State) -> bool:
    """The account's state has a database too large to travel, and this device hasn't the same one: the files around it
    are useless without it, and the app could start afresh on top of them."""
    return any(why == LARGE and (entry := remote.files.get(rel)) is not None and entry.kind == "db"
               and not _same(local.files.get(rel), entry) for rel, why in remote.left_out.items())


def _fits(paths: Iterable[str]) -> bool:
    """Whether the paths can be in one folder: no file where another's folder is."""
    every = set(paths)
    return not any(covered(rel.rsplit("/", 1)[0], every) for rel in every if "/" in rel.rstrip("/") and not rel.endswith("/"))


def _used_since(base: State | None, side: State) -> Use | None:
    return side.used if side.used is not None and (base is None or side.used != base.used) else None


def _winner(base: State | None, local: State, remote: State, old_place: bool = False) -> tuple[str, str]:
    """(local | remote, reason): whose state becomes the common one when both changed. Never by who asks: what can't be told
    by the uses goes by the parents, then by what the account has. The old place isn't the account's state, and a use of
    unknown time there proves nothing: what this device has goes first then."""
    here, there = _used_since(base, local), _used_since(base, remote)
    if here is None and there is None:
        return "remote", "nobody-used"  # only the app itself wrote, on both
    if there is None:
        return "local", "used-here"
    if here is None:
        return "remote", "used-there"
    order = later(here, there)
    if order is None and old_place:
        return "local", "unknown-order"
    if order is None or order == 0:
        if local.parent and local.parent == remote.id:
            return "local", "unknown-order"
        if order is None or remote.parent and remote.parent == local.id:
            return "remote", "unknown-order"
        return ("local" if local.id > remote.id else "remote"), "unknown-order"
    return ("remote", "used-last") if order < 0 else ("local", "used-last")


def _combine(base: State | None, local: State, remote: State, ours: dict, theirs: dict, old_place: bool) -> Decision | None:
    """Both changes together, or None where the parts could depend on each other."""
    before: Mapping[str, Entry] = base.files if base else {}
    for rel in {*ours, *theirs}:
        if any(rel.rpartition("/")[0] in side.tied for side in (base, local, remote) if side):
            return None
        if any(entry is not None and entry.kind == "db" for entry in (before.get(rel), local.files.get(rel), remote.files.get(rel))):
            return None
    both = {rel for rel in ours if rel in theirs and not _same(ours[rel], theirs[rel])}
    for rel in both:
        if any(entry is None or entry.kind != "settings" for entry in (ours[rel], theirs[rel])):
            return None
    side, reason = _winner(base, local, remote, old_place) if both else ("local", "separate-files")
    combined: dict[str, str] = {}
    for rel in {*before, *local.files, *remote.files}:
        if rel in both:
            combined[rel] = side
        elif rel in ours:
            if ours[rel] is not None:
                combined[rel] = "local"
        elif rel in theirs:
            if theirs[rel] is not None:
                combined[rel] = "remote"
        else:
            combined[rel] = "local" if rel in local.files else "remote"
    if not _fits(combined):
        return None
    return Decision(Act.COMBINE, ("remote" if side == "local" else "local") if both else "", combined, "separate-files")


def _settled(local: State, remote: State, decision: Decision, app_open: bool) -> Decision:
    """The last word on anything that would change this device's folder."""
    if decision.act not in (Act.TAKE, Act.COMBINE):
        return decision
    if _unreadable(local):
        return Decision(Act.HOLD, reason="unreadable")
    if _without_large_database(local, remote):
        return Decision(Act.HOLD, reason="large-database")
    if app_open:
        return Decision(Act.HOLD, reason="app-open")
    return decision


def decide(base: State | None, local: State, remote: State, *, app_open: bool, old_place: bool = False) -> Decision:
    """``base``: the last state this device had in common with the account; None: never one. ``local``: the folder now.
    ``remote``: the account's state, or with ``old_place`` what a device from before version 3 left there. A SEND is the caller's to read from a closed app's folder."""
    if not remote.files and not remote.emptied:
        # The account has nothing, or suddenly nothing: that deletes nothing here.
        if not local.files and not local.emptied or base and not changes(base, local):
            return Decision(Act.NOTHING, reason="missing-folder" if _missing(base, local) else "unchanged")
        if _unreadable(local):
            return Decision(Act.HOLD, reason="unreadable")
        return Decision(Act.SEND, reason="one-side" if base else "first-sync")
    if base is None and not local.files:
        return _settled(local, remote, Decision(Act.TAKE, reason="first-sync"), app_open)
    theirs = changes(base, remote)
    if _missing(base, local):
        # What comes back (a disk, a copy on its way) has to be compared with what it was, so nothing is put there now.
        return Decision(Act.HOLD if theirs else Act.NOTHING, reason="missing-folder")
    ours = changes(base, local)
    if not ours and not theirs:
        return Decision(Act.NOTHING, reason="unchanged")
    if base is None and not theirs:         # emptied by a person: a state like any other for a device that joins
        return _settled(local, remote, Decision(Act.TAKE, "local", reason="first-sync"), app_open)
    if not theirs:
        return Decision(Act.HOLD, reason="unreadable") if _unreadable(local) else Decision(Act.SEND, reason="one-side")
    if not ours:
        return _settled(local, remote, Decision(Act.TAKE, reason="one-side"), app_open)
    if _same_result(local, remote, ours, theirs):
        return Decision(Act.NOTHING, reason="same-result")
    if base is None:
        # Never one state before: a new device joins the account's, however fresh its own is. What it had is kept.
        return _settled(local, remote, Decision(Act.TAKE, "local", reason="first-sync"), app_open)
    combined = _combine(base, local, remote, ours, theirs, old_place)
    if combined is not None:
        return _settled(local, remote, combined, app_open)
    side, reason = _winner(base, local, remote, old_place)
    if side == "local":
        if _unreadable(local):
            return Decision(Act.HOLD, reason="unreadable")
        if app_open:
            return Decision(Act.HOLD, reason="app-open")        # its folder isn't a state yet, and it decides about another
        return Decision(Act.SEND, "remote", reason=reason)
    return _settled(local, remote, Decision(Act.TAKE, "local", reason=reason), app_open)
