# SPDX-License-Identifier: Apache-2.0
"""The process ends, the power goes or the disk is full at every write of what app_state_every_step.py has no scenario for: an older
Luma's unseen state is kept (_keep_unseen), `luma-sync earlier` keeps one, a copy an earlier version kept is put back (use_copy).
LUMA_STOPS=all runs every stop, else every seventh."""
from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import unittest
from unittest import mock

import app_state_files
import test_update_from_safe as safe
from luma_connect_sync import appdata, earlier
from luma_connect_sync.account import SyncStateError

APP, HAS, OTHER, SIZE = safe.APP, safe.HAS, safe.OTHER, safe.SIZE
EACH = 1 if os.environ.get("LUMA_STOPS") == "all" else 7


@unittest.skipUnless(os.environ.get("LUMA_97") and os.environ.get("LUMA_SAFE"), "needs the older versions' code")
class Stops(safe.Update):
    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        super().setUp()

    def stopped(self, kind: str, at: int, call, d: str = "Lap") -> bool:
        """Whether that write was reached. The service starts again on what is on the disk."""
        w, dev = self.w, self.w.dev[d]
        faults = app_state_files.Faults(dev.pkg, kind, at)
        os.environ["HOME"] = self.home(d)
        with contextlib.suppress(app_state_files.Killed, OSError, sqlite3.OperationalError, SyncStateError, appdata.SnapshotAborted), faults.on():
            call()
        if faults.over and kind in faults.STOPS:
            dev.local.db.close()
            if kind in ("power", "dark"):
                faults.cut(w.root / d)
            w.start(d)
        return faults.over

    def every(self, prepare, call, check) -> None:
        self.maxDiff = None
        count = 0
        for kind in ("crash", "full", "power", "dark"):
            at = {"crash": 0, "full": 1, "power": 2, "dark": 3}[kind] % EACH
            while True:
                self.doCleanups(), self.setUp()
                prepared = prepare()
                with self.subTest(kind=kind, at=at):
                    reached = self.stopped(kind, at, lambda prepared=prepared: call(prepared))
                    check(prepared, reached)
                count += 1
                if not reached:
                    break
                at += EACH
        print(f"{self.id().rsplit('.', 1)[1]}: {count} stops", flush=True)

    def test_an_unseen_state(self) -> None:
        def prepare() -> None:
            w = self.w
            w.start("Lap", "new"), w.sync("Lap")
            w.use("Desk", {"doc/work": "never seen"}), w.sync("Desk")
            self.anew("Desk", {"lib.db": {"new"}, "doc/begun": "begun"}), w.sync("Desk")

        def check(_prepared, _reached) -> None:
            w = self.w
            w.round("Lap"), w.round("Lap")
            self.assertEqual(w.now("Lap"), HAS)
            self.assertEqual(w.kept("Lap").count({**HAS, "doc/work": "never seen"}), 1)
            self.assertIn("begun", repr(w.kept("Lap")))
            rows = w.dev["Lap"].data._versions(w.target("Lap")).values()
            self.assertEqual(sum(not row["seen"] for row in rows), 1)
            w.start("Desk", "new"), w.round()
            self.assertEqual([w.now("Desk"), w.now("Lap")], [HAS] * 2)
        self.every(prepare, lambda _none: self.w.dev["Lap"].data.sync_app(self.w.target("Lap"), quiet=True), check)

    def test_luma_sync_earlier(self) -> None:
        def account() -> earlier.Earlier:
            os.environ["HOME"] = self.home("Lap")
            return earlier.Earlier(self.w.dev["Lap"].data, self.w.target("Lap"))

        def prepare() -> str:
            w = self.w
            w.start("Lap", "new"), w.round("Lap"), w.start("Desk", "new"), w.round(), w.round()
            for text in ("one", "two", "three"):
                w.use("Lap", {"note": text}), w.round()
            data, target = w.dev["Lap"].data, w.target("Lap")      # 45 a, d, i: the replaced states were automatic versions,
            for state, row in list(data._versions(target).items()):     # whose records the sweep took; their pieces stay
                if row.get("auto"):
                    data._forget_version(target, state)
            for d in ("Desk", "Lap"):
                w.dev[d].engine.refresh_zones(), w.dev[d].engine.fetch(w.target(d).zone)
            return next(one["state"] for one in account().states() if any(rel == "note" and row["s"] == 3 for rel, row in one["files"].items()))

        def check(state: str, _reached: bool) -> None:
            w = self.w
            w.round()
            kept = [one for one in w.kept("Desk") if one.get("note") in ("one", "two")]
            self.assertIn(len(kept), (0, 1), "a version that is there is whole")
            self.assertEqual(account().keep(state, {}), state)
            w.round()
            self.assertEqual([len([one for one in w.kept(d) if one.get("note") in ("one", "two")]) for d in ("Desk", "Lap")], [1, 1])
            self.assertEqual([w.now("Desk")["note"], w.now("Lap")["note"]], ["three"] * 2)
        self.every(prepare, lambda state: account().keep(state, {}), check)

    def test_a_copy_is_put_back(self) -> None:
        """All of it or nothing, here and on the other device, and what it replaced is kept."""
        after = {**HAS, "lib.db": ("new",), "doc/begun": "begun"}

        def prepare() -> str:
            self.refused()
            self.w.start("Lap", "new"), self.w.sync("Lap"), self.w.start("Desk", "new"), self.w.round(), self.w.round()
            return next(iter(self.copies("Lap")))

        def check(label: str, reached: bool) -> None:
            w = self.w
            w.round(), w.round()
            now = [(w.now(d), self.get(d)) for d in ("Lap", "Desk")]
            self.assertIn(now, ([(HAS, SIZE)] * 2, [(after, OTHER)] * 2) if reached else ([(after, OTHER)] * 2,))
            held = [{rel: text for rel, text in one.items() if rel != "settings"} for one in self.copies("Lap").values()]
            if now[0][0] == HAS:
                self.assertIn(label, self.copies("Lap"), "it isn't in use, and not in the list any more")
            else:
                self.assertNotIn(label, self.copies("Lap"))
                self.assertIn(HAS["lib.db"], [one.get("lib.db") for one in (*held, *w.kept("Lap"))])
            self.assertFalse([path for path in w.folder("Lap").rglob(".luma-sync-*")])
        self.every(prepare, lambda label: self.put_back("Lap", label), check)


for name in dir(safe.Update):
    if name.startswith("test_"):
        setattr(Stops, name, None)              # they run in their own file

if __name__ == "__main__":
    unittest.main()
