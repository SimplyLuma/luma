# SPDX-License-Identifier: Apache-2.0
"""What app data sync may do, written from the design alone: one folder is one state, never a mix.

Nothing here imports the code under test. A folder is a plain mapping: path -> content. A database's content is its rows
(``db:{...}``), a large file's is a token (``L...``). ``Oracle`` knows every state a device made and which came from which:

* every folder is a state some device made, or a combination the design allows (``combined``);
* every state a person had in front of them, or one made from it, is in a folder, in the account or among the versions;
* a database belongs to the files beside it (``torn``)."""
from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field

DB, SETTINGS = "data/library.db", "config/glib-2.0/settings/keyfile"
Content = dict[str, str]


class Fault(AssertionError):
    """The design is broken. ``kind`` is one stable word, so that a shorter history can be told to show the same."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(f"{kind}: {text}")
        self.kind = kind


# ---------------------------------------------------------------- made-up apps

def is_db(rel: str) -> bool:
    return rel.endswith(".db")


def is_large(value: str) -> bool:
    return value.startswith("L")


def rows_of(content: Content) -> dict:
    return json.loads(content[DB][3:]) if DB in content else {"rows": {}, "seq": 0, "starts": 0}


def as_db(value: dict) -> str:
    return "db:" + json.dumps(value, sort_keys=True)


def save_name(number: str | int) -> str:
    return f"data/saves/{int(number):04}.sav"


def edit(content: Content, what: str, name: int, n: int) -> Content:
    """The folder after the app or its person did ``what``; ``n`` is this edit's own number, so no two are alike."""
    out, value = dict(content), f"#{n}"
    if what == "doc":
        out[f"data/doc{name}.txt"] = value
    elif what == "del-doc" and f"data/doc{name}.txt" in out:
        del out[f"data/doc{name}.txt"]
        out[f"data/trash{n}.txt"] = value       # so that no two states are alike
    elif what == "set":
        out[SETTINGS] = value
    elif what == "big":
        out["data/disc.iso"] = f"L{n}"
    elif what == "del-big" and "data/disc.iso" in out:
        del out["data/disc.iso"]
        out[f"data/trash{n}.txt"] = value
    elif what == "clear":                       # the person deletes everything inside the app, one by one
        out = {}
    elif what == "first":                       # the app is opened for the first time: an empty library, nothing else
        if DB not in out:
            out[DB] = as_db({**rows_of({}), "starts": n})
    elif what in ("add", "play", "drop", "start"):
        db = rows_of(content)
        ids = sorted(db["rows"], key=int)
        if what == "start":             # nearly every app writes to its database at each start
            db["starts"] = n
        elif what == "add" or not ids:
            db["seq"] += 1
            db["rows"][str(db["seq"])] = [f"game{n}", n]
            out[save_name(db["seq"])] = f"game{n}/{n}"
        else:
            at = ids[name % len(ids)]
            if what == "drop":
                del db["rows"][at]
                out.pop(save_name(at), None)
            else:
                db["rows"][at][1] = n
                out[save_name(at)] = f"{db['rows'][at][0]}/{n}"
        out[DB] = as_db(db)
    return out


def together(mine: Content, other: Content, n: int) -> Content:
    """What an app that can merge makes of both: every document and every game with its save, under numbers of its own."""
    out, taken = dict(mine), 0
    for rel, value in sorted(other.items()):
        if rel.startswith("data/doc") and mine.get(rel) != value:
            taken += 1
            out[rel if rel not in mine else f"data/trash{n}-{taken}.txt"] = value
    theirs = rows_of(other)["rows"]
    db = rows_of(mine)
    known = {name for name, _played in db["rows"].values()}
    for _number, (name, played) in sorted(theirs.items(), key=lambda row: int(row[0])):
        if name not in known:
            db["seq"] += 1
            db["rows"][str(db["seq"])] = [name, played]
            out[save_name(db["seq"])] = f"{name}/{played}"
    if len(db["rows"]) > len(known):
        db["starts"] = n
        out[DB] = as_db(db)
    return out


def torn(content: Content) -> str:
    """The library against its files: each entry's save is the one this library wrote, and no save is without an entry."""
    if DB not in content and not any(rel.startswith("data/saves/") for rel in content):
        return ""
    rows = rows_of(content)["rows"]
    for number, (game, played) in rows.items():
        have, want = content.get(save_name(number)), f"{game}/{played}"
        if have != want:
            return f"the library says save {number} is {want}, the file is {have}"
    extra = {rel for rel in content if rel.startswith("data/saves/")} - {save_name(n) for n in rows}
    return f"{sorted(extra)} belong to no entry of the library" if extra else ""


def show(content: Content | None) -> str:
    if content is None:
        return "(no folder)"
    parts = []
    for rel, value in sorted(content.items()):
        if rel == DB:
            db = json.loads(value[3:])
            value = "{" + ", ".join(f"{i}: {g}/{p}" for i, (g, p) in sorted(db["rows"].items())) + "}" + (f" start#{db['starts']}" if db["starts"] else "")
        parts.append(f"{rel.rsplit('/', 1)[-1]}={value}")
    return " ".join(parts) or "(empty)"


# ---------------------------------------------------------------- the rule

def changes(base: Content, now: Content) -> dict[str, str | None]:
    return {rel: now.get(rel) for rel in {*base, *now} if base.get(rel) != now.get(rel)}


def separate(base: Content, one: Content, two: Content) -> bool:
    """No database changed on either device, the devices changed different files, neither deleted what the other changed.
    Settings changed on both don't block it."""
    a, b = changes(base, one), changes(base, two)
    if any(is_db(rel) for rel in (*a, *b)):
        return False
    return all(a[rel] == b[rel] or rel == SETTINGS and a[rel] and b[rel] for rel in a.keys() & b.keys())


def combined(base: Content, one: Content, two: Content) -> list[tuple[Content, str]]:
    """The allowed combinations: (content, whose settings were not taken: "", "one" or "two")."""
    if not separate(base, one, two):
        return []
    a, b = changes(base, one), changes(base, two)
    out = []
    for first, second, loser in ((a, b, "one"), (b, a, "two")):
        content = dict(base)
        for rel, value in (*first.items(), *second.items()):
            if value is None:
                content.pop(rel, None)
            else:
                content[rel] = value
        clash = SETTINGS in a and SETTINGS in b and a[SETTINGS] != b[SETTINGS]
        out.append((content, loser if clash else ""))
        if not clash:
            break
    return out


def allowed(base: Content | None, local: Content, remote: Content, *, app_open: bool, used: int | None, local_used: bool,
            remote_used: bool) -> set[tuple[str, str]]:
    """What a device may decide: {(act, side kept)}. ``used``: 1 used here last, -1 there, None can't be known.
    Contents without large files."""
    old = base if base is not None else {}
    mine, theirs = bool(local) and local != old, bool(remote) and remote != old
    if not mine and not theirs:
        return {("NOTHING", "")}
    if not local and base:                      # a missing or suddenly empty folder is no change
        return {("NOTHING", ""), ("HOLD", "")} | ({("TAKE", "")} if not app_open else set())
    if mine and theirs and local == remote:
        return {("NOTHING", ""), ("SEND", "")}
    if mine and not theirs:
        return {("SEND", "")} | ({("HOLD", "")} if app_open else set())
    if app_open:
        return {("HOLD", ""), ("HOLD", "local"), ("HOLD", "remote"), ("SEND", "remote")}     # a SEND waits for the app to close
    if theirs and not mine:
        return {("TAKE", "")}
    if base is None and local:                  # never one state before: the account's wins, however fresh this one is
        return {("TAKE", "local")} | ({("COMBINE", "local" if SETTINGS in local and SETTINGS in remote and local[SETTINGS] != remote[SETTINGS] else "")}
                                      if separate({}, local, remote) else set())
    if separate(old, local, remote):
        clash = changes(old, local).get(SETTINGS, 0) != changes(old, remote).get(SETTINGS, 0) and \
            SETTINGS in changes(old, local) and SETTINGS in changes(old, remote)
        if not clash:
            return {("COMBINE", "")}
        # the settings not taken are kept
        sides = {1: {"remote"}, -1: {"local"}}.get(used if local_used and remote_used else 1 if local_used else -1 if remote_used else None,
                                                  {"local", "remote"})
        return {("COMBINE", side) for side in sides}
    here, there = ("SEND", "remote"), ("TAKE", "local")
    if not local_used and not remote_used:      # the app wrote by itself on both
        return {there}
    if local_used != remote_used:
        return {here if local_used else there}
    return {1: {here}, -1: {there}}.get(used, {here, there})


# ---------------------------------------------------------------- every state there ever was

@dataclass
class Node:
    number: int
    content: Content
    parents: set[int] = field(default_factory=set)
    been: set[str] = field(default_factory=set)        # the devices that had it
    how: str = ""
    soft: dict[int, str] = field(default_factory=dict)      # parents whose settings weren't taken: those must be kept
    free: str = ""              # why it needn't be anywhere any more


def key(content: Content) -> str:
    return json.dumps(content, sort_keys=True)


class Oracle:
    def __init__(self) -> None:
        self.nodes: list[Node] = [Node(0, {}, how="nothing")]
        self.by: dict[str, int] = {key({}): 0}
        self.at: dict[str, int] = {}            # device -> the state in its folder
        self.after: dict[int, set[int]] = {}    # state -> those it took the place of in the account: common states, not its origin
        self.undone: dict[int, set[int]] = {}   # state -> combinations in which a person's going back led to it again
        self.account = 0
        self.gone: set[str] = set()             # large files a person deleted or replaced
        self.old_places: set[int] = set()       # what the old place held when a device with whole states read it
        self.any_base = False                   # a device forgot what it had synced: older common states count, too

    def add(self, content: Content, parents: set[int], device: str, how: str) -> int:
        found = self.by.get(key(content))
        if found is None:
            found = self.by[key(content)] = len(self.nodes)
            self.nodes.append(Node(found, dict(content), how=how))
        node = self.nodes[found]
        node.parents |= {p for p in parents if p != found and not self.from_(p, found)}      # an undone change makes no circle
        node.been.add(device)
        node.free = ""
        return found

    def from_(self, number: int, older: int) -> bool:
        """Whether ``number`` is ``older`` or was made from it."""
        todo, seen = [number], set()
        while todo:
            at = todo.pop()
            if at == older:
                return True
            if at not in seen:
                seen.add(at)
                todo += self.nodes[at].parents
        return False

    def ancestors(self, number: int, account: bool = False, values: set[str] | None = None) -> set[int]:
        """``account``: with the states it took the place of. ``values``: all there is; settings not taken must be in it."""
        todo, seen = [number], set()
        while todo:
            at = todo.pop()
            if at not in seen:
                seen.add(at)
                todo += self.nodes[at].parents
                todo += self.after.get(at, ()) if account else ()
                todo += [p for p, value in self.nodes[at].soft.items() if values is None or value in values]
        return seen

    def sent(self, content: Content) -> None:
        """The account's state. ``content`` is remembered as coming after the one before it."""
        number = self.known(content, self.account)
        if number is not None and number != self.account:
            if self.account and number in self.ancestors(self.account, True) and self.went_back(number, self.account):
                self.undone.setdefault(number, set()).add(self.account)
            if self.account and number not in self.ancestors(self.account, True):
                self.after.setdefault(number, set()).add(self.account)
            self.account = number

    def went_back(self, number: int, before: int) -> bool:
        """Whether the older state is what ``before`` and a person's going back make together: nothing of it was lost unasked."""
        want, content = self.nodes[number].content, self.nodes[before].content
        return any(made == want for node in self.nodes[1:] if node.number not in (number, before)
                   for base in self.bases(node.number, before) for made, _loser in combined(base, node.content, content))

    def holds(self, number: int, used: int) -> bool:
        """Whether all that was changed in the state ``used`` is in the other one, which took the place of the one before it."""
        mine, final = self.nodes[used], self.nodes[number].content
        return bool(mine.parents) and all(final.get(rel) == value for p in mine.parents for rel, value in
                                          changes(self.nodes[p].content, mine.content).items())

    def edited(self, device: str, content: Content, how: str) -> None:
        """``content``: the folder after the edit, with the large files that are named in it and only elsewhere."""
        self.at[device] = self.add(content, {self.at.get(device, 0)}, device, how)

    def cleared(self, device: str) -> None:
        """The person deleted everything in the app: a state of its own, made from the one before, and nothing is owed for it."""
        before = self.at.get(device, 0)
        for number in self.ancestors(before):
            self.nodes[number].free = "deleted by the person"
        self.nodes.append(Node(len(self.nodes), {}, {before}, {device}, f"{device}, cleared", free="deleted by the person"))
        self.at[device] = self.by[key({})] = self.nodes[-1].number

    def content(self, device: str) -> Content:
        return self.nodes[self.at.get(device, 0)].content

    @staticmethod
    def matches(node: Content, seen: Content) -> bool:
        """``seen`` is the state, large files that are only elsewhere aside. Never without a large database."""
        return all(node.get(rel) == value for rel, value in seen.items()) and \
            all(rel in seen or is_large(value) and not is_db(rel) for rel, value in node.items())

    def known(self, seen: Content, first: int | None = None) -> int | None:
        if first is not None and self.matches(self.nodes[first].content, seen):
            return first
        if (exact := self.by.get(key(seen))) is not None:
            return exact
        return next((n.number for n in reversed(self.nodes) if self.matches(n.content, seen)), None)

    def witness(self, seen: Content) -> bool:
        """A state in the account or among the versions, if it is an allowed combination."""
        made = self.combination(seen)
        if made is not None:
            self.made(made, "")
        return made is not None

    def made(self, made: tuple, device: str) -> int:
        content, parents, one, two = made
        number = self.add(content, parents, device, f"#{one}+#{two}")
        for other in {one, two} - parents:
            if self.from_(other, number):
                continue
            if value := self.nodes[other].content.get(SETTINGS):
                self.nodes[number].soft[other] = value
            else:
                self.nodes[number].parents.add(other)
        return number

    def found(self, device: str, seen: Content, where: str, synced: bool = False, taking: Content | None = None, gone: set[str] = frozenset()) -> None:
        """The folder as it is after Sync was at work. Faults when no device made it and it is no allowed combination."""
        # A stop while ``taking`` a state: with the large files ``gone`` that were in the folder, it isn't the state before any more,
        # whatever else the two have in common. It is the one taken, whole, or nothing that may be found there.
        before = self.at.get(device, 0)
        if gone and taking is not None and self.matches(taking, seen) and (number := self.by.get(key(taking))) is not None:
            self.nodes[number].been.add(device)
            self.at[device] = number
            return
        number = self.known(seen, self.account if synced and self.matches(self.nodes[self.account].content, seen) else before)
        if number is None and (made := self.combination(seen)) is not None:
            number = self.made(made, device)
        if number is None:
            raise Fault("mix", f"{where}: {device} has a folder no device ever made\n      {show(seen)}\n"
                               f"      before: {show(self.nodes[before].content)}")
        if missing := gone & set(self.nodes[number].content.values()):
            raise Fault("mix", f"{where}: {device}'s folder is the one before, without its {sorted(missing)}\n      {show(seen)}")
        self.nodes[number].been.add(device)
        self.at[device] = number

    def combination(self, seen: Content):
        """``seen`` as a combination of two known states, or of one with a combination that only ever was on its way."""
        return self.combined_of(lambda content: content == seen) or self.combined_of(lambda content: self.matches(content, seen))

    def combined_of(self, fits):
        pool = {n.number: n.content for n in self.nodes[1:]}
        pairs, second, whole, parents = list(itertools.combinations(pool, 2)), None, None, set()
        for one, two in reversed(pairs):
            for base in self.bases(one, two):
                for content, loser in combined(base, pool[one], pool[two]):
                    if fits(content):
                        found = content, {number for number, side in ((one, "one"), (two, "two")) if side != loser}, one, two
                        if not loser:           # every pair that explains it: it holds the changes of all of them
                            whole, parents = whole or found, parents | {one, two}
                        second = second or found
        return (whole[0], parents, *whole[2:]) if whole else second

    def bases(self, one: int, two: int) -> list[Content]:
        common = self.ancestors(one, True) & self.ancestors(two, True)
        if not self.any_base:
            common = {c for c in common if not any(o != c and c in self.ancestors(o, True) for o in common)} or {0}
        # 39c, and 1: "Moving from the old place: the old place's last common state is the base, so the ordinary rule applies".
        common |= {p for p in self.old_places for new in (one, two) if p != new and self.from_(new, p)}
        return [self.nodes[c].content for c in common]

    def covered(self, present: list[Content], gone: bool = True) -> set[int]:
        there: set[int] = set()
        values = {v for content in present for v in content.values()}
        tokens = values | (self.gone if gone else set())
        for node in self.nodes:
            if node.number not in there and any(self.matches(node.content, content) for content in present) and \
                    {v for v in node.content.values() if is_large(v)} <= tokens:
                there |= self.ancestors(node.number, values=values)
        for number in list(there):
            there |= {older for undone in self.undone.get(number, ()) for older in self.ancestors(undone, values=values)}
        return there

    def safe(self, present: list[tuple[str, Content]], lost: set[str], skip: set[str], where: str) -> None:
        """Every state is somewhere, or one made from it is. ``present``: everything that can still be reached."""
        there = self.covered([content for _w, content in present])
        for node in self.nodes[1:]:
            if node.number in there or node.free or node.been <= lost | skip and node.been:
                continue
            raise Fault("lost", f"{where}: this state is nowhere any more, and none made from it\n      {show(node.content)}\n"
                                f"      made by: {node.how}; was on {', '.join(sorted(node.been))}\n" +
                        "\n".join(f"      {w}: {show(c)}" for w, c in present))
