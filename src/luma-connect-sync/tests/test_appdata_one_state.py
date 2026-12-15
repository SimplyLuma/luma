# SPDX-License-Identifier: Apache-2.0
"""An app's folder is one state: whole or not at all, the other kept whole, and nothing from the old place is lost."""
from __future__ import annotations

import os
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_appdata_big_files as big  # noqa: E402
from luma_connect_sync import appdata, device_data  # noqa: E402

APP = big.APP


class OneStateTests(big.test_sync.Base):
    put, sync = big.BigFileTests.put, big.BigFileTests.sync

    def setUp(self) -> None:
        super().setUp()
        for patch in (mock.patch.object(appdata, "MAX_FILE", 1000), mock.patch.object(appdata, "dconf_paths", lambda _app: [])):
            patch.start()
            self.addCleanup(patch.stop)
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)

    def files(self, device) -> dict[str, bytes]:
        folder = device.target(APP).folder
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}

    def library(self, device, *rows: str) -> None:
        path = device.target(APP).folder / "data/library"
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS games(name)")
            db.executemany("INSERT INTO games VALUES(?)", [(row,) for row in rows])
        db.close()

    def used(self, device) -> None:
        big.test_sync.used(device, APP)

    def two_libraries(self) -> tuple[dict, dict]:
        """Both changed their library and a save named by it; B's state is sent last."""
        patch = mock.patch.object(appdata, "MAX_FILE", 1 << 20)
        patch.start()
        self.addCleanup(patch.stop)
        self.library(self.a, "one")
        self.sync(self.a, self.b)
        for device, name in ((self.a, "from a"), (self.b, "from b")):
            self.library(device, name)
            self.put(device, "data/saves/2", name.encode())
            self.put(device, f"data/only {name}", b"1")
            self.used(device)
        mine, theirs = self.files(self.a), self.files(self.b)
        self.sync(self.a, self.b, self.a)
        return mine, theirs

    def test_never_a_mix_and_the_other_is_kept_whole(self) -> None:
        mine, theirs = self.two_libraries()
        self.assertEqual(self.files(self.b), theirs)
        self.assertEqual(self.files(self.a), theirs)
        for device in (self.a, self.b):
            # 45 f: the version meant is the person's; the state "from a" replaced ("one") is an automatic one besides (45 a)
            row, = (row for row in device.appdata.versions(device.target(APP)) if not row["automatic"])
            self.assertEqual((row["device"], row["seen"]), ("Desktop", False))
            kept = device.appdata.open_version(device.target(APP), row["id"])
            self.assertEqual({p.relative_to(kept).as_posix(): p.read_bytes() for p in kept.rglob("*") if p.is_file()}, mine)

    def test_use_this_version_and_back(self) -> None:
        mine, theirs = self.two_libraries()
        with mock.patch.object(appdata, "MAX_FILE", 1 << 20):
            for want in (mine, theirs):
                target = self.a.target(APP)
                # 45 f: the other state meant is the person's version; the automatic ones (45 a) aren't counted
                self.a.appdata.use_version(target, next(row["id"] for row in self.a.appdata.versions(target) if not row["automatic"]))
                self.sync(self.a, self.b, self.a)
                self.assertEqual((self.files(self.a), self.files(self.b)), (want, want))
                self.assertEqual(len([row for row in self.a.appdata.versions(target) if not row["automatic"]]), 1, "the one that was in use is kept, once")
                # 45 l: the state the choice replaced is the person's undo point: theirs, not automatic, seen at the choice
                row, = (row for row in self.a.appdata.versions(target) if not row["automatic"])
                kept = self.a.appdata.open_version(target, row["id"])
                self.assertEqual({p.relative_to(kept).as_posix(): p.read_bytes() for p in kept.rglob("*") if p.is_file()}, theirs if want is mine else mine)
                self.assertTrue(row["seen"], "45 l: seen at the moment of the choice")

    def test_a_chosen_automatic_version_is_the_persons(self) -> None:
        """45 d: a version the person chose is never swept. Use This Version on an automatic one makes it the person's, as
        fetching it does (45 i); it stayed automatic and was swept 30 days later (gate: power 19, settings 35)."""
        self.two_libraries()
        target = self.a.target(APP)
        with mock.patch.object(appdata, "MAX_FILE", 1 << 20):
            auto = next(row["id"] for row in self.a.appdata.versions(target) if row["automatic"])
            with mock.patch.object(self.a.appdata, "_moment", lambda: int(time.time()) + 100 * 86400):
                self.a.appdata.use_version(target, auto)        # chosen 100 days after it was kept: its 90 days start now (45 g, l)
            self.sync(self.a, self.b, self.a)
            self.library(self.b, "after"), self.used(self.b)
            self.sync(self.b, self.a, self.b)
            for device in (self.a, self.b):
                with mock.patch.object(device.appdata, "now", lambda: int(time.time()) + 140 * 86400):
                    device.appdata.prune_versions()
                    rows = {row["id"]: row for row in device.appdata.versions(device.target(APP))}
                self.assertIn(auto, rows, "a chosen version was swept")
                self.assertFalse(rows[auto]["automatic"])
                self.assertGreaterEqual(device.appdata._versions(device.target(APP))[auto]["seen"], int(time.time()) + 99 * 86400, "seen at the choice")

    def test_a_version_deleted_on_another_device_while_it_is_chosen(self) -> None:
        """A version deleted and swept on another device in the middle of Use This Version: refused, the folder as it was
        (gate: picks 196, the pieces were fetched after the sweep: blob_unknown)."""
        self.two_libraries()
        target, there = self.a.target(APP), self.b.target(APP)
        with mock.patch.object(appdata, "MAX_FILE", 1 << 20):
            for automatic in (True, False):
                with self.subTest(automatic=automatic):
                    state = next(row["id"] for row in self.a.appdata.versions(target) if row["automatic"] is automatic)
                    before, steady = self.files(self.a), self.a.appdata._steady

                    def deleted_meanwhile(*args, **kw):
                        out = steady(*args, **kw)
                        self.sync(self.b)
                        self.b.appdata.delete_version(there, state)
                        return out
                    with mock.patch.object(self.a.appdata, "_steady", deleted_meanwhile), \
                            self.assertRaises(appdata.SyncStateError) as refused:
                        self.a.appdata.use_version(target, state)
                    self.assertEqual(refused.exception.code, "no_version")
                    self.assertEqual(self.files(self.a), before)
                    self.assertNotIn(state, {row["id"] for row in self.a.appdata.versions(target)})

    def test_a_chosen_version_replaced_later_is_kept_from_then(self) -> None:
        """45 a, g: a version chosen and in use for 100 days, then replaced by a state that lacks some of it, is kept from that
        moment: its 90 days start again (gate: person 170, the prune took it at the sync that replaced it)."""
        self.two_libraries()
        target = self.a.target(APP)
        with mock.patch.object(appdata, "MAX_FILE", 1 << 20):
            auto = next(row["id"] for row in self.a.appdata.versions(target) if row["automatic"])
            self.a.appdata.use_version(target, auto)
            self.sync(self.a, self.b, self.a)
            later = int(time.time()) + 100 * 86400
            with mock.patch.object(self.a.appdata, "now", lambda: later), mock.patch.object(self.a.appdata, "_moment", lambda: later):
                with sqlite3.connect(self.a.target(APP).folder / "data/library") as db:
                    db.execute("DELETE FROM games")
                db.close()
                self.used(self.a)
                self.sync(self.a)
                row, = (row for row in self.a.appdata.versions(target) if row["id"] == auto)
                # its 90 days start when it is replaced; kept last, it is its device's newest now, which never goes by time (11)
                self.assertTrue(row["until"] is None or row["until"] >= later + 89 * 86400, row["until"])
                with mock.patch.object(self.a.appdata, "_aged", lambda: True):
                    self.a.appdata.prune_versions()
                self.assertIn(auto, {row["id"] for row in self.a.appdata.versions(target)}, "the state just replaced went")

    def test_a_version_chosen_by_a_wrong_clock(self) -> None:
        """37: the moment a version was chosen counts only where the clocks agree (gate: dates 70, a Hub 200 days behind)."""
        self.two_libraries()
        target = self.a.target(APP)
        with mock.patch.object(appdata, "MAX_FILE", 1 << 20):
            auto = next(row["id"] for row in self.a.appdata.versions(target) if row["automatic"])
            with mock.patch.object(self.a.appdata, "_clocks_agree", lambda: False):
                self.a.appdata.use_version(target, auto)
            self.assertFalse(self.a.appdata._versions(target)[auto]["sure"])

    def test_a_version_goes_90_days_after_it_was_seen(self) -> None:
        self.two_libraries()
        target = self.a.target(APP)
        with mock.patch.object(appdata, "targets", lambda _device="": {APP: target}):
            notice = self.a.appdata.overview()[0]["notice"]
            self.assertEqual((notice["kind"], notice["device"]), ("replaced", "Laptop"))
            later = time.time() + 4000 * 86400
            with mock.patch.object(self.a.appdata, "now", lambda: int(later)):
                self.a.appdata.prune_versions()
            self.assertEqual(len(self.a.appdata.versions(target)), 1, "nobody saw it")
            self.a.appdata.seen(APP, notice["id"])
            self.assertIsNone(self.a.appdata.overview()[0]["notice"])
            first, = self.a.appdata.versions(target)
            self.assertIsNone(first["until"])           # the newest one kept of a device never goes by itself
            time.sleep(1.1)
            self.library(self.a, "again a"), self.library(self.b, "again b"), self.used(self.a), self.used(self.b)
            self.sync(self.a, self.b, self.a)
            # 45 f, g: the rule of 90 days is the person's versions'; the state the second send replaced is an automatic one
            # (45 a), which goes by 45 d (its own test: test_app_state_kept), and the overview names whichever goes first.
            rows = self.a.appdata.versions(target)
            until = {row["id"]: row["until"] for row in rows if not row["automatic"]}
            self.assertAlmostEqual(until.pop(first["id"]), time.time() + 90 * 86400, delta=60)
            self.assertEqual(self.a.appdata.overview()[0]["until"], min(row["until"] for row in rows if row["until"]))
            for days, left in ((89, {first["id"], *until}), (4000, set(until))):
                with mock.patch.object(self.a.appdata, "now", lambda days=days: int(time.time()) + days * 86400):
                    self.a.appdata.prune_versions()
                self.assertEqual({row["id"] for row in self.a.appdata.versions(target) if not row["automatic"]}, left)

    def test_the_same_rows_in_another_file_are_no_change(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 1 << 20):
            self.library(self.a, "one", "two")
            self.sync(self.a, self.b)
            db = sqlite3.connect(self.b.target(APP).folder / "data/library", isolation_level=None)
            db.execute("CREATE TABLE gone(x)"), db.execute("DROP TABLE gone"), db.execute("VACUUM")
            db.close()
            head = self.a.engine.get(self.a.target(APP).zone, "head")[1]["snapshot"]
            self.sync(self.b, self.a)
            self.assertEqual(self.a.engine.get(self.a.target(APP).zone, "head")[1]["snapshot"], head)

    def test_a_large_database_stays_and_so_do_the_others(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        before = self.files(self.b)
        self.put(self.a, "data/lib.db", b"x" * 5000)
        self.put(self.a, "data/list", b"2")
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), before)
        self.assertEqual([self.b.appdata.info(APP)[key] for key in ("state", "reason")], ["held", "large-database"])

    def test_a_large_file_is_named_and_never_deleted(self) -> None:
        self.put(self.a, "data/list", b"1")
        film = self.put(self.a, "data/film", b"x" * 5000)
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), {"data/list": b"1"})
        self.put(self.b, "data/list", b"2")
        self.sync(self.b, self.a)
        self.assertEqual(self.files(self.a), {"data/list": b"2", "data/film": b"x" * 5000})
        with mock.patch.object(appdata, "targets", lambda _device="": {APP: self.b.target(APP)}):
            row, = self.b.appdata.overview()
            self.assertEqual([tuple(one)[0] for one in self.b.appdata.only_elsewhere(APP)], ["data/film"])
        self.assertEqual((row["status"], row["reason"], row["detail"]["count"], row["detail"]["size"]), ("held", "large-files", 1, 5000))
        film.unlink()                                   # by the person, where it was
        self.sync(self.a, self.b)
        self.assertNotIn("data/film", self.b.appdata.base_manifest(self.b.target(APP))["files"])

    def test_stopped_anywhere_nothing_is_lost(self) -> None:
        """Killed at each request and each rename of A's update, then started again."""
        for what in ("save", "upload", "rename"):
            for at in range(1, 9):
                with self.subTest(what=what, at=at):
                    for name in ("x", "y"):
                        self.put(self.a, "data/doc", f"{name} {what} {at}".encode())
                    self.sync(self.a, self.b, self.a)
                    self.put(self.a, "data/doc", f"a {what} {at}".encode()), self.put(self.b, "data/doc", f"b {what} {at}".encode())
                    self.used(self.a), self.used(self.b)
                    self.sync(self.b)
                    place, calls = (os, "rename") if what == "rename" else (self.a.engine, what), []
                    real = getattr(*place)

                    def killed(*args, real=real, **more):
                        calls.append(1)
                        if len(calls) >= at:
                            raise SystemExit
                        return real(*args, **more)
                    with mock.patch.object(*place, killed):
                        try:
                            self.sync(self.a)
                        except SystemExit:
                            pass
                    self.sync(self.a, self.b, self.a)
                    self.assertEqual(self.files(self.a), self.files(self.b))
                    target = self.a.target(APP)
                    every = {self.files(self.a)["data/doc"], *((self.a.appdata.open_version(target, row["id"]) / "data/doc").read_bytes()
                                                              for row in self.a.appdata.versions(target))}
                    self.assertLessEqual({f"{side} {what} {at}".encode() for side in "ab"}, every)

    # -- the place older versions use
    def older(self, device, name: str, data: bytes, opened: bool = True) -> None:
        """What a version before 3 does with a change: the folder in the old place, per file, in the old form."""
        target, engine = device.target(APP), device.engine
        zone = engine.zone(target.old_zone)["zone"]
        blob = list(engine.put_blob(zone, data))
        files = {"data": {"t": "d", "m": 0o755}, name: {"t": "f", "s": len(data), "mt": 1, "m": 0o644, "h": appdata.hashlib.sha256(data).hexdigest(),
                                                       "p": [blob + [0, len(data)]]}}
        manifest = device.appdata.store_manifest(zone, {"v": 2, "app": APP, "owner": target.owner, "files": files, "arch_files": {}, "dconf": {},
                                                        "device": "old-one", "created": 1}, None)
        engine.fetch(target.old_zone)
        self.assertTrue(engine.save(target.old_zone, "head", {"snapshot": manifest["_snapshot"], "manifest": manifest["_blobs"], "device": "old-one",
                                                              "owner": target.owner, "device_name": "Dell", "created": 1, "opened": opened})[0])

    def test_the_old_place_is_a_side_of_its_own(self) -> None:
        self.older(self.b, "data/list", b"from the old place")
        self.sync(self.a, self.b)                       # new here: it comes in, and goes to the new place
        self.assertEqual(self.files(self.b), {"data/list": b"from the old place"})
        self.assertTrue(self.a.engine.get(self.a.target(APP).zone, "head")[1])
        self.put(self.a, "data/list", b"newer")
        self.used(self.a)
        self.sync(self.a, self.b)
        self.older(self.b, "data/list", b"late")        # a device that wasn't updated, after months
        old = self.b.engine.get(self.b.target(APP).old_zone, "head")[1]["snapshot"]
        self.sync(self.a, self.b, self.a)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({"data/list": b"newer"},) * 2)
        target = self.a.target(APP)
        # 45 f, h: the person's version is the late one; the old place's state that "newer" replaced is kept automatically (45 a)
        self.assertEqual(sorted(((self.a.appdata.open_version(target, row["id"]) / "data/list").read_bytes(), row["automatic"]) for row in self.a.appdata.versions(target)),
                         [(b"from the old place", True), (b"late", False)])
        self.assertEqual(self.b.engine.get(target.old_zone, "head")[1]["snapshot"], old, "never written again")
        with mock.patch.object(self.a.appdata, "now", lambda: int(time.time()) + 91 * 86400):
            self.sync(self.a)
            self.assertIsNotNone(self.a.engine.zone(target.old_zone, create=False), "a device with an older Luma needs it")
            self.a.appdata.older_luma = lambda: False
            self.sync(self.a)
        self.a.engine.refresh_zones()
        self.assertIsNone(self.a.engine.zone(target.old_zone, create=False))
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), {"data/list": b"newer"})

    def test_both_places_have_an_owner(self) -> None:
        target = self.a.target(APP)
        self.assertEqual({device_data.type_of(target.zone), device_data.type_of(target.old_zone)}, {"app_data"})


if __name__ == "__main__":
    unittest.main()
