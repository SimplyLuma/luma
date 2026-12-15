# SPDX-License-Identifier: Apache-2.0
"""Generated histories of one app's data on two or three devices, checked against the design after every step.

    PYTHONPATH=.:tests python tests/app_state_histories.py ADAPTER FROM TO [profile=NAME] [keep] [kinds=a,b]
    PYTHONPATH=.:tests python tests/app_state_histories.py ADAPTER replay FILE.json

ADAPTER  rule    the design itself (app_state_model.allowed) in an ideal account in memory: proves the histories can be met
         decide  luma_connect_sync.appstate.decide() in the same account
         today   AppData as it is in this tree, or the one LUMA_OLD_SYNC names, against the fake Hub
         new     AppData with whole states against the fake Hub; LUMA_OLD_SYNC=<tree of 9723d6d8> adds devices with an older Luma
A seed always gives the same history. A fault is shrunk to the fewest steps that still show it (``keep``: not shrunk)."""
from __future__ import annotations

import copy
import json
import os
import random
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app_state_model import DB, SETTINGS, Content, Fault, Oracle, allowed, combined, edit, is_db, is_large, key, rows_of, separate, show, together, torn  # noqa: E402

NAMES = ("Desk", "Lap", "Tab")
ACCEPT: set[str] = set()        # deviations from the design that are known and are to be looked past: accept=REASON,REASON
OFFERS = ("merges", "picks", "largemerges", "offers")      # where it is looked at what an app is offered
HOUR, DAY = 3_600_000, 86_400_000
START = 1_780_000_000_000
PERSON = ("doc", "del-doc", "set", "big", "del-big", "add", "play", "drop", "fat", "first", "clear")
FILES = ("older", "merges", "emptied", "picks", "again", "power", "hub", "dates", "settings", "names", "largemerges", "offers", "parts")        # only with real folders


# ================================================================ histories

PROFILES = {
    # everyday: nothing goes wrong, every clock can be known: the last used state must win
    "plain": dict(edit=10, sync=9, open=2, wait=2, net=1),
    "offline": dict(edit=10, sync=7, open=2, wait=3, net=4, reboot=1, clock=1),
    "accidents": dict(edit=10, sync=6, open=2, wait=1, net=1, crash=6, full=2, race=2),
    "clocks": dict(edit=10, sync=7, open=1, wait=2, net=4, reboot=3, clock=5),
    "disks": dict(edit=10, sync=8, open=1, wait=1, net=1, bad=5, backup=2, restore=3, crash=1),
    "lost": dict(edit=10, sync=8, open=1, wait=4, net=1, lose=2, back=2, crash=1),
    "person": dict(edit=10, sync=9, open=1, wait=3, net=1, pick=3, seen=3, drop=1, crash=1),
    "large": dict(edit=12, sync=8, open=1, wait=1, net=1, crash=2, bad=1),
    # the app merges by itself, on several devices at once; versions go while another device takes them
    "merges": dict(edit=10, sync=10, open=1, wait=1, net=1, merge=5, pick=1, drop=1, crash=1),
    "picks": dict(edit=10, sync=9, open=3, wait=2, net=1, pick=2, pickrace=3, seen=2, drop=1),
    "emptied": dict(edit=9, sync=9, open=1, wait=1, net=1, clear=2, bad=1, crash=1),
    "older": dict(edit=10, sync=9, open=1, wait=2, net=1, update=2, lose=1, back=1, crash=1),
    # the last device is new: the person opens the app there once, the last use of all, before it ever syncs
    "fresh": dict(edit=10, sync=8, open=1, wait=1, net=2, crash=1),
    # the app is removed and installed again, or reset; it may be opened before Sync runs
    "again": dict(edit=10, sync=9, open=1, wait=1, net=1, reinstall=4, crash=1),
    "power": dict(edit=10, sync=6, open=1, wait=1, net=1, power=5, dark=5, pick=1),
    # the Hub is put back to an earlier day, or serves old records as new ones
    "hub": dict(edit=10, sync=10, open=1, wait=1, net=2, hubsave=3, hubback=3, seen=1),
    # the Hub's date, the devices' dates
    "dates": dict(edit=10, sync=8, wait=3, net=2, reboot=1, clock=2, hubclock=4, seen=4, pick=1),
    # settings in dconf, beside the folder
    "settings": dict(edit=10, sync=9, open=1, wait=1, net=1, crash=3, power=1, pick=1, bad=1),
    "names": dict(edit=10, sync=9, open=1, wait=1, net=1, crash=2, pick=1),
    # an app that merges, large files that only one device has, and time
    "largemerges": dict(edit=10, sync=10, wait=4, net=1, merge=5, seen=2, pick=1),
    # a version merged on one of two devices that are offered it, one turned down, the only copy of a large file merged without it (31)
    "offers": dict(edit=4, sync=6, wait=1, open=1),
    # what a chosen version decides about: a large file it names and didn't have stays, one its folder lacked goes (40, 40a)
    "parts": dict(edit=3, sync=5, wait=1, open=1, crash=1),
    "all": dict(edit=14, sync=10, open=2, wait=3, net=3, reboot=1, clock=1, crash=3, full=1, race=1, bad=2, backup=1, restore=1, lose=1,
                back=1, pick=1, seen=1, drop=1),
}
APPS = {"docs": ("doc",) * 5 + ("del-doc", "set", "set"), "library": ("add",) * 4 + ("play",) * 3 + ("drop", "set", "start", "start", "vacuum"),
        "both": ("doc", "doc", "doc", "add", "add", "play", "set", "start", "del-doc"),
        "settings": ("set",) * 4 + ("doc",) * 3 + ("start",)}
DATES = (24 * 200, -24 * 200, 24 * 4000, 26, -26, 0, 0, 0)      # what the Hub's clock is off; never what a device's can be off


def generate(seed: int, profile: str) -> dict:
    rng = random.Random(f"{profile}:{seed}")
    devices = list(NAMES[:rng.choice((2, 2, 3))])
    app = rng.choice(("docs", "library", "library", "both"))
    edits = APPS[app] + (("big", "big", "del-big") if profile in ("large", "all", "largemerges") else ()) + (("fat",) if profile == "large" and app != "docs" else ())
    if profile in ("settings", "names"):
        app = "settings" if profile == "settings" else "docs"
        edits = APPS[app]
    weights, steps, n = PROFILES[profile], [], 0
    old = rng.sample(devices, rng.randint(1, len(devices))) if profile == "older" else []

    def one(d: str) -> list:
        nonlocal n
        n += 1
        return ["edit", d, rng.choice(edits), rng.randint(1, 3), n]
    for _ in range(rng.randint(1, 3)):
        steps.append(one(devices[0]))
    steps += [["sync", d] for d in devices if rng.random() < .85]
    for _ in range(rng.randint(5, 24)):
        what, d = rng.choices(list(weights), list(weights.values()))[0], rng.choice(devices)
        if what == "edit":
            steps += [one(d) for _ in range(rng.choice((1, 1, 2)))]
        elif what in ("crash", "full", "race"):
            at = rng.choice((rng.randint(0, 12), rng.randint(0, 80)))
            steps.append(["sync", d, what, at] if what != "race" else ["sync", d, what, rng.randint(0, 4), rng.choice([o for o in devices if o != d])])
        elif what in ("power", "dark"):
            steps.append(["sync", d, what, rng.choice((rng.randint(0, 20), rng.randint(0, 80)))])
        elif what == "reinstall":
            n += 1
            steps.append(["reinstall", d, rng.choice(("none", "empty", "equal", "equal", "reset")), rng.randint(1, 3), n])
            if rng.random() < .5:
                n += 1
                steps.append(["edit", d, "first", 0, n] if app != "docs" else ["edit", d, "doc", rng.randint(1, 3), n])
            if rng.random() < .7:
                steps.append(["sync", d])
        elif what == "hubsave":
            steps.append(["hub", "save"])
        elif what == "hubback":
            steps.append(["hub", rng.choice(("restore", "restore", "older"))])
        elif what == "hubclock":
            steps.append(["hub", "clock", rng.choice(DATES)])
        elif what == "wait":
            steps.append(["wait", rng.choice((1, 5, 24, 24 * 20, 24 * 100))])
        elif what == "clock":
            steps.append(["clock", d, rng.choice((-24 * 3650, -30, -1, 2, 24 * 400))])
        elif what == "bad":
            steps.append(["bad", d, rng.choice(("missing", "empty", "unreadable"))])
            steps += [["sync", d] for _ in range(rng.randint(0, 2))]
            steps.append(["good", d])
        elif what == "backup":
            steps.append(["backup", d])
        elif what == "restore":
            n += 1
            steps.append(["restore", d, rng.choice(("app", "all", "all")), n])
        elif what == "pick":
            steps.append(["pick", d, rng.randint(0, 5)])
        elif what == "pickrace":
            steps.append(["pick", d, rng.randint(0, 5), "race", rng.randint(0, 5), rng.choice([o for o in devices if o != d])])
        elif what in ("clear", "merge"):
            n += 1
            steps.append(["edit", d, what, 1, n])
        elif what == "drop":
            steps.append(["drop", d, rng.randint(0, 5)])
        else:
            steps.append([what, d])
    if profile == "dates":
        for block in rng.sample(("by age", "kept again", "stale use"), rng.randint(1, 3)):
            steps += dates(block, devices, rng, one, edits)
    if profile == "offers":
        for block in rng.sample(("merged", "turned down", "only copy"), rng.randint(1, 3)):
            steps += offers(block, devices, rng, one, edits)
    if profile == "parts":
        for block in rng.sample(("elsewhere", "lacking"), rng.randint(1, 2)):
            steps += parts(block, devices, rng, one, edits)
    if profile == "fresh":
        new = devices[-1]
        n += 1
        steps = [s for s in steps if new not in s[1:]] + [["sync", devices[0]], ["edit", new, "first", 0, n], ["sync", new]] + \
            [one(rng.choice(devices)) if rng.random() < .5 else ["sync", rng.choice(devices)] for _ in range(rng.randint(0, 6))]
    return {"seed": seed, "profile": profile, "app": app, "devices": devices, "old": old, "steps": steps}


def dates(block: str, devices: list[str], rng, one, edits) -> list:
    """Parts of a history that need several things in a row."""
    a, b = rng.sample(devices, 2)
    mine = "doc" if "doc" in edits else "add"
    both = [["sync", a], ["sync", b], ["sync", a], ["sync", b]]

    def apart() -> list:                # both change the app; the version kept is the one from a
        first, second = one(a), one(b)
        return [[*first[:2], mine, 1, first[4]], [*second[:2], mine, 1, second[4]], ["sync", a], ["sync", b], ["sync", a]]
    calm = [["hub", "clock", 0], *([["sync", d] for d in devices] * 2)]
    if block == "by age":               # seen, then the Hub's or a device's date leaps, for a pass or two or for days
        leap = ["hub", "clock", rng.choice((24 * 200, 24 * 4000))] if rng.random() < .7 else ["clock", rng.choice((a, b)), 24 * 400]
        return [*calm, *apart(), *apart(), ["seen", a], ["wait", 30], leap, *both[:2], ["wait", rng.choice((1, 30))], *both, *calm]
    if block == "kept again":           # chosen, replaced again by choice, and so kept a second time
        return [*calm, *apart(), ["seen", a], ["wait", 24 * 80], *both, ["pick", a, 0], *both, ["pick", a, 0], *both, *apart(), ["seen", a], ["wait", 24 * 15],
                *both, ["wait", 30], *both]
    return [["hub", "clock", 24 * 200], one(a), *both, *calm, *[one(b), ["wait", 1], one(a), ["wait", 1], *both][rng.randint(0, 1):], *calm]


def offers(block: str, devices: list[str], rng, one, edits) -> list:
    """Two devices with different states, and what becomes of the one that isn't used."""
    a, b = rng.sample(devices, 2)
    mine, calm = "doc" if "doc" in edits else "add", [["sync", d] for d in devices] * 2

    def edit_(d: str, kind: str = mine) -> list:
        step = one(d)
        return [*step[:2], kind, rng.randint(1, 3), step[4]]
    later = [["wait", 1], edit_(b), ["sync", b], *calm]          # b is used last: a's state is the other version
    if block == "merged":
        return [*calm, edit_(a), *later, edit_(rng.choice((a, b)), "merge"), *[["sync", d] for d in rng.sample(devices, len(devices))], *calm]
    if block == "turned down":
        return [*calm, edit_(a), *later, ["pick", rng.choice((a, b)), 0], *calm, edit_(rng.choice((a, b)), "merge"), *calm]
    days = [["seen", a], *calm, ["wait", 24 * 100], *calm, ["wait", 30], *calm]
    return [*calm, edit_(a, "big"), *([edit_(a)] * rng.randint(0, 1)), *later, *([edit_(b, "merge"), *calm] * rng.randint(0, 1)), *days, edit_(a), *later, *days]


def parts(block: str, devices: list[str], rng, one, edits) -> list:
    """40a. "elsewhere": a's state is the version and names b's large file; b has put another in its place since, or deleted it.
    "lacking": b made the file after a's state, which has none."""
    a, b = rng.sample(devices, 2)
    mine, calm = "doc" if "doc" in edits else "add", [["sync", d] for d in devices] * 2

    def edit_(d: str, kind: str = mine) -> list:
        step = one(d)
        return [*step[:2], kind, 1, step[4]]
    first = [edit_(b, "big"), *calm] if block == "elsewhere" else [edit_(b, "del-big"), *calm]
    then = rng.choice(("big", "big", "del-big")) if block == "elsewhere" else "big"
    return [*calm, *first, edit_(a), ["wait", 1], *([["sync", a]] * rng.randint(0, 1)), edit_(b, then), edit_(b), ["sync", a], ["sync", b], *calm,
            ["pick", rng.choice((a, b)), 0], *[["sync", d] for d in rng.sample(devices, len(devices))], *calm]


def told(step: list) -> str:
    what, *rest = step
    if what == "edit":
        d, kind, name, n = rest
        return f"{d}: " + {"doc": f"writes doc{name}=#{n}", "del-doc": f"deletes doc{name}", "set": f"changes a setting (#{n})",
                           "big": f"saves a file over the limit (L{n})", "del-big": "deletes the file over the limit",
                           "add": f"adds game{n} to the library", "play": f"plays a game (its save is now #{n})", "drop": "removes a game",
                           "clear": "deletes everything in the app, one by one", "merge": f"the app takes in the other state by itself (#{n})", "first": f"opens the app for the first time: an empty library (#{n})",
                           "start": f"the app starts and writes to its database (#{n}), nobody uses it", "vacuum": "the app rewrites its database, same rows",
                           "fat": "the library itself grows over the limit"}[kind]
    if what == "sync":
        return f"{rest[0]}: syncs" + {"crash": f", killed at write {rest[2] if len(rest) > 2 else ''}",
                                                     "power": f", the power goes at write {rest[2] if len(rest) > 2 else ''}", "dark": f", the power goes at write {rest[2] if len(rest) > 2 else ''}, renames too", "full": ", the disk runs full on the way",
                                      "race": f", {rest[3] if len(rest) > 3 else ''} syncs in between"}.get(rest[1] if len(rest) > 1 else "", "")
    if what == "reinstall":
        return f"{rest[0]}: the app is " + {"none": "installed again, not opened yet", "empty": "installed again, its folder is empty", "equal": "installed again with files like those before",
                                           "reset": f"reset in its folder, and makes a new empty library (#{rest[3]})"}[rest[1]]
    if what == "hub":
        return "the Hub " + {"save": "is backed up", "restore": "is put back to its backup", "older": "serves the records of its backup as new ones", "clock": f"is {rest[-1]} h off"}[rest[0]]
    return {"open": "opens the app, or closes it", "net": "goes offline, or online again", "reboot": "restarts", "clock": "its clock jumps by {} h",
            "bad": "its folder is {}", "good": "its folder is there again", "backup": "a backup is made", "restore": "the backup is put back ({})",
            "lose": "is lost", "back": "is found again", "pick": "Use This Version", "merge": "the app merges the other state itself", "account": "goes to another account, or back", "seen": "sees the notice", "drop": "deletes a version",
            "update": "gets the new Luma", "wait": "{} hours pass"}[what].format(rest[-1] if what != "restore" else rest[1]).join(
                (f"{rest[0]}: " if what != "wait" else "", ""))


class World:
    """Runs a history and checks it."""

    def __init__(self, history: dict, adapter) -> None:
        self.h, self.adapter, self.devices = history, adapter, history["devices"]
        self.now, self.oracle = START, Oracle()
        self.open: set[str] = set()
        self.offline: set[str] = set()
        self.lost: set[str] = set()
        self.ever_lost: set[str] = set()
        self.bad: dict[str, str] = {}
        self.dirty: set[str] = set()
        self.joined: set[str] = set()           # had a state in common with the account once
        self.synced: set[str] = set()           # in this step
        self.failed = Counter()                 # passes in a row that brought nothing about, while the server could be reached
        self.newest: dict[str, tuple[str, tuple[int, int]]] = {}        # version -> its device and time, of all there ever were
        self.superseded: set[str] = set()       # versions of which the same device has a newer one
        self.equal: dict[str, Content] = {}     # device -> its folder when it last was the account's state
        self.stopped: dict[str, tuple[Content | None, set[str]]] = {}     # device -> the state it was taking, its large files before
        self.unchanged: set[int] = set()        # states that are what their device had synced last
        self.meanwhile = lambda: None           # what another device does in the middle of a person's choice
        self.elsewhere: set[str] = set()        # the file over the limit in their state was on another device when they synced last
        self.old: set[str] = set(history["old"])
        self.skew, self.boot, self.empty = Counter(), Counter(), Counter()
        self.booted = {d: START - DAY for d in (*self.devices, "Watch")}
        self.contacts: list[tuple[str, int]] = []
        self.contact: dict[tuple[str, int], int] = {}         # device, boot -> when it last heard the server
        self.uses: list[tuple[int, str, int, int, int]] = []     # when, device, boot, state, how far off that time can be
        self.seen_at: dict[str, tuple[int, Content]] = {}
        self.saved: dict[str, int] = {}
        self.backup_state: dict[str, int] = {}
        self.backup_equal: dict[str, Content] = {}
        self.strict = True          # the order of all uses can be known and nobody chose a version or put a backup back
        self.trouble: list[str] = []
        self.count = Counter()
        self.kept_at: dict[str, int] = {}
        self.order: dict[str, tuple[int, int]] = {}     # version -> when it was kept last, by the judge's own clock
        self.never_held: dict[str, int] = {}    # device -> the state in a folder that was emptied before the first sync of all
        self.old_place = 0                      # the state the old place has from the last device with an older Luma
        self.halfway: set[str] = set()          # stopped with the settings, which are outside the folder, not loaded yet
        self.calm: set[str] | None = None       # devices that synced since the Hub's date is right again
        self.off = self.picked = False          # the Hub's date was wrong; a version was chosen
        self.strict_then = True
        self.had: dict[str, set[str]] = {d: set() for d in self.devices}       # every large file that was ever on the device
        self.decides: set[str] = set()          # versions that say something about the app's folder (40)
        self.large_made: set[str] = set()       # every file over the limit there ever was
        self.merged: list[tuple[str, int]] = []         # a version an app took in -> the state that holds both
        self.turned: list[tuple[Content, int]] = []     # what a person turned down -> the state they chose
        self.hub_saved: tuple | None = None
        self.hub_lost: tuple[int, int] | None = None    # the account's state when the Hub went back, and how many uses there were
        self.by_person: set[int] = set()        # states the person made something in
        self.held: set[str] = set()             # 45 e: every content the account's state ever held
        self.may_go: set[str] = set()           # of those: what a person deleted with a version, an expiry, or a Hub put back may take
        self.autos: dict[str, tuple[int, Content]] = {}     # automatic versions (45 a) -> when they were first listed, what they hold
        self.undo: dict[str, int] = {}          # 45 l: what Use This Version replaced -> when: the person's version, seen then
        self.taken_back: dict[str, tuple[str, str]] = {}    # device -> the account's state put over its new start at a first sync, the notice then (45 c)
        adapter.start(self)

    def run(self) -> None:
        for index, step in enumerate(self.h["steps"]):
            self.now += 60_000
            where = f"step {index + 1} ({told(step)})"
            self.synced.clear()
            if self.step(step, where) is not False:
                self.check(where)
        self.finish()

    # -- what happens
    def step(self, step: list, where: str):
        what, d, *rest = step
        if what == "hub":
            return self.hub(d, *rest)
        if what == "wait":
            self.now += d * HOUR
            return False
        if d in self.lost and what != "back":
            return False
        if what == "edit":
            if d in self.bad:
                return False
            return self.edit(d, *rest)
        if what == "sync":
            return self.sync(d, where, *rest)
        if what == "open":
            self.open ^= {d}
            self.adapter.opened(d, d in self.open)
        elif what == "net":
            self.offline ^= {d}
        elif what == "reboot":
            self.boot[d] += 1
            self.booted[d] = self.now
            self.open.discard(d)
            self.adapter.restart(d)
        elif what == "clock":
            self.skew[d] = rest[0] * HOUR
        elif what == "bad":
            if d in self.bad or d in self.open or d in self.dirty or not self.oracle.at.get(d):
                return False
            self.bad[d] = rest[0]
            self.adapter.bad(d, rest[0])
            if rest[0] == "empty" and d not in self.old and getattr(self.adapter, "dconf", None) is not None and not self.equal.get(d, {}).keys() - {SETTINGS}:
                # 39b: "A folder emptied before the very first sync was never held: nothing is owed." The same when the state
                # synced last has no files: none of what the account holds is missing here (21). What is there now are the
                # settings, outside the folder. When the folder comes back, so does what is owed.
                self.never_held[d] = at = self.oracle.at[d]
                for number in self.oracle.ancestors(at) - {0}:
                    self.oracle.nodes[number].free = "emptied before the first sync"
                left = {r: v for r, v in self.oracle.content(d).items() if r == SETTINGS}
                self.oracle.at[d] = self.oracle.add(left, set(), d, f"{d}, the settings alone") if left else 0
        elif what == "good":
            self.good(d)
        elif what == "backup":
            if d in self.bad or d in self.dirty or d in self.open:
                return False
            self.backup_state[d], self.backup_equal[d] = self.oracle.at.get(d, 0), self.equal.get(d, {})
            self.adapter.backup(d)
        elif what == "restore":
            return self.restore(d, *rest)
        elif what == "reinstall":
            return self.reinstall(d, *rest)
        elif what == "lose":
            if len(self.devices) - len(self.lost) < 2:
                return False
            self.lost.add(d)
            self.ever_lost.add(d)
        elif what == "back":
            self.lost.discard(d)
        elif what == "update":
            if d in self.old and d not in self.bad:
                self.old.discard(d)
                self.open.discard(d)
                self.adapter.update(d)
        elif what in ("pick", "drop", "seen"):
            return self.versions(d, what, *rest)

    def reinstall(self, d: str, how: str, some: int, n: int):
        """Decision 21. Only for a device whose folder was the account's state: what never was sent goes with the app."""
        here = self.adapter.read(d)
        if d in self.bad or d in self.open or d in self.dirty or d in self.old or not here or self.equal.get(d) != here:
            return False
        if how == "reset" and DB not in here:
            how = "none"            # without a library, a reset is what a person deleting everything in the app looks like (8)
        keep = dict([(r, v) for r, v in sorted(here.items()) if not is_db(r) and "/saves/" not in r and not is_large(v)][:some]) if how == "equal" else {}
        if keep == here:
            keep = {}
        large = self.adapter.large(d)
        self.adapter.reinstall(d, how, keep)
        self.oracle.gone |= large - self.adapter.large(d)
        self.joined.discard(d)                  # a first start: nothing in common with the account (newcomer, in sync())
        self.elsewhere.discard(d)
        if how == "reset":
            keep = edit({}, "first", 0, n)
            self.adapter.write(d, {}, keep)
        new = self.oracle.by.get(key(keep)) is None
        self.oracle.at[d] = self.oracle.add(keep, set(), d, f"{d}, installed again") if keep else 0
        if new and keep:
            self.oracle.nodes[self.oracle.at[d]].free = "made by the app itself"
        if how == "reset":
            self.uses.append((self.now, d, self.boot[d], self.oracle.at[d], self.near(d)))
            self.adapter.used(d)
        self.count[f"installed again, {how}"] += 1

    def hub(self, what: str, hours: int = 0):
        if what == "clock":
            # A time that can't be is no time (24), so who was used last can't be told, until the date is right again and
            # every device has the account's state since (calm): "replaced at the next real one".
            if hours and not self.off:
                self.strict_then, self.off = self.strict, True
            self.strict, self.calm = (False, set() if not hours else None) if self.off else (self.strict, None)
            self.adapter.hub("clock", hours * HOUR)
            return None
        if what == "save":
            self.adapter.hub("save")
            self.hub_saved = dict(self.seen_at), dict(self.newest), set(self.superseded), dict(self.kept_at), dict(self.order)
            return False
        if self.hub_saved is None or self.dirty:
            return False
        before = self.oracle.account
        holders = [d for d in self.devices if d not in self.lost and d not in self.bad and self.oracle.at.get(d) == before]
        others = all(self.oracle.from_(before, self.oracle.at.get(d, 0)) for d in self.devices if d not in self.lost)
        self.adapter.hub(what)
        self.seen_at, self.newest, self.superseded = dict(self.hub_saved[0]), dict(self.hub_saved[1]), set(self.hub_saved[2])
        self.kept_at, self.order = dict(self.hub_saved[3]), dict(self.hub_saved[4])
        self.strict, self.oracle.any_base = False, True
        there = self.oracle.covered([c for _w, c in self.present()])
        for node in self.oracle.nodes[1:]:
            if node.number not in there:
                node.free = "only the Hub had it, and it was put back"
        self.may_go |= self.held                # 23: what only the Hub had
        self.autos.clear()
        content = next(iter(self.adapter.account()), {})
        number = self.oracle.known(content)
        if number is None:
            raise Fault("mix", f"the Hub's older state is none a device ever made\n      {show(content)}")
        self.oracle.account = number
        if before and before != number and holders and others:
            self.hub_lost = before, len(self.uses)
        self.count[f"hub {what}"] += 1
        return None

    def offers(self, d: str) -> str:
        """The version the app on this device would be given to merge."""
        if d in self.old | self.open | self.offline | self.dirty | self.lost or d in self.bad:
            return ""
        return (self.adapter.offered(d) or ("",))[0]

    def check_offers(self, d: str, where: str) -> None:
        """31, 31a, 31b: merged on one device is merged on those that took a state which holds the result; turned down is turned down."""
        if not (offered := self.offers(d)):
            return
        at = self.oracle.at.get(d, 0)
        content = next((c for i, c, _s in self.adapter.versions(d) if i == offered), None)
        for other, number in self.turned:
            if content == other and self.oracle.from_(at, number):
                raise Fault("turned-down", f"{where}: {d}'s app is offered version {offered[:8]}, which the person turned down")
        for ident, number in self.merged:
            if ident == offered and self.oracle.from_(at, number) and at:
                content = next((c for i, c, _s in self.adapter.versions(d) if i == ident), {})
                if not {v for v in content.values() if is_large(v)} & (self.adapter.large(d) - set((self.adapter.read(d) or {}).values())):
                    raise Fault("merged-again", f"{where}: {d}'s app is offered version {ident[:8]}, and its folder holds it already")

    def edit(self, d: str, kind: str, name: int, n: int):
        if self.oracle.at.get(d) and self.adapter.read(d) is None:
            self.count["opened without its folder"] += 1        # the app starts afresh; what was there is still owed
            self.oracle.at[d] = 0
            self.strict = False
        if d in self.halfway:
            return False                        # Sync starts before the app is opened, and ends what it began (32)
        before = self.oracle.content(d)
        if kind == "merge":
            return self.merge(d, n)
        if kind == "del-big" and "data/disc.iso" not in (self.adapter.read(d) or {}):
            return False
        if kind == "del-big" and d in self.elsewhere:
            return False        # an own one put there since and deleted again: in the folder, nothing happened
        if kind == "vacuum":
            return self.adapter.vacuum(d) if DB in before else False
        if kind == "fat":
            if DB not in before:
                return False
            value = {**rows_of(before), "fat": n}
            after = {**before, DB: "db:" + json.dumps(value, sort_keys=True)}
            self.count["fat"] += 1
        else:
            after = edit(before, kind, name, n)
        if after == before:
            return False
        self.adapter.write(d, before, after)
        if DB in after and DB not in before and DB in self.equal.get(d, {}):
            self.strict = False     # 39a: "the account's state comes back, ... also when the old library file is gone and the new one doesn't descend from it"
        for rel in before.keys() & {r for r, v in before.items() if is_large(v) and after.get(r) != v}:
            self.oracle.gone.add(before[rel])           # by the person's hand, where it was
        if kind == "clear":                         # by the person's hand
            self.oracle.cleared(d)
            if self.equal.get(d) == {} and d in self.joined:        # what it had last synced was empty, too: nothing changed here
                self.unchanged.add(self.oracle.at[d])
            self.strict = self.strict and d in self.joined      # never a common state: the account's wins over nothing, too
        else:
            self.oracle.edited(d, after, f"{d}, edit {n}")
        self.large_made |= {v for v in after.values() if is_large(v)}
        self.had[d] |= self.adapter.large(d)
        if kind in ("doc", "add", "big"):
            self.by_person.add(self.oracle.at[d])
        if kind in PERSON:
            self.uses.append((self.now, d, self.boot[d], self.oracle.at[d], self.near(d)))
            self.adapter.used(d)

    def merge(self, d: str, n: int):
        """OtherState, then the app puts both together in its own folder, then Merged. Every device may do that for the same pair."""
        if d in self.old or d in self.open or d in self.offline or d in self.dirty or not (given := self.adapter.other(d)):
            return False
        ident, other = given
        self.known(other, f"{d}: the other state")
        mine, number = self.oracle.at.get(d, 0), self.oracle.known(other)
        before = self.oracle.content(d)
        after = together(before, other, n)
        twin = next((e for e in self.devices if e != d and self.oracle.at.get(e) == mine and self.offers(e) == ident), "")
        if after != before:
            self.adapter.write(d, before, after)
            self.oracle.at[d] = self.oracle.add(after, {mine, number}, d, f"{d}, merged {n}")
            self.uses.append((self.now, d, self.boot[d], self.oracle.at[d], self.near(d)))
            self.adapter.used(d)
        if twin:
            self.count["offered to two devices"] += 1
        self.adapter.merged(d, ident)
        if twin and self.offers(twin) != ident and mine != self.oracle.at[d]:
            raise Fault("merged-early", f"{d}'s app merged version {ident[:8]} and sent nothing yet, but {twin} isn't offered it any more")
        if mine != self.oracle.at[d]:
            self.merged.append((ident, self.oracle.at[d]))
        self.count["merged by the app"] += 1

    def near(self, d: str) -> int:
        """A sleep the running time missed shows only between two contacts: before the first one since the start, the device
        knows no more than that it ran this long after the last one before."""
        heard = self.contact.get((d, self.boot[d]))
        if heard is not None:
            return 5_000 + int((self.now - heard) * 1e-3)           # clocks drift
        last = max((at for (other, _boot), at in self.contact.items() if other == d), default=0)
        return 5_000 + self.booted[d] - last

    def sync(self, d: str, where: str, fault: str = "", at: int = 0, other: str = ""):
        if fault == "race" and (other in self.lost or other in self.offline):
            fault = ""
        was_open, before = d in self.open, self.adapter.read(d) if d not in self.bad else None
        own = self.adapter.own(d)
        mine, first = self.oracle.at.get(d, 0), d not in self.joined and d not in self.old
        theirs = [c for c in self.adapter.account()[:1] if c] if first else []
        if first and fault == "race":
            self.strict = False                 # the other one may be the account's first
        if d not in self.offline:
            self.contact[d, self.boot[d]] = self.now
            self.contacts.append((d, self.now))
        result = self.adapter.sync(d, fault, at, other)
        if result in ("killed", "failed") and before is not None:
            self.stopped[d] = next(iter(self.adapter.account()), None), {v for v in before.values() if is_large(v)}
        self.count[f"sync {result}"] += 1
        if first and result == "ok" and fault != "race" and theirs and mine and d not in self.offline and not was_open and d not in self.bad:
            self.told_at_first(d, mine, before, where)
        if d not in self.offline and not fault and d not in self.old:
            self.failed[d] = 0 if result == "ok" else self.failed[d] + 1
            status, _reason = self.adapter.status(d) if "false-synced" not in ACCEPT else ("", "")
            if status == "synced" and (self.failed[d] > 1 or self.failed[d] and d in self.bad):
                raise Fault("false-synced", f"{where}: {d} says it is synced after {self.failed[d]} passes that failed")
            if status == "synced" and result == "ok" and d not in self.bad:
                there, here = next(iter(self.adapter.account()), None), self.adapter.read(d) or {}
                if there is None:       # 1, 41: until a device sent the first whole state, the account's is the one in the old place
                    there = self.h["old"] and self.adapter.in_the_old_place() or {}
                if not getattr(self.adapter, "hidden", False) and not self.oracle.matches(there, here):
                    raise Fault("false-synced", f"{where}: {d} says it is synced\n      here    {show(here)}\n      account {show(there)}")
        if d not in self.offline and d in self.old:
            if result == "ok" and not was_open and d not in self.bad:
                self.equal[d] = self.adapter.read(d) or {}          # the old place's state is the account's until there is a new one
        elif d not in self.offline:
            self.compare(d)
        elif not fault and d not in self.old and d not in self.bad and not {"false-synced", "offline-synced"} & ACCEPT:
            here = self.adapter.read(d) or {}           # decision 20: what is in the folder now, also without a server
            if here != self.equal.get(d, {}) and self.adapter.status(d)[0] == "synced":
                raise Fault("offline-synced", f"{where}: {d} is offline and says it is synced\n      here    {show(here)}\n"
                                            f"      last the account's: {show(self.equal.get(d))}")
        if result == "killed":
            self.dirty.add(d)
            if d in self.old:
                self.joined.add(d)
            if first and self.adapter.account():
                self.joined.add(d)              # it may have been sent before the end, or not: then the account's wins later
                self.strict = False
        elif result == "ok" and d not in self.offline:
            self.dirty.discard(d)
            if d in self.old and d not in self.bad:
                self.joined.add(d)              # what it had in common with the old place counts after its update
        if result == "ok" and not was_open and d not in self.offline:
            self.synced.add(d)
        if d in self.bad:
            if self.bad[d] == "empty":
                self.empty[d] += 1
                self.strict = self.strict and self.empty[d] < 2     # taken for a new one by now: what comes back is another folder
            return
        self.empty[d] = 0
        if first and result == "ok" and d not in self.offline and not was_open and (theirs or self.adapter.account()) and \
                not (theirs and not (here := self.adapter.read(d)) and not self.oracle.matches(next(iter(self.adapter.account()), {}), here or {})):       # an empty folder that waits has nothing in common yet (39a)
            self.joined.add(d)
            if mine and theirs:
                self.strict = False             # no common state: the account's wins, whoever was used last
                number, now = self.oracle.known(theirs[0]), next(iter(self.adapter.account()), theirs[0])
                if number is not None and key(now) != key(theirs[0]) and fault != "race" and not any(
                        key(now) == key(c) for c, _l in combined({}, self.oracle.nodes[mine].content, theirs[0])):
                    # 45 c, k: a state is taken back at most once. The next new start over the same state goes out, provided
                    # what it replaces is kept as an automatic version (a), and the person is told nothing new: one notice for both (k).
                    auto, (was, told) = self.adapter.automatic(), self.taken_back.get(d, ("", ""))
                    if was != key(theirs[0]) or not any(i in auto and key(c) == key(theirs[0]) for i, c, _s in self.adapter.versions(d)):
                        raise Fault("newcomer", f"{where}: {d} was never synced before and replaced the account's state\n"
                                                f"      {show(theirs[0])}\n      with {show(now)}")
                    # 45 k, m: a "both-open" notice (the app flips between devices, said once) counts only the person's versions;
                    # what this start replaced is automatic, so it is never about this start (again 139)
                    notice = getattr(self.adapter, "notice", lambda _d: None)(d)
                    if self.notice_id(d) not in ("", told) and not (isinstance(notice, dict) and notice.get("kind") == "both-open"):
                        raise Fault("no-notice", f"{where}: a second new start on {d} went out with a second notice (45 k: one in total)")
                    self.count["a new start over a state taken back once goes out (45 c, k)"] += 1
                elif key(now) == key(theirs[0]) and key(here or {}) == key(theirs[0]) and key(before or {}) != key(theirs[0]):
                    self.taken_back[d] = key(theirs[0]), self.notice_id(d)      # 45 c: the account's state was put over its new start
        halfway = {SETTINGS} if d in self.halfway else set()      # 32: the settings are finished at the next start, whatever is open
        if was_open and {r: v for r, v in (self.adapter.read(d) or {}).items() if r not in halfway} != {r: v for r, v in (before or {}).items() if r not in halfway}:
            raise Fault("open", f"{where}: the folder was changed while the app is open")
        if result not in ("ok", "not now"):
            self.count["own files away after a stop"] += self.adapter.own(d) != own     # until the next sync
        elif self.adapter.own(d) != own != "gone":
            raise Fault("own-files", f"{where}: files that never sync were touched: {own} -> {self.adapter.own(d)}")

    def notice_id(self, d: str) -> str:
        notice = getattr(self.adapter, "notice", lambda _d: None)(d)
        return notice.get("id", "") if isinstance(notice, dict) else ""

    def told_at_first(self, d: str, mine: int, before: Content, where: str) -> None:
        """Decisions 1 and 30: a library the person made is never replaced without a word; what the app made by itself is, without one."""
        now = self.adapter.read(d) or {}
        replaced = any(now.get(rel) != value for rel, value in before.items() if rel != SETTINGS)
        made = bool({mine, *self.oracle.ancestors(mine)} & self.by_person)
        if not hasattr(self.adapter, "notice") or not replaced or any(c.get(rel) == value for c in [now] for rel, value in before.items() if rel == DB):
            return
        self.count["first sync over something"] += 1
        notice = self.adapter.notice(d)
        if made and not notice:
            raise Fault("no-notice", f"{where}: what the person made on {d} was replaced, and nothing says so\n      {show(before)}\n      {show(now)}")

    def compare(self, d: str) -> None:
        """Remembers the folder if it is the account's state at this moment."""
        if d not in self.old and d not in self.bad:
            here = self.adapter.read(d) or {}
            if getattr(self.adapter, "hidden", False) or self.oracle.matches(next(iter(self.adapter.account()), {}), here):
                self.equal[d] = here

    def between(self, other: str) -> None:
        """Another device syncs while one is in the middle of it."""
        self.contact[other, self.boot[other]] = self.now
        self.contacts.append((other, self.now))
        if other not in self.joined:
            self.strict = False
        if self.adapter.sync(other, "", 0, "") == "ok" and other not in self.bad and other not in self.old:
            for content in self.adapter.account():
                self.known(content, f"{other} in between: the account")
                self.oracle.sent(content)
            if (content := self.adapter.read(other)) is not None:
                self.oracle.found(other, content, f"{other} in between")
                self.compare(other)
                self.joined.add(other)

    def good(self, d: str) -> None:
        if d not in self.bad:
            return
        how = self.bad.pop(d)
        # 38: "Putting back a folder that was moved aside later is compared like any other folder; what differs is kept." With a
        # folder made anew meanwhile it is another one (21: "New inode ... = a first start"): the account's state may win.
        self.strict = self.strict and not (how == "missing" and hasattr(self.adapter, "folder") and self.adapter.content(self.adapter.folder(d)))
        self.adapter.good(d, how)
        away = self.oracle.at.get(d, 0)
        if d in self.never_held:
            alone, away = away, self.never_held.pop(d)
            self.oracle.nodes[away].free = ""
            if alone and self.oracle.nodes[alone].content.get(SETTINGS) == self.oracle.nodes[away].content.get(SETTINGS) and not self.oracle.from_(alone, away):
                self.oracle.nodes[away].parents.add(alone)          # the settings alone, whole: the state that is back holds them
        if (here := self.adapter.read(d)) is None or getattr(self.adapter, "dconf", None) is None:
            return
        files, value = {r: v for r, v in self.oracle.nodes[away].content.items() if r != SETTINGS}, here.get(SETTINGS)
        if {r: v for r, v in here.items() if r != SETTINGS} == files and value != self.oracle.nodes[away].content.get(SETTINGS):
            # The settings, outside the folder, are today's: the test made this mix, not Sync, so it is owed to nobody. The
            # state before still is: what is made from here holds its files, and its settings have to be somewhere (29).
            had = self.oracle.nodes[away].content.get(SETTINGS)
            new = self.oracle.by.get(key(here)) is None
            self.oracle.at[d] = number = self.oracle.add(here, set() if had else {away}, d, f"{d}, its folder came back beside newer settings")
            if had and not self.oracle.from_(away, number):
                self.oracle.nodes[number].soft[away] = had
            if new:
                self.oracle.nodes[number].free = "a folder that came back beside newer settings"
        else:
            self.oracle.at[d] = away

    def between_settings(self, d: str, seen: Content, taking: Content | None) -> bool:
        """32: "Settings (dconf) are loaded in the same journal step as the swap, finished at the next start before the app is
        read." A device that was stopped in that step has the files of one side, whole, and the settings of either or none."""
        if getattr(self.adapter, "dconf", None) is None or d not in self.dirty:
            return False
        before = self.oracle.content(d)
        files = {r: v for r, v in seen.items() if r != SETTINGS}
        for side in filter(None, (taking, before)):
            if {r: v for r, v in side.items() if r != SETTINGS} == files and seen.get(SETTINGS) in (None, before.get(SETTINGS), (taking or {}).get(SETTINGS)) \
                    and (number := self.oracle.known(side)) is not None:
                self.oracle.at[d] = number
                return True
        return False

    def restore(self, d: str, what: str, n: int):
        if d not in self.backup_state or d in self.bad:
            return False
        self.open.discard(d)
        state, large = self.backup_state[d], self.adapter.large(d)
        self.adapter.restore(d, what)
        self.oracle.gone |= large - self.adapter.large(d)
        self.strict = False
        if what == "all":                   # everything on the device, what Sync remembers too: the device is back in that time
            self.dirty.discard(d)
            self.oracle.at[d], self.equal[d] = state, self.backup_equal[d]
            self.oracle.any_base = True
            self.freed_by_restore(d)
            return None
        # only the app's folder: the person's own change, made on top of what was there
        now = self.oracle.at.get(d, 0)
        content = {**self.oracle.nodes[state].content, "config/glib-2.0/settings/keyfile": f"#{n}"}
        self.adapter.write(d, self.adapter.read(d) or {}, {r: v for r, v in content.items()})
        self.oracle.at[d] = self.oracle.add(content, {now, state}, d, f"{d}, backup {n}")
        self.uses.append((self.now, d, self.boot[d], self.oracle.at[d], self.near(d)))
        self.adapter.used(d)
        return None

    def freed_by_restore(self, d: str) -> None:
        """Versions kept only on this device and gone with the files the backup replaced."""
        there = self.oracle.covered([c for _w, c in self.present()], gone=False)
        for node in self.oracle.nodes[1:]:
            if not node.free and node.number not in there and d in node.been:
                node.free = "backup"

    def versions(self, d: str, what: str, which: int = 0, fault: str = "", at: int = 0, other: str = ""):
        if d in self.old or d in self.dirty or d in self.bad or d in self.offline:
            return False
        listed = self.adapter.versions(d)
        self.adapter.fault = fault, at
        if what == "seen":
            for ident, content, _seen in listed:
                self.seen_at.setdefault(ident, (self.now, content))
                self.adapter.seen(d, ident)
            return None
        if not listed or d in self.offline:
            return False
        ident, content, _seen = listed[which % len(listed)]
        if what == "drop":
            self.adapter.drop(d, ident)
            self.free(content, "deleted by the person")
            self.may_go |= set(content.values())
            return None
        if d in self.open:                      # refused in words, and nothing is touched under the app
            before = self.adapter.read(d)
            done = self.adapter.pick(d, ident)
            if done != "refused" or self.adapter.read(d) != before:
                raise Fault("open", f"{where_of(what, d)} while the app runs: {done}")
            return None
        self.strict, self.picked = False, True
        if fault == "race":
            if other in self.lost | self.offline | self.old | set(self.bad) | self.dirty or other == d:
                self.adapter.fault = "", 0
            else:
                self.meanwhile = lambda: (self.adapter.drop(other, ident), self.free(content, "deleted by the person"), self.may_go.update(content.values()))
        before, given = self.adapter.read(d), content
        replaced = [c for c in [before, *self.adapter.account()[:1]] if c]
        content = self.with_the_rest(d, ident, content)
        stays = self.staying(d, ident, content)
        for made in (content, {**content, **stays}) if content != given or stays else ():      # what may be found, also after a stop
            if self.oracle.by.get(key(made)) is None:
                number = self.oracle.add(made, {self.oracle.at.get(d, 0), self.oracle.known(given) or 0}, d, f"{d} chose version {ident[:8]}")
                self.oracle.nodes[number].been.clear()
                self.oracle.nodes[number].free = "only a choice yet"
        done = self.adapter.pick(d, ident)
        self.count[f"pick {done}"] += 1
        if done == "refused":                   # the version was deleted meanwhile, or its database is elsewhere
            if self.adapter.read(d) != before:
                raise Fault("pick", f"Use This Version on {d} was refused and changed the folder\n      {show(self.adapter.read(d))}")
            return None
        if done in ("killed", "failed"):
            self.oracle.any_base = True
            self.stopped[d] = content, {v for v in (before or {}).values() if is_large(v)}
            return None
        for each, body, seen in self.adapter.versions(d):
            if seen:                            # what the person replaced by their own choice has no notice to wait for
                self.seen_at.setdefault(each, (self.now, body))
        for one in replaced:                    # 45 l: listed once its device syncs, seen at the choice
            self.undo.setdefault(key(one), self.now)
        self.joined.add(d)                      # with the state the person chose
        self.compare(d)
        if done and self.adapter.read(d) is not None:
            turned, seen, before = before, self.adapter.read(d), self.oracle.at.get(d, 0)
            self.oracle.any_base = True
            for rel, now in stays.items():
                here, theirs = seen.get(rel) or self.adapter.named(d).get(rel), content[rel]
                if here == now:
                    content = {**content, rel: now}
                    self.count["not held, stays"] += 1
                elif here != theirs or not any(theirs in self.adapter.large(e) for e in self.devices):
                    if "not-held" not in ACCEPT:
                        raise Fault("not-held", f"Use This Version on {d}: the version knows of {rel} and its device never had it ({theirs}, on no device), "
                                                f"so {now} stays, but the state is\n      {show(seen)}, with {rel} = {here}")
                else:
                    self.count["not held, but the version's own is there"] += 1
            if (number := self.oracle.by.get(key(content))) is not None and self.oracle.nodes[number].free == "only a choice yet":
                self.oracle.nodes[number].free = ""
            if not self.oracle.matches(content, seen):
                raise Fault("pick", f"Use This Version on {d} gave\n      {show(seen)}\n      not {show(content)}")
            # 40b: a large file the version names and no device holds stays named as wanted: the device is at the chosen
            # state, not at one of those its folder alone also matches (largemerges 121: at the one before, so a mix after)
            if (content != given or self.adapter.named(d)) and (number := self.oracle.by.get(key(content))) is not None:
                self.oracle.at[d] = number
                self.oracle.nodes[number].been.add(d)
            else:
                self.oracle.found(d, seen, "Use This Version")
            self.turned = [row for row in self.turned if row[0] != given] + ([(turned, self.oracle.at[d])] if turned and turned != given and not fault else [])
            for other_one in {before, self.oracle.account} - {self.oracle.at[d]}:       # what it takes the place of, here and there
                self.oracle.after.setdefault(self.oracle.at[d], set()).add(other_one)

    def names_files(self, content: Content) -> bool:
        """40: whether a version says anything about the folder: it names files, or that the person deleted the last one."""
        if getattr(self.adapter, "dconf", None) is None or set(content) - {SETTINGS}:
            return True
        todo, seen = [self.oracle.known(content)], set()
        while todo:                             # back through the states without files, to the person's deletion if there was one
            at = todo.pop()
            if at is None or at in seen or set(self.oracle.nodes[at].content) - {SETTINGS}:
                continue
            if self.oracle.nodes[at].how.endswith(", cleared"):
                return True
            seen.add(at)
            todo += self.oracle.nodes[at].parents
        return False

    def with_the_rest(self, d: str, ident: str, content: Content) -> Content:
        """40: a version without files that the person didn't empty decides about the settings only; the files stay as they are."""
        if self.names_files(content):
            return content
        self.count["a version with settings only"] += 1
        # 40, 45 m: a folder that names no files (none ever, not emptied by the person) says nothing about them, like a missing
        # one: the files stay as the account has them (settings 176: a settings-only choice took the account's files away)
        here = self.oracle.content(d)
        here = here if self.adapter.read(d) and self.names_files(here) else next(iter(self.adapter.account()), {})
        return {**{rel: value for rel, value in here.items() if rel != SETTINGS}, **content}

    def staying(self, d: str, ident: str, content: Content) -> Content:
        """40a: the large files in use under a name the version knows, though the device that made it never had the one it names."""
        maker = self.adapter.kept(d).get(ident, ("",))[0]
        here = self.oracle.content(d)
        return {rel: here[rel] for rel, value in content.items() if is_large(value) and maker in self.had and value not in self.had[maker]
                and is_large(here.get(rel, "")) and here[rel] != value}

    def free(self, content: Content, why: str, ident: str = "") -> None:
        """This state, and those it was made from, unless they are somewhere else."""
        there = self.oracle.covered([c for w, c in self.present() if c != content and (not ident or f"version {str(ident)[:8]}" not in w)])
        for node in self.oracle.nodes[1:]:
            if self.oracle.matches(node.content, content):
                for number in self.oracle.ancestors(node.number) - (there if why.startswith("90") else set()) | {node.number}:
                    self.oracle.nodes[number].free = why

    # -- what must be true
    def present(self) -> list[tuple[str, Content]]:
        out = [("account", c) for c in self.adapter.account()]
        for d in self.devices:
            if d in self.lost:
                continue
            if d in self.bad:
                out.append((f"{d} (folder away)", self.oracle.content(d)))
            elif (content := self.adapter.read(d)) is not None:
                out.append((d, content))
            for ident, content, _seen in self.adapter.versions(d):
                out.append((f"{d}, version {str(ident)[:8]}", content))
        return out

    def check(self, where: str) -> None:
        for content in self.adapter.account():
            self.known(content, f"{where}: the account")
        for content in self.adapter.account()[:1]:
            self.oracle.sent(content)
        for d in self.devices:
            if d in self.bad or d in self.lost and d not in self.dirty:
                continue
            content = self.adapter.read(d)
            if content is None:
                if d in self.dirty or not self.oracle.at.get(d):
                    self.count["no folder after a kill"] += d in self.dirty
                    continue
                raise Fault("gone", f"{where}: {d}'s folder is gone")
            if d in self.old:
                if content != self.oracle.content(d):
                    if not content and not self.h.get("cleared"):
                        raise Fault("older-emptied", f"{where}: {d}, with an older Luma, lost\n      {show(self.oracle.content(d))}")
                    if self.oracle.known(content) is None and (made := self.oracle.combination(content)) is not None:
                        self.oracle.at[d] = self.oracle.made(made, d)       # even the older one's mix can be an allowed one
                        continue
                    self.oracle.at[d] = self.oracle.add(content, {self.oracle.at.get(d, 0)}, d, f"{d}, older Luma")
                    self.oracle.nodes[self.oracle.at[d]].free = "older Luma"
                continue
            if wrong := torn(content) if not self.h["old"] else "":
                raise Fault("torn", f"{where}: on {d} {wrong}\n      {show(content)}")
            taking, had = self.stopped.pop(d, (None, set()))
            self.halfway.discard(d)
            if self.oracle.known(content) is None and self.between_settings(d, content, taking):
                self.halfway.add(d)             # until it starts again: after its next whole pass this is a mix like any other
                self.count["stopped between folder and settings"] += 1
                self.stopped[d] = taking, had
                continue
            self.oracle.found(d, content, where, d in self.synced, taking, had - set(content.values()))
        for d in self.synced - set(self.bad):
            if d in self.old:
                self.old_place = self.oracle.at.get(d, 0)
            elif self.old_place:
                self.oracle.old_places.add(self.old_place)
        for d in self.synced & {d for d in self.devices if d not in self.old and d not in self.bad}:
            here = "data/disc.iso" in self.oracle.content(d) and "data/disc.iso" not in (self.adapter.read(d) or {})
            self.elsewhere = self.elsewhere | {d} if here else self.elsewhere - {d}
        if self.calm is not None:
            self.calm |= {d for d in self.synced if d not in self.open and d not in self.offline}
            live = {d for d in self.devices if d not in self.lost}
            if self.calm >= live and len({self.oracle.at.get(d, 0) for d in live} | {self.oracle.account}) == 1:
                self.strict, self.calm, self.off = self.strict_then and not self.picked, None, False
                self.uses.clear()
                self.count["dates right again"] += 1
        self.expire()
        if self.dirty - self.lost:
            self.swept()
            return
        present = self.present()
        for holder, content in present:
            self.known(content, f"{where}: {holder}")
            if not self.h["old"] and (wrong := torn(content)):
                raise Fault("torn", f"{where}: {holder}: {wrong}\n      {show(content)}")
        there = {v for d in self.devices if d not in self.bad for v in self.adapter.large(d)}
        for holder, content in present:
            if missing := {v for v in content.values() if is_large(v)} - there - self.oracle.gone:
                if not self.bad and not self.ever_lost and not self.h["old"]:
                    raise Fault("large-gone", f"{where}: {holder} names {sorted(missing)}, and no device has it\n      {show(content)}")
        self.oracle.safe(present, self.lost, set(self.h["old"]), where)
        self.kept_all(present, where)
        self.only_copies(present, there, where)
        if self.h["profile"] in OFFERS:
            for d in sorted(self.synced):
                self.check_offers(d, where)

    def kept_all(self, present, where: str) -> None:
        """45 e, for every kind of file, every place and every size: every content the account ever held is in some device's folder,
        in the account's state or in a version, until the sweep of 45 d takes it by its age (every automatic version of the last
        72 hours, then the newest of each day for 30 days), or a person deletes the version, or its notice was seen 90 days ago,
        or only the Hub had it and the Hub was put back. Of 45 d the judge checks the 72 hours, and that a newer one stays."""
        account = {v for content in self.adapter.account() for v in content.values()}
        self.held |= account
        self.may_go -= account
        self.swept()
        there = {v for _w, content in present for v in content.values()}
        if missing := self.held - there - self.may_go:
            raise Fault("not-kept", f"{where}: the account held {sorted(missing)}, which is in no folder, not in the account and in no version\n" +
                        "\n".join(f"      {w}: {show(c)}" for w, c in present))

    def swept(self) -> None:
        """45 d: the automatic versions listed, and those the sweep took by their age. After every step, also while a device is
        in the middle of a sync: one kept and swept meanwhile is known (power 9)."""
        listed = {ident: content for d in self.devices if d not in self.lost and d not in self.old for ident, content, _seen in self.adapter.versions(d)}
        autos = self.adapter.automatic()
        for ident in autos & set(listed):
            self.autos.setdefault(ident, (self.now, listed[ident]))
        gone = {ident: self.autos.pop(ident) for ident in list(self.autos) if ident not in listed}
        for at, content in gone.values():
            # the newest of each day by the device's clock, which the judge doesn't know: one kept later is still there
            if self.now - at > 72 * HOUR and (self.now - at > 30 * DAY or any(other_at > at for other_at, _c in self.autos.values())):
                self.may_go |= set(content.values())

    def only_copies(self, present, there: set[str], where: str) -> None:
        """31c: the only copy of a large file goes by the person's Delete alone, and it can be reached as long as it is there."""
        if self.bad or self.ever_lost or self.h["old"] or "restore" in {s[0] for s in self.h["steps"]}:
            return
        named = {v for _w, content in present for v in content.values()}
        for value in sorted(self.large_made - self.oracle.gone):
            if value not in there:
                raise Fault("only-copy", f"{where}: {value} is on no device any more, and nobody deleted it")
            if value not in named:
                raise Fault("only-copy", f"{where}: {value} is still on a device, in no folder and in no version")

    def known(self, content: Content, where: str) -> None:
        if self.oracle.known(content) is None and (self.h["old"] or not self.oracle.witness(content)):
            if not self.h["old"]:
                raise Fault("mix", f"{where} has a state no device ever made\n      {show(content)}")

    def expire(self) -> None:
        """Decision 11: the newest version of each device never goes by time."""
        live = [d for d in self.devices if d not in self.lost and d not in self.old]
        autos = self.adapter.automatic()
        listed = {i: row for d in live for i, row in self.adapter.kept(d).items() if i not in autos}
        self.decides |= {i for d in live for i, content, _seen in self.adapter.versions(d) if i not in self.decides and self.names_files(content)}
        for d in live if self.undo else ():     # 45 l: the state Use This Version replaced was seen at the choice, wherever it is listed
            for ident, content, seen in self.adapter.versions(d):
                if seen and ident not in self.seen_at and ident not in autos and ident not in self.kept_at and key(content) in self.undo:
                    self.seen_at[ident] = self.undo[key(content)], content      # once: kept again, its dates start again (29)
        for ident, row in listed.items():               # kept again: its dates start again (29), and it is its device's newest
            if self.kept_at.get(ident) != row[1]:
                if ident in self.kept_at:
                    self.seen_at.pop(ident, None)
                self.superseded.discard(ident)
                self.order[ident] = self.now, row[1]    # no clock decides (24), so what is newest is what was kept last, by the judge's
            self.kept_at[ident] = row[1]
        self.newest |= {ident: (row[0], self.order[ident]) for ident, row in listed.items()}
        for ident, (device, at) in self.newest.items():
            if any(other != ident and row[0] == device and self.order[other] > at and (other in self.decides or ident not in self.decides) for other, row in listed.items()):
                self.superseded.add(ident)
        for ident, (at, content) in list(self.seen_at.items()):
            if self.now - at > 89 * DAY and (ident in self.superseded or "newest-goes" in ACCEPT):
                self.free(content, "90 days after its notice was seen", ident)
                self.may_go |= set(content.values())
                if self.now - at > 120 * DAY and not self.dirty:
                    del self.seen_at[ident]

    def finish(self) -> None:
        """Everyone but the lost devices comes online, closes the app and syncs: they end on one state, and then nothing moves."""
        here = [d for d in self.devices if d not in self.lost]
        for d in here:
            self.good(d)
            self.offline.discard(d)
            if d in self.open:
                self.open.discard(d)
                self.adapter.opened(d, False)
        new, rounds = [d for d in here if d not in self.old], []
        for number in range(8):
            for d in here:
                self.now += HOUR
                self.synced.clear()
                where = f"at the end, round {number + 1}, {d} syncs"
                self.sync(d, where)
                self.check(where)
            rounds.append(key({d: self.adapter.read(d) for d in here}) + str(self.adapter.size()))
            if len(rounds) > 2 and len(set(rounds[-3:])) == 1:
                break
        else:
            raise Fault("never-settles", "the devices never come to rest:\n      " + "\n      ".join(
                f"{d}: {show(self.adapter.read(d))}" for d in here) + f"\n      size {self.adapter.size()}")
        if self.dirty & set(here):
            raise Fault("stuck", f"{sorted(self.dirty & set(here))} never sync again after a kill")
        for d in here:
            if self.adapter.own(d) == "gone":
                raise Fault("own-files", f"{d}'s files that never sync never came back")
        for d in new:
            status, reason = self.adapter.status(d)
            if status not in ("", "synced") and reason != "large-files" and not (self.count["fat"] and reason == "large-database"):
                raise Fault("not-synced", f"at the end {d} says {status}, {reason or 'without a reason'}")
        if self.count["fat"]:
            return                          # a database over the limit: the others keep what they have
        states = {d: {r: v for r, v in (self.adapter.read(d) or {}).items() if not is_large(v)} for d in new}
        if len({key(c) for c in states.values()}) > 1:
            raise Fault("apart", "the devices that are there don't end on one state:\n      " + "\n      ".join(f"{d}: {show(c)}" for d, c in states.items()))
        versions = {str(i) for d in new for i, _c, _s in self.adapter.versions(d)}
        if len(versions) > len(self.oracle.nodes):
            raise Fault("grows", f"{len(versions)} versions of {len(self.oracle.nodes)} states")
        self.last_used(new)
        self.sent_again(new)

    def sent_again(self, new: list[str]) -> None:
        """Decision 23: the state a Hub lost when it was put back comes from the device that has it, unless someone worked on since."""
        if not self.hub_lost or not new or len(self.uses) > self.hub_lost[1] or self.ever_lost or any(s[0] in ("pick", "reinstall") for s in self.h["steps"]):
            return
        final, before = self.oracle.at.get(new[0], 0), self.hub_lost[0]
        if not self.oracle.from_(final, before) and not self.oracle.holds(final, before):
            raise Fault("taken-back", f"the Hub went back, nobody changed anything, and the devices end on\n      {show(self.oracle.nodes[final].content)}\n"
                                      f"      and not on {show(self.oracle.nodes[before].content)}")

    def last_used(self, new: list[str]) -> None:
        if not self.strict or not self.uses or not new or self.h["old"] or self.ever_lost or \
                any((d, boot) not in self.contact for _at, d, boot, _n, _near in self.uses):
            return
        final, (at, d, boot, number, near) = self.oracle.at.get(new[0], 0), self.uses[-1]

        def off(when: int, device: str, run: int, near: int) -> int:
            """A start that ended without a contact after the use: a sleep its clock missed can't be ruled out, so the use
            may have been as late as the device's next contact."""
            later = min((at for at in self.contacts if at[0] == device and at[1] >= when), default=(device, self.now))[1] - when
            return near + int(later * 1e-3) if self.contact[device, run] >= when else later         # a short one hides in the drift
        if any(other != d and before + off(before, other, b, o) >= at - off(at, d, boot, near) for before, other, b, _n, o in self.uses):
            return                          # the bounds touch
        mine = self.oracle.nodes[number].content        # the same content made on two devices is one state, two emptied folders too
        same = [n.number for n in self.oracle.nodes[1:] if n.content == mine and
                (n.number == number or number in self.unchanged or not self.oracle.from_(number, n.number))]
        if not any(self.oracle.from_(final, n) for n in same) and not self.oracle.holds(final, number):
            raise Fault("not-last-used", f"{d} was used last, but the devices end on\n      {show(self.oracle.nodes[final].content)}\n"
                                         f"      and not on {show(self.oracle.nodes[number].content)}")


def where_of(what: str, d: str) -> str:
    return told([what, d])


# ================================================================ an ideal account in memory

class Killed(BaseException):
    """kill -9, or the power goes."""


class Ideal:
    """The smallest account and device that follow a rule: what decide() says is done in one go, or not at all."""
    KINDS = ("docs",)

    def __init__(self, rule) -> None:
        self.rule = rule

    def start(self, world: World) -> None:
        self.w, self.head, self.kept_, self.next, self.line = world, None, {}, 0, {}
        self.dev = {d: dict(folder=None, base=None, used=None, synced_use=None, backup=None, ident=0, based=0, sending="", store=set()) for d in world.devices}

    def opened(self, d, is_open) -> None: ...
    def restart(self, d) -> None: ...
    def vacuum(self, d): return False
    def update(self, d) -> None: ...
    def own(self, d): return ""
    def status(self, d): return "", ""
    def other(self, d): return None
    def kept(self, _d): return {i: (v["device"], v["at"]) for i, v in self.kept_.items()}
    def automatic(self): return {i for i, v in self.kept_.items() if v.get("auto")}

    def used(self, d) -> None:
        self.dev[d]["used"] = (self.w.now, d, self.w.boot[d])

    def write(self, d, before, after) -> None:
        self.dev[d]["folder"] = {r: v for r, v in after.items() if not (is_large(v) and before.get(r) == v and r not in (self.dev[d]["folder"] or {}))}
        self.dev[d]["missing"] = {r: v for r, v in (self.dev[d].get("missing") or {}).items() if after.get(r) == v}

    def read(self, d):
        return None if self.dev[d]["folder"] is None else dict(self.dev[d]["folder"])

    def account(self):
        return [self.head["content"]] if self.head else []

    def versions(self, _d):
        return [(i, v["content"], v["seen"]) for i, v in self.kept_.items()]

    def size(self):
        return (self.head["id"] if self.head else 0, len(self.kept_))

    def bad(self, d, how) -> None:
        self.dev[d]["aside"], self.dev[d]["folder"] = (self.dev[d]["folder"], self.dev[d]["ident"], self.dev[d].pop("missing", {})), None if how != "unreadable" else "unreadable"
        if how != "unreadable":         # another folder, or none, where this one was
            self.dev[d]["ident"] = self.w.now

    def good(self, d, _how) -> None:
        self.dev[d]["folder"], self.dev[d]["ident"], self.dev[d]["missing"] = self.dev[d].pop("aside")

    def backup(self, d) -> None:
        self.dev[d]["backup"] = copy.deepcopy({k: v for k, v in self.dev[d].items() if k != "backup"})

    def restore(self, d, what) -> None:
        saved = self.dev[d]["backup"]
        if what == "all":
            self.dev[d] = {**copy.deepcopy(saved), "backup": saved}

    def unneeded(self) -> int:
        return 0

    def seen(self, _d, ident) -> None:
        self.kept_[ident]["seen"] = self.kept_[ident]["seen"] or self.w.now

    def drop(self, _d, ident) -> None:
        del self.kept_[ident]

    def pick(self, d, ident):
        if d in self.w.open:
            return "refused"
        content = self.kept_[ident]["content"]
        content = {**content, **self.w.staying(d, ident, content)}
        if self.read(d) is not None:
            self.keep(self.virtual(d), d)
        self.put(d, content)
        self.used(d)
        return True

    def put(self, d, content: Content) -> None:
        """The state, whole: a large file of its own that isn't in it goes with the version that has it, and comes back with it."""
        me = self.dev[d]
        me["store"] |= {v for v in (me["folder"] or {}).values() if is_large(v)}
        me["folder"] = {r: v for r, v in content.items() if not is_large(v) or v in me["store"]}
        me["missing"] = {r: v for r, v in content.items() if r not in me["folder"]}
        me["store"] -= set(me["folder"].values())

    def large(self, d):
        return self.dev[d]["store"] | {v for v in (self.read(d) or {}).values() if is_large(v)}

    def keep(self, content: Content, d: str, auto: bool = False) -> None:
        if content and not any(v["content"] == content for v in self.kept_.values()):
            self.next += 1
            self.kept_[f"v{self.next}"] = {"content": content, "seen": self.w.now if auto else 0, "device": d, "at": self.w.now, "auto": auto}

    def virtual(self, d) -> Content:
        me = self.dev[d]
        return {**{r: v for r, v in (me.get("missing") or {}).items() if r not in (me["folder"] or {})}, **(me["folder"] or {})}

    def named(self, d) -> Content:
        """The large files its state names and it hasn't."""
        return {r: v for r, v in self.virtual(d).items() if r not in (self.read(d) or {})}

    def when(self, used):
        """What the other devices can know about a use: its time, if its device was in touch with the server in the same run."""
        return used[0] if used and (used[1], used[2]) in self.w.contact else None

    def sync(self, d, fault, at, other) -> str:
        w, me = self.w, self.dev[d]
        if d in w.offline or me["folder"] == "unreadable":
            return "offline"
        left = [at % 5 if fault == "crash" else -1]

        def op() -> None:
            if left[0] == 0:
                raise Killed
            left[0] -= 1
        for ident in [i for i, v in self.kept_.items() if v["seen"] and w.now - v["seen"] > 90 * DAY and
                      any(o["device"] == v["device"] and o["at"] >= v["at"] and o is not v for o in self.kept_.values())]:
            del self.kept_[ident]
        try:
            for _try in range(4):
                if self.once(d, op, lambda first=_try: fault == "race" and not first and self.w.between(other)):
                    break
        except Killed:
            return "killed"
        return "ok"

    def once(self, d, op, race) -> bool:
        w, me, head = self.w, self.dev[d], self.head
        if me["sending"] in self.line:          # it was sent, only the answer was lost; another may have come after it since
            me["base"], me["synced_use"] = self.line[me["sending"]], self.line[me["sending"]]["used"]
        me["sending"] = ""
        if me["folder"] and me["ident"] != me["based"]:      # another folder than the one synced: nothing is known about it
            me["base"], me["synced_use"] = None, None
        base = me["base"]
        local, remote = self.virtual(d) if me["folder"] is not None else {}, head["content"] if head else {}
        if not head and not local:
            return True
        here, there = me["used"] if me["used"] != me["synced_use"] else None, head["used"] if head and (not base or head["used"] != base["used"]) else None
        act, kept, sides = self.rule(base, local, head, d in w.open, here, there, self, d)
        fat = DB in remote and "fat" in rows_of(remote) and head["device"] != d
        if fat and act in ("TAKE", "COMBINE"):
            return True
        if act in ("HOLD", "NOTHING"):
            if act == "NOTHING" and head and local == remote:
                me["base"], me["synced_use"], me["based"] = head, me["used"], me["ident"]
            return True
        if act == "SEND" and d in w.open:
            return True                             # a folder in use isn't read
        op()
        if kept:
            self.keep(local if kept == "local" else remote, d if kept == "local" else head["device"])
        op()
        race()
        if self.head is not head:
            return False
        content = remote if act == "TAKE" else local
        if act == "COMBINE":                    # here first, then it is this device's change to what it was combined with
            self.put(d, sides)
            me["base"], me["based"] = head, me["ident"]
            return False
        if act != "TAKE":
            if head and set(head["content"].values()) - set(content.values()):
                self.keep(head["content"], head["device"], auto=True)      # 45 a
            self.next += 1
            before = [u for u in (me["used"], base and base["used"]) if u]
            self.head = {"id": f"s{self.next}", "content": dict(content), "parent": head["id"] if head else "", "device": d,
                         "used": max(before, default=None)}
            self.line[self.head["id"]] = self.head
            me["sending"] = self.head["id"]         # noted before it goes out
        op()
        if act != "SEND":
            self.put(d, content)
        elif me["folder"] is not None:
            op()
        me["base"], me["synced_use"], me["based"] = self.head, me["used"], me["ident"]     # with the swap, or found by the next start
        return True


def by_design(base, local, head, is_open, here, there, ideal, d):
    """The design's table, first allowed answer."""
    remote = head["content"] if head else {}
    old = base["content"] if base else None
    a, b = ideal.when(here), ideal.when(there)
    used = None if a is None or b is None else (a > b) - (a < b)
    options = allowed(old, local, remote, app_open=is_open, used=used, local_used=bool(here), remote_used=bool(there))
    act, kept = sorted(options)[0]
    sides = next((c for c, loser in combined(old or {}, local, remote) if kept == {"one": "local", "two": "remote", "": ""}[loser]), None) \
        if act == "COMBINE" else None
    return act, kept, sides


def by_decide(base, local, head, is_open, here, there, ideal, d):
    """luma_connect_sync.appstate.decide(), held against the table as well."""
    from luma_connect_sync import appstate
    try:
        from luma_connect_sync.appuse import Use
    except ImportError:
        from luma_connect_sync.appuse_standin import Use
    import hashlib

    def entry(rel, value):
        kind = "db" if is_db(rel) else "settings" if rel.endswith("keyfile") else "file"
        return appstate.Entry(hashlib.sha256(value.encode()).hexdigest(), len(value), 0o600, kind)

    def state(content, ident, parent, device, used):
        use = Use(used[1], ideal.when(used), ideal.when(used) is not None) if used else None
        return appstate.State(ident, parent, device, use, {r: entry(r, v) for r, v in content.items()},
                              {r: "large" for r, v in content.items() if is_large(v) and device != d})
    remote = head["content"] if head else {}
    ident = lambda c: hashlib.sha256(key(c).encode()).hexdigest() if c else ""      # noqa: E731
    old = base["content"] if base else None
    me = ideal.dev[d]
    said = appstate.decide(state(old, ident(old), "", base["device"], base["used"]) if base else None,
                           state(local, ident(local), ident(old) if old else "", d, here or (base and base["used"])),
                           state(remote, ident(remote), "", head["device"] if head else "", head["used"] if head else None), app_open=is_open)
    act, kept = said.act.name, said.keep
    a, b = ideal.when(here), ideal.when(there)
    used = None if a is None or b is None else (a > b) - (a < b)
    options = allowed(old, local, remote, app_open=is_open, used=used, local_used=bool(here), remote_used=bool(there))
    if said.reason in ACCEPT and (act, kept) not in options:
        ideal.w.strict = False
    elif (act, kept) not in options and not any(is_large(v) for c in (old or {}, local, remote) for v in c.values()):
        raise Fault("decide", f"decide() says {act}, keeps {kept or 'nothing'} ({said.reason}); the design allows {sorted(options)}\n      base   {show(old)}\n"
                              f"      local  {show(local)}  used {here and a}\n      remote {show(remote)}  used {there and b}  open={is_open}")
    sides = None
    if act == "COMBINE":
        sides = {}
        for rel in {*local, *remote}:
            side = said.combined.get(rel)
            source = local if side == "local" else remote if side == "remote" else None
            if source is not None and rel in source:
                sides[rel] = source[rel]
        if not any(sides == c for c, _l in combined(old or {}, local, remote)):
            raise Fault("decide", f"decide() combines to {show(sides)}\n      base {show(old)}\n      local {show(local)}\n      remote {show(remote)}")
    return act, kept, sides


# ================================================================ running and shrinking

def adapter(name: str):
    if name in ("rule", "decide"):
        return Ideal(by_design if name == "rule" else by_decide)
    import app_state_files
    return app_state_files.Files(name)


def trial(history: dict, name: str, count: Counter | None = None) -> Fault | None:
    made = adapter(name)
    try:
        world = World(history, made)
        world.run()
    except Fault as fault:
        return fault
    except Exception as error:      # the code under test, or the harness: either way it is to be looked at, and the run goes on
        import traceback
        at = traceback.extract_tb(error.__traceback__)[-1]
        return Fault(f"exception-{type(error).__name__}", f"{error} at {Path(at.filename).name}:{at.lineno}")
    finally:
        if count is not None and "world" in locals():
            count.update(world.count)
        getattr(made, "close", lambda: None)()
    return None


def shrink(history: dict, name: str, fault: Fault, seconds: float = 90) -> tuple[dict, Fault]:
    """The fewest steps and devices that still show a fault of the same kind."""
    end = time.time() + seconds

    def bad(candidate: dict) -> Fault | None:
        found = trial(candidate, name)
        return found if found and found.kind == fault.kind else None
    size = max(1, len(history["steps"]) // 2)
    while time.time() < end:
        at, shorter = 0, False
        while at < len(history["steps"]) and time.time() < end:
            steps = history["steps"][:at] + history["steps"][at + size:]
            if found := bad(candidate := {**history, "steps": steps}):
                history, fault, shorter = candidate, found, True
            else:
                at += size
        if not shorter and size == 1:
            break
        size = max(1, size // 2) if not shorter or size > 1 else 1
    for d in history["devices"][2:]:
        if not any(d in step for step in history["steps"]):
            candidate = {**history, "devices": [x for x in history["devices"] if x != d], "old": [x for x in history["old"] if x != d]}
            if found := bad(candidate):
                history, fault = candidate, found
    return history, fault


def report(history: dict, fault: Fault) -> str:
    lines = [f"seed {history['seed']} profile={history['profile']} app={history['app']} devices={', '.join(history['devices'])}" +
             (f" older Luma on {', '.join(history['old'])}" if history["old"] else "")]
    lines += [f"   {i + 1}. {told(step)}" for i, step in enumerate(history["steps"])]
    return "\n".join([*lines, f"   => {fault}"])


def run(name: str, seeds, profile: str, *, keep: bool = False, kinds: set[str] = frozenset(), out: Path | None = None, most: int = 5) -> Counter:
    """Counts; the first ``most`` faults of each kind are shown, shrunk."""
    total = Counter()
    for seed in seeds:
        history = generate(seed, profile)
        fault = trial(history, name, total)
        total["histories"] += 1
        if not fault:
            continue
        if kinds and fault.kind not in kinds:
            total[f"({fault.kind} not asked for)"] += 1
            continue
        total["faults"] += 1
        total[f"fault {fault.kind}"] += 1
        if total[f"fault {fault.kind}"] > most:
            print(f"seed {seed} profile={profile} {fault.kind}", flush=True)
            continue
        if not keep:
            history, fault = shrink(history, name, fault)
        print(report(history, fault), flush=True)
        if out:
            (out / f"{name}-{profile}-{seed}.json").write_text(json.dumps(history))
    return +total


def main() -> int:
    name, first, *rest = sys.argv[1:]
    if first == "replay":
        history = json.loads(Path(rest[0]).read_text())
        ACCEPT.update(a[7:] for a in rest[1:] if a.startswith("accept="))
        fault = trial(history, name)
        print(report(history, fault) if fault else "no fault")
        return bool(fault)
    last, *rest = rest
    options = dict(o.split("=", 1) for o in rest if "=" in o)
    ACCEPT.update(options.get("accept", "").split(","))
    bad = 0
    for profile in options["profile"].split(",") if "profile" in options else [p for p in PROFILES if p not in FILES or name == "new"]:
        started = time.time()
        total = run(name, range(int(first), int(last)), profile, keep="keep" in rest, kinds=set(filter(None, options.get("kinds", "").split(","))),
                    out=Path(options["out"]) if "out" in options else None, most=int(options.get("most", 5)))
        bad += total["faults"]
        print(f"{name} {profile}: {dict(sorted(total.items()))} in {time.time() - started:.0f} s", flush=True)
    return bool(bad)


if __name__ == "__main__":
    import logging
    logging.disable(logging.CRITICAL)
    sys.exit(main())
