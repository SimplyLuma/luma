#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Random histories of pages cleared from Recently Deleted: three devices, accounts A and B, libraries taken over, a lost
sync state, libraries put back, stops between two writes or requests, and one device whose app does not clear.

Every text is written once. It may be nowhere only if it was replaced, went with a library that was put back, or was in
a page when somebody cleared that page. An account has a page as cleared only if somebody told that it goes from all
devices said Delete Now of it under that account. All content is made up.

LUMA_NOTES_HISTORIES, LUMA_NOTES_FIRST_SEED; or ``connect_notes_clearing_random_unit.py <first seed> <count>
[devices] [off]`` (off: the same histories where nobody clears anything)."""
from __future__ import annotations

import collections
import contextlib
import io
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

import connect_library_unit as base
from connect_notes_apart_unit import FIRST_SEED, HISTORIES, Devices, Killed
from connect_notes_clearing_accounts_unit import ClearingAccount
from connect_notes_clearing_unit import clear
from prairie_apps import connect_adopt as adopt, connect_sync as sync, notes_clearing

ACTS = [act for act, often in {
    "sync": 14, "trash": 7, "now": 6, "edit": 5, "write": 3, "restore": 3, "all": 1, "days": 2, "killed": 2, "stopped": 2,
    "move": 1, "folder": 1, "put": 2, "unfolder": 1, "offline": 1, "leave": 1, "join": 2, "lost": 1, "save": 1, "back": 2,
    "take": 1}.items() for _ in range(often)]


class Histories(Devices):
    clearing = True

    def begin(self, seed, devices, accounts, together=None, **kw):
        super().begin(seed, devices, accounts, **kw)
        self.hub.accounts = {name: ClearingAccount(number) for number, name in enumerate(accounts, 1)}
        self.older = devices - 1 if self.rng.random() < .3 else None
        self.saved, self.cleared, self.came_back = {}, set(), set()
        self.wished = {name: set() for name in accounts}
        if self.rng.random() < .8 or together:      # else they come one by one, with what was written before
            for d in range(devices):
                self.act("join", d, "A")
            for what in ("write", "write", "folder", "write", "put", "sync"):
                self.act(what, 0)
            for d in (*range(1, devices), *range(devices)):
                self.act("sync", d)

    @contextlib.contextmanager
    def app(self, d):
        with mock.patch.object(notes_clearing, "CLEARING", self.clearing and d != self.older):
            yield

    def act(self, what=None, d=None, who=None):
        rng = self.rng
        d = rng.randrange(len(self.envs)) if d is None else d
        what = what or rng.choice(ACTS)
        with self.app(d):
            if hasattr(self, f"_{what}"):
                said = getattr(self, f"_{what}")(d, self.envs[d], rng)
                self.acts.append(f"d{d}({self.who[d]}): {what} {said or ''}")
            else:
                super().act(what, d, who)

    @contextlib.contextmanager
    def library(self, d):
        store = base.NotesStore(sync.notes_store_path(self.envs[d]))
        try:
            yield store
        finally:
            store.close()

    def texts(self, d):
        with self.library(d) as store:
            return self.tokens(" ".join(note.body for deleted in (False, True) for note in store.list_notes(deleted=deleted)))

    # ---- what the person does to Recently Deleted

    def _clear(self, d, env, rng, *, every, by_person=True):
        with self.library(d) as store:
            gone = sorted(store.list_notes(deleted=True), key=lambda note: note.body)
            if not gone:
                return ""
            pages = gone if every else [rng.choice(gone)]
            if not self.clearing or d == self.older:
                return "not here"
            stamps = store.deleted_stamps()
            with mock.patch.dict(os.environ, env, clear=True):
                told = by_person and notes_clearing.reaches_every_device(store, {p.id: stamps[p.id] for p in pages})
            clear(store, *(page.id for page in pages), everywhere=told)
        self.cleared |= self.tokens(" ".join(page.body for page in pages))
        if told:
            self.wished[self.who[d]] |= {page.id for page in pages}
        return " ".join(f"{page.body} {page.id[:4]}" for page in pages) + (" everywhere" if told else "")

    def _now(self, d, env, rng):
        return self._clear(d, env, rng, every=False)

    def _all(self, d, env, rng):
        return self._clear(d, env, rng, every=True)

    def _days(self, d, env, rng):
        return self._clear(d, env, rng, every=True, by_person=False)

    # ---- what happens to the computer

    def _stopped(self, d, env, rng):
        """The process ends before one of its next writes."""
        return self.stop_at(env, rng.randrange(0, 14)) if self.who[d] else ""

    def stop_at(self, env, write):
        left, real = [write], base.NotesStore.__init__

        def init(store, *args, **kind):
            real(store, *args, **kind)
            store.connection = Stopping(store.connection, left)
        with mock.patch.object(base.NotesStore, "__init__", init):
            return self.pass_(env)

    def _lost(self, d, env, _rng):
        sync.state_file(env).unlink(missing_ok=True)

    def _save(self, d, env, _rng):
        path = sync.notes_store_path(env).with_name(f"saved-{self.number}-{len(self.acts)}")
        with self.library(d) as store:
            store.connection.execute("VACUUM INTO ?", (str(path),))
        self.saved[d] = path

    def _back(self, d, env, rng):
        if d not in self.saved:
            return "nothing saved"
        before, path = self.texts(d), sync.notes_store_path(env)
        for end in ("-wal", "-shm"):
            path.with_name(path.name + end).unlink(missing_ok=True)
        path.write_bytes(self.saved[d].read_bytes())
        live, gone = self.seen()
        self.over |= before - live - gone       # it was nowhere else
        self.came_back |= self.texts(d)
        if rng.random() < .5:
            self._lost(d, env, rng)
            return "state lost"

    def _take(self, d, env, rng):
        """"Sync what's on this computer", for a library nobody knows the account of."""
        who = rng.choice(self.accounts)
        directory = sync.connect_data_directory(env)
        (directory / "libraries.json").unlink(missing_ok=True)
        (directory / ".sync.lock").touch()
        sync._save_state({}, env)
        self.join(who, env)
        self.who[d] = who
        said = who + self.pass_(env)
        asked = sync.status(environment=env, http=self.hub)["library_question"]
        if not asked:
            return said + " not asked"
        with self.library(d) as store:
            names = " ".join(folder.name for folder in store.list_folders())
        self.foreign_restore |= self.texts(d) | self.tokens(names)
        for token in list(self.owner):
            if token in self.foreign_restore:
                del self.owner[token]
        adopt.answer("adopt", **{**asked, "services": {"notes"}}, environment=env, http=self.hub)
        return said + " taken" + self.pass_(env)

    # ---- what must hold

    def check(self):
        """(Copies of copies and the order of the sidebar, below, are as they are without clearing.)"""
        bad = []
        for found in super().check():
            what, token = found[0], found[1]
            if what == "lost" and token in self.cleared or what == "leak of signed-out text" and token in self.foreign_restore:
                continue
            if what != "copy of a copy":
                bad.append(found)
        for name, account in self.hub.accounts.items():
            for page, row in account.rows.items():
                if row.get("cleared") and page not in self.wished[name]:
                    bad.append(("cleared in an account nobody asked it of", name, page[:4]))
                if not row["deleted"] and not row["body"]:
                    bad.append(("empty in the account", name, page[:4]))
        for d in range(len(self.envs)):
            with self.library(d) as store:
                bad += [("empty page", d, note.id[:4]) for deleted in (False, True)
                        for note in store.list_notes(deleted=deleted) if not note.body]
        return bad


class Stopping:
    """A connection that ends the process before the n-th write from now."""
    def __init__(self, inner, left):
        self.__dict__.update(inner=inner, left=left)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def __setattr__(self, name, value):
        setattr(self.inner, name, value)

    def __enter__(self):
        self.inner.__enter__()
        return self

    def __exit__(self, *why):
        return self.inner.__exit__(*why)

    def _count(self, sql):
        if sql.lstrip()[:6].upper() in ("INSERT", "UPDATE", "DELETE") and self.left[0] is not None:
            self.left[0] -= 1
            if self.left[0] < 0:
                self.left[0] = None
                raise Killed

    def execute(self, sql, *args):
        self._count(sql)
        return self.inner.execute(sql, *args)

    def executemany(self, sql, *args):
        self._count(sql)
        return self.inner.executemany(sql, *args)


def run(seed, devices=3, accounts="AB", steps=34, clearing=True):
    h = Histories()
    h.clearing = clearing
    h.begin(seed, devices, accounts)
    try:
        for _ in range(steps):
            h.act()
            if bad := h.check():
                return bad, h.acts
        settled = [found for found in h.settle() if found[0] == "still sending"]
        return settled + h.check(), h.acts
    finally:
        h.doCleanups()


class RandomHistories(unittest.TestCase):
    def test_stopped_at_every_write_where_both_versions_stay(self):
        """The other version is kept beside the page in one step: never an empty page, never two of them."""
        for write in range(30):
            with self.subTest(write=write):
                h = Histories()
                self.addCleanup(h.doCleanups)
                h.begin(1, 2, "A", together=True)
                with h.library(0) as here, h.library(1) as there:
                    page = next(note.id for note in here.list_notes() if note.body)
                    for store, text in ((here, "A#901#"), (there, "A#902#")):
                        h.over |= h.tokens(store.get_note(page).body)
                        store.update_note(page, title="Page", body=text, runs=())
                h.pass_(h.envs[0])
                h.stop_at(h.envs[1], write)
                for _ in range(2):
                    h.pass_(h.envs[1]), h.pass_(h.envs[0])
                self.assertEqual(h.check(), [])
                for d in (0, 1):
                    with h.library(d) as store:
                        bodies = [note.body for note in store.list_notes()]
                    self.assertEqual((bodies.count("A#901#"), bodies.count("A#902#")), (1, 1))

    def test_histories(self):
        for seed in range(FIRST_SEED, FIRST_SEED + HISTORIES):
            for devices in (2, 3):
                with self.subTest(seed=seed, devices=devices):
                    bad, acts = run(seed, devices)
                    self.assertEqual(bad, [], "\n".join(acts))


def main(first, count, devices=3, *off):
    import traceback
    totals = collections.Counter()
    for seed in range(int(first), int(first) + int(count)):
        try:
            bad, acts = run(seed, int(devices), clearing=not off)
        except Exception:       # noqa: BLE001 - counted with the rest
            bad, acts = [("ERROR", traceback.format_exc()[-700:])], []
        for kind in {found[0] for found in bad}:
            totals[kind] += 1
            if totals[kind] <= int(os.environ.get("SHOW", "1")):
                print(seed, bad[:4], *acts, sep="\n  ")
    print(devices, "devices", "off" if off else "on", count, dict(totals))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1].isdigit():
        main(*sys.argv[1:])
    else:
        unittest.main()
