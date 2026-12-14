# SPDX-License-Identifier: Apache-2.0
"""Random histories of one device, accounts A and B, and stores put back; a simple model says what must be true.

    PYTHONPATH=tests python tests/stores_put_back_histories.py FROM TO [flag ...]
Flags switch on what is already known to fail: first (a backup under B before B's first cycle), bare (an app file of B's
without a mark), lost (the sync state lost). rollback: the passes of the version before (LCS_OLD: its package folder) now
and then, on this device and the other one.

Every value is "<account>#<n> <kind>", n rising. For each account and item:
  1. never anything of the other account;
  2. the account's value only ever gets newer; it goes away only after a person deleted it, and stays away until made again;
  3. a change made here is the account's after a good pass, unless the store was put back or its category was off meanwhile;
  4. after a good pass this device has the account's values, apart from what is kept apart;
  5. passes with nothing to do write nothing."""
from __future__ import annotations

import copy
import json
import os
import random
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_store_mark as author  # noqa: E402
from fakes_wifi_passwords import FakeKeyring, FakeNetworkManager  # noqa: E402
from luma_connect_sync import engine, portal_secrets  # noqa: E402
from luma_connect_sync.hub import Hub, Offline  # noqa: E402

FLAGS = set(sys.argv[3:])
KINDS, NAMES = author.KINDS, ("a", "b", "c", "d")
OLD = None
if "rollback" in FLAGS:
    import importlib
    link = Path("/tmp/old_package")
    link.mkdir(exist_ok=True)
    if not (link / "lcs_old").exists():
        try:
            os.symlink(os.environ["LCS_OLD"], link / "lcs_old")
        except FileExistsError:
            pass
    sys.path.insert(0, str(link))
    OLD = {"passwords": importlib.import_module("lcs_old.passwords"), "wifi": importlib.import_module("lcs_old.wifi")}


class Killed(BaseException):
    pass


def number(value: str) -> int:
    return int(re.search(r"#(\d+)", value).group(1))


class History(author.StoreMarkTests):
    SEED = 0

    def runTest(self) -> None:
        self.rng, self.n, self.log, self.left, self.offline = random.Random(self.SEED), 0, [], None, False
        self.hook()
        patch = mock.patch("luma_connect_sync.account.Account.JOIN_ANSWERS_PER_DAY", 10_000)
        patch.start()
        self.addCleanup(patch.stop)
        try:
            self.play()
        except BaseException:
            print(f"seed {self.SEED}:", *self.log, sep="\n   ", flush=True)
            raise

    def hook(self) -> None:
        def wrap(owner, name):
            real = getattr(owner, name)

            def call(this, *args, **kw):
                self.write(f"before {name} {str(args[:1])[:60]}")
                out = real(this, *args, **kw)
                self.write(f"after {name} {str(args[:1])[:60]}")
                return out
            patch = mock.patch.object(owner, name, call)
            patch.start()
            self.addCleanup(patch.stop)
        for owner, names in ((engine.LocalState, ("put", "delete")), (FakeKeyring, ("store", "delete", "put_mark")),
                             (FakeNetworkManager, ("add", "update", "delete", "put_mark"))):
            for name in names:
                wrap(owner, name)
        for name in ("post", "get"):
            real = getattr(Hub, name)

            def call(this, path, *args, _real=real, _name=name, **kw):
                if self.offline and this is self.sync.hub:
                    raise Offline("offline")
                if _name == "post":
                    self.write(f"before post {path}")
                out = _real(this, path, *args, **kw)
                if _name == "post":
                    self.write(f"after post {path}")
                return out
            patch = mock.patch.object(Hub, name, call)
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, what: str) -> None:
        if self.left is None:
            return
        self.left -= 1
        if self.left < 0:
            self.left = None
            self.log.append(f"   killed {what}")
            raise Killed(what)

    # ------------------------------------------------------------ the two versions
    def old_parts(self, on: bool) -> None:
        if on:
            s = self.sync
            s.passwords = OLD["passwords"].Passwords(s.engine, s.local, s.hub.device, "computer", keyring=self.keyring, entries=[],
                                                     installed=lambda: set(self.installed))
            s.wifi = OLD["wifi"].Wifi(s.engine, s.local, s.hub.device, backend=self.nm)
            s._say_used = lambda: None
        else:
            self.sync = self.start()

    # ------------------------------------------------------------ the model
    def look(self_, *a):  # noqa: N805 - the look isn't part of this
        return super().look(*a)

    def value(self, who: str, kind: str) -> str:
        self.n += 1
        return f"{who}#{self.n} {kind}"

    def watch(self, where: str) -> None:
        """Rules 1 and 2 for what both accounts hold now."""
        offline, self.offline = self.offline, False
        for who, account in (("A", self.account), ("B", self.other)):
            if account not in self.members:
                continue
            for kind in KINDS:
                holds = self.holds(kind, account)
                for name, value in holds.items():
                    if not value.startswith(who):
                        raise AssertionError(f"LEAK {where}: account {who} has {kind} {name} = {value}")
                last = self.had.setdefault((who, kind), {})
                for name in set(last) | set(holds):
                    was, now = last.get(name, 0), number(holds[name]) if name in holds else None
                    gone = self.deleted.get((who, kind, name), 0)
                    if now is None:
                        if was and gone < was:
                            raise AssertionError(f"LOSS {where}: {who} {kind} {name}: {was} is gone, nobody deleted it")
                    elif now < was or (name not in self.shown.get((who, kind), holds) and now < gone):
                        raise AssertionError(f"OLD {where}: {who} {kind} {name}: {was} became {now} (deleted at {gone})")
                    last[name] = now if now is not None else was
                self.shown[(who, kind)] = set(holds)
        self.offline = offline

    def good(self) -> bool:
        s = self.sync
        return not self.offline and not self.rolled and self.who == "A" and all(s.settings()["categories"][c] for c in ("passwords", "wifi", "app_data"))

    def foreign(self, kind: str, name: str) -> bool:
        rows = self.sync.owners.local_rows("password:" if kind == "passwords" else "wifi:" if kind == "wifi" else "foreign:sign_ins:")
        if kind == "sign_ins":
            return bool(rows)
        key = author.passwords.name_of(author.base.secret_item(name)) if kind == "passwords" else f"wifi:{name.encode().hex()}:"
        return any(row and key in at and row.get("detached") for at, row in rows.items())

    def settled(self, where: str) -> None:
        """Rules 3, 4 and 5 after a good pass."""
        for kind in KINDS:
            holds, here = self.holds(kind), self.here(kind)
            for name, want in self.pending[kind].items():
                if holds.get(name) != want and not (kind == "sign_ins" and (want is None or self.foreign(kind, name))):
                    raise AssertionError(f"UNSENT {where}: {kind} {name}: changed here to {want}, the account has {holds.get(name)}")
            for name, value in holds.items():
                if kind == "sign_ins" and name not in here:
                    continue
                if here.get(name) != value and not self.foreign(kind, name):
                    raise AssertionError(f"HERE {where}: {kind} {name} is {here.get(name)}, the account has {value}")
            self.pending[kind], self.unseen[kind] = {}, set()
            self.dirty.discard(kind)
        marks = lambda: copy.deepcopy([self.keyring.said, self.nm.said, self.mark_file.exists() and self.mark_file.read_text(),  # noqa: E731
                                       self.keyring.writes, len(self.nm.writes), self.sync.owners.local_rows("mark:")])
        before = marks()
        self.cycles(1)
        if marks() != before:
            raise AssertionError(f"BUSY {where}: {before} {marks()}")

    def run_passes(self, where: str, kill: bool = False) -> None:
        if kill:
            self.left = self.rng.randint(0, 45)
            try:
                self.sync.recheck = True
                self.sync.cycle()
            except Killed:
                pass
            self.left = None
            self.sync = self.start()
            if self.rolled:
                self.old_parts(True)
            self.watch(where + " (killed)")
        for _ in range(3):
            self.sync.recheck = True
            self.sync.cycle()
        self.watch(where)
        if self.good():
            self.settled(where)

    # ------------------------------------------------------------ what happens
    def change(self, kind: str, who: str) -> None:
        name, here = self.rng.choice(NAMES), self.here(kind)
        if who == "A" and kind in self.dirty:
            return                      # known: an edit between putting back and the next pass is lost
        if who == "A" and (name in self.unseen[kind] or kind == "sign_ins" and self.unseen[kind] and "portal" not in FLAGS):
            return                      # changed on both at once: which one counts is no question of this change
        delete = self.rng.random() < .3 and name in here and len(here) > 1
        value = None if delete else self.value(who, kind)
        if who == "A" and delete and self.foreign(kind, name):
            return                      # kept apart here: deleting it brings the account's back
        self.put(kind, name, value)
        self.log.append(f"{who} {'deletes' if delete else 'sets'} {kind} {name} {value or ''}")
        if who == "A":
            self.pending[kind][name] = value
            if delete:
                self.n += 1
                self.deleted[("A", kind, name)] = self.n

    def other_device(self) -> None:
        kind, name = self.rng.choice(KINDS), self.rng.choice(NAMES)
        if name in self.pending[kind] or (kind == "sign_ins" and (self.pending[kind] or not self.holds(kind))):
            return
        member = self.members[self.account]
        if OLD and kind != "sign_ins" and not getattr(member, "old", False):
            self.elsewhere(kind, name, None) if not hasattr(member, "ring") else None
            member.old = True
            member.parts = {"passwords": OLD["passwords"].Passwords(member.engine, member.local, member.hub.device, "computer",
                                                                    keyring=member.ring, entries=[], installed=set),
                            "wifi": OLD["wifi"].Wifi(member.engine, member.local, member.hub.device, backend=member.nm)}
        held = self.holds(kind)
        value = None if kind != "sign_ins" and self.rng.random() < .3 and name in held and len(held) > 1 else self.value("A", kind)
        offline, self.offline = self.offline, False
        if value is None:
            self.n += 1
            self.deleted[("A", kind, name)] = self.n
        self.elsewhere(kind, name, value)
        self.offline = offline
        self.unseen[kind].add(name)
        self.log.append(f"the other device sets {kind} {name} {value}")

    def save(self) -> None:
        marked = self.mark_file.exists()
        self.saved.append((self.who, marked, self.n, self.backup()))
        self.log.append(f"backup {len(self.saved) - 1}")

    def put_back(self) -> None:
        if not self.saved:
            return
        at = self.rng.randrange(len(self.saved))
        who, marked, _n, (items, said, profiles, nm_said, portal, time, mark) = self.saved[at]
        now = self.backup()
        which = [k for k in KINDS if self.rng.random() < .6] or [self.rng.choice(KINDS)]
        if not marked and "bare" not in FLAGS and "sign_ins" in which:
            which.remove("sign_ins")
        new = [items if "passwords" in which else now[0], said if "passwords" in which else now[1],
               profiles if "wifi" in which else now[2], nm_said if "wifi" in which else now[3],
               portal if "sign_ins" in which else now[4], time if "sign_ins" in which else now[5], mark if "sign_ins" in which else now[6]]
        if self.rng.random() < .15:         # without its mark: only the networks' own files were in the backup
            new[1], new[3] = {} if "passwords" in which else new[1], None if "wifi" in which else new[3]
        self.restore(new)
        self.log.append(f"{self.who}: put back {which} from {at} (of {who})")
        for kind in which:
            self.pending[kind] = {}
            self.dirty.add(kind)

    def enter_as(self, who: str) -> None:
        self.log.append(f"sign in {who}")
        self.who = who
        if who == "A":
            for kind in KINDS:          # a new state: the account's count where it has them (the same in the version before)
                self.pending[kind] = {}
                self.dirty.add(kind)    # what is changed before everything was compared counts as made meanwhile
        self.sign_in(self.account if who == "A" else self.other, join=who == "A" or self.rng.random() < .7)
        if who == "B" and self.rng.random() < .2:
            self.offline = True
        if "first" not in FLAGS or who == "A":
            self.run_passes("sign-in")

    def play(self) -> None:
        rng = self.rng
        self.saved, self.had, self.shown, self.deleted, self.rolled, self.who = [], {}, {}, {}, False, "A"
        self.pending, self.dirty, self.unseen = {kind: {} for kind in KINDS}, set(), {kind: set() for kind in KINDS}
        for kind in KINDS:
            for name in NAMES[:rng.randint(2, 3)]:
                self.put(kind, name, self.value("A", kind))
        self.enter_as("A")
        for kind in ("passwords", "wifi"):
            name = rng.choice(NAMES)
            self.elsewhere(kind, name, self.value("A", kind))
        self.run_passes("start")
        self.save()
        for step in range(16):
            what = rng.random()
            if what < .30:
                for _ in range(rng.randint(1, 3)):
                    self.change(rng.choice(KINDS), self.who)
            elif what < .42:
                self.other_device()
            elif what < .52:
                self.save()
            elif what < .70 and not self.rolled:
                self.put_back()
            elif what < .80:
                self.offline = False
                self.enter_as("B" if self.who == "A" and rng.random() < .8 else "A")
            elif what < .85:
                self.offline = not self.offline
                self.log.append(f"offline {self.offline}")
            elif what < .92 and self.who == "A":
                category = rng.choice(("passwords", "wifi"))
                on = not self.sync.settings()["categories"][category]
                self.sync.set_setting(category=category, on=on)
                self.pending[category] = {}
                self.dirty.add(category)
                self.log.append(f"{category} {on}")
            elif OLD and self.who == "A" and not self.dirty:
                self.rolled = not self.rolled
                self.old_parts(self.rolled)
                self.saved = []         # known: what was saved before a rollback isn't told apart after it
                self.log.append(f"the version before: {self.rolled}")
            if rng.random() < .75:
                self.log.append(f"passes ({step})")
                self.run_passes(f"step {step}", kill=rng.random() < .25)
        self.offline = False
        if self.rolled:
            self.rolled = False
            self.old_parts(False)
        if self.who == "B":
            self.enter_as("A")
        for category in ("passwords", "wifi"):
            if not self.sync.settings()["categories"][category]:
                self.pending[category] = {}
            self.sync.set_setting(category=category, on=True)
        self.run_passes("end")
        self.run_passes("end again")


for name in [n for n in dir(History) if n.startswith("test")]:
    setattr(History, name, None)

if __name__ == "__main__":
    import warnings
    warnings.simplefilter("ignore")
    failed = []
    for seed in range(int(sys.argv[1]), int(sys.argv[2])):
        case = type("H", (History,), {"SEED": seed})("runTest")
        result = unittest.TestResult()
        case.__class__.setUpClass()
        case.run(result)
        case.__class__.tearDownClass()
        for _case, text in result.failures + result.errors:
            failed.append(seed)
            print(f"FAILED {seed}: {text.strip().splitlines()[-1][:300]}", flush=True)
    print(f"{sys.argv[1]}-{sys.argv[2]}: {len(failed)} failed: {failed}", flush=True)
