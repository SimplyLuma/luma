# SPDX-License-Identifier: Apache-2.0
"""Adversarial review 1: data loss and wrong states in app data sync (bc44e060)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_appdata_one_state as one  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP = one.APP
DAY = 86400


class ReviewTests(one.OneStateTests):
    def kept(self, device, automatic: bool = True) -> list[dict]:
        """``automatic`` False: the person's versions alone (45 f)."""
        out = []
        for row in device.appdata.versions(device.target(APP)):
            if row["automatic"] and not automatic:
                continue
            place = device.appdata.open_version(device.target(APP), row["id"])
            out.append({p.relative_to(place).as_posix(): p.read_bytes() for p in place.rglob("*") if p.is_file()})
        return out

    def everywhere(self) -> list[dict]:
        return [self.files(self.a), self.files(self.b), *self.kept(self.a)]

    def small(self) -> None:
        patch = mock.patch.object(appdata, "MAX_FILE", 1 << 20)
        patch.start()
        self.addCleanup(patch.stop)

    def reinstall(self, same: bytes, new_inode: bool = True):
        """flatpak uninstall --delete-data, installed again, opened once: the app makes a fresh library."""
        self.small()
        self.library(self.a, "years of work")
        self.put(self.a, "data/saves/1", b"save")
        self.put(self.a, "data/static", same)           # what the app writes the same at every first start
        self.sync(self.a, self.b)
        before = self.files(self.a)
        folder = self.b.target(APP).folder
        away = folder.with_name("gone")
        folder.rename(away)                              # its inode isn't used again (btrfs)
        self.library(self.b)
        self.put(self.b, "data/static", same)
        self.used(self.b)
        self.sync(self.b, self.a, self.b)
        return before

    def test_reinstalled_with_nothing_the_same(self) -> None:
        before = self.reinstall_control()
        self.assertEqual(self.files(self.a), before)

    def reinstall_control(self):
        self.small()
        self.library(self.a, "years of work")
        self.put(self.a, "data/saves/1", b"save")
        self.sync(self.a, self.b)
        before = self.files(self.a)
        folder = self.b.target(APP).folder
        folder.rename(folder.with_name("gone"))
        self.library(self.b)
        self.used(self.b)
        self.sync(self.b, self.a, self.b)
        return before

    def test_reinstalled_with_one_static_file(self) -> None:
        before = self.reinstall(b"the same at every first start")
        self.assertEqual(self.files(self.a), before, "the reinstalled app's fresh folder replaced the other device's")

    def test_reinstalled_with_one_empty_file(self) -> None:
        before = self.reinstall(b"")
        self.assertEqual(self.files(self.a), before)

    def test_first_sync_of_two_used_libraries_has_a_notice(self) -> None:
        """Both computers were used for years before Sync (or this version) counted uses: the replaced one hears of it."""
        self.small()
        self.library(self.a, "a1", "a2")
        self.library(self.b, "b1", "b2", "b3")
        self.put(self.b, "data/saves/1", b"b")
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), self.files(self.a))
        row, = self.b.appdata.versions(self.b.target(APP))
        self.assertFalse(row["seen"], "nobody has been told, and the version counts as seen")

    def test_a_version_kept_again_has_its_90_days(self) -> None:
        self.small()
        self.library(self.a, "x")
        self.put(self.a, "data/doc", b"X")
        self.sync(self.a, self.b)
        x = self.files(self.a)
        # X and Y conflict; Y wins, X is kept and its notice seen
        self.library(self.a, "xx"); self.used(self.a); x = self.files(self.a)
        self.library(self.b, "yy"); self.used(self.b)
        self.sync(self.a, self.b, self.a)
        target = self.a.target(APP)
        first, = (r for r in self.a.appdata.versions(target) if not r["automatic"])      # 45 f: the person's; "x" is automatic (45 a)
        self.a.appdata.seen(target, first["id"])
        self.a.appdata.use_version(target, first["id"])  # X is in use again ...
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), x)
        real = self.a.appdata.now()
        later = real + 200 * DAY                         # ... for 200 days; then a conflict replaces X, unchanged since
        for device in (self.a, self.b):
            patch = mock.patch.object(device.appdata, "now", lambda: later)
            patch.start(); self.addCleanup(patch.stop)
        # a newer kept version of the same device
        self.library(self.a, "w"); self.used(self.a)
        self.library(self.b, "z"); self.used(self.b)
        self.sync(self.a, self.b, self.a)
        # the person picks X again, then another one: X is replaced today
        self.a.appdata.use_version(target, first["id"]); self.sync(self.a, self.b)
        self.assertEqual(self.files(self.a), x)
        other = next(r for r in self.a.appdata.versions(target) if not r["automatic"])     # 45 f: one the person chooses
        self.a.appdata.use_version(target, other["id"]); self.sync(self.a, self.b)
        row, = [r for r in self.a.appdata.versions(target) if r["id"] == first["id"]]
        self.assertTrue(row["until"] is None or row["until"] > later, f"replaced today, gone {(later - (row['until'] or 0)) // DAY} days ago")

    def test_large_file_of_one_account_survives_the_other_accounts_tidying(self) -> None:
        """A kept version's large file is only on this device. Another account signs in here and tidies up."""
        self.put(self.a, "data/doc", b"1"); self.sync(self.a, self.b)
        self.put(self.a, "data/movie", b"m" * 5000); self.put(self.a, "data/doc", b"from a"); self.used(self.a)
        self.put(self.b, "data/doc", b"from b"); self.used(self.b)
        self.sync(self.a, self.b, self.a)
        place = self.a.appdata._large_place(self.a.target(APP))
        self.assertEqual([p.read_bytes() for p in place.glob("*")], [b"m" * 5000])       # with a's kept version
        mine, self.account = self.account, "another-account"
        c, other = self.device("Desktop2"), self.device("Phone")
        other.account.setup(other.account.begin_setup().entropy)
        self.joined(other, c)
        self.account = mine
        self.put(other, "data/doc", b"of the other account"); self.sync(other)
        c.target = self.a.target                                    # the same computer, signed in to the other account
        c.appdata.versions_root = self.a.appdata.versions_root
        c.local.put("foreign:app_data", [APP])
        self.sync(c); self.sync(c)
        self.assertEqual(self.files(c)["data/doc"], b"of the other account")
        with mock.patch.object(appdata, "targets", lambda _d="": {APP: c.target(APP)}):
            c.appdata.prune_versions()                              # once a day
        self.assertEqual([p.read_bytes() for p in place.glob("*")], [b"m" * 5000], "the only copy of the first account's file is gone")

    def test_power_cut_after_a_take(self) -> None:
        """Nothing a take writes is fsynced, and the old folder is deleted at once. A power cut some seconds later leaves new
        files with their names, times and no contents (delayed allocation: btrfs, ext4, xfs). What then?"""
        self.small()
        self.library(self.a, "one"); self.put(self.a, "data/doc", b"first"); self.sync(self.a, self.b)
        self.library(self.a, "two"); self.put(self.a, "data/doc", b"second"); self.used(self.a); self.sync(self.a)
        good, durable = self.files(self.a), set()
        fsync, sync_tree = os.fsync, appdata.sync_tree

        def synced(folder):                             # syncfs on Linux: all that is in it at this moment
            sync_tree(folder)
            durable.update(path.lstat().st_ino for path in folder.rglob("*"))
        with mock.patch.object(appdata, "sync_tree", synced), mock.patch.object(os, "fsync", lambda fd: (durable.add(os.fstat(fd).st_ino), fsync(fd))[1]), \
                mock.patch.object(os, "sync", lambda: durable.add("all")):
            self.sync(self.b)
        self.assertEqual(self.files(self.b), good)
        for path in self.b.target(APP).folder.rglob("*"):
            info = path.stat()
            if path.is_file() and info.st_ino not in durable and "all" not in durable:
                os.truncate(path, 0); os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.sync(self.b, self.a, self.b)
        self.assertIn(good, self.everywhere(), "empty files went to every device, and the state before is nowhere")

    def test_reset_in_the_same_inode(self) -> None:
        """Uninstalled with its data and installed again on a file system that gives the folder its old inode (ext4)."""
        self.small()
        self.library(self.a, "years of work"); self.put(self.a, "data/saves/1", b"save"); self.sync(self.a, self.b)
        before, folder = self.files(self.a), self.b.target(APP).folder
        shutil.rmtree(folder / "data")
        self.library(self.b); self.used(self.b)
        self.sync(self.b, self.a, self.b)
        self.assertIn(before, self.everywhere(), "the library is nowhere any more")

    def test_reinstalled_says_so(self) -> None:
        before = self.reinstall(b"")
        self.assertIn(before, self.everywhere())
        rows = self.a.appdata.versions(self.a.target(APP))
        self.assertTrue([r for r in rows if not r["seen"]], "kept, but nobody is told")

    def test_version_kept_again_is_tidied_away(self) -> None:
        with mock.patch.object(self, "assertTrue", lambda *_a: None):
            self.test_a_version_kept_again_has_its_90_days()
        target = self.a.target(APP)
        with mock.patch.object(appdata, "targets", lambda _d="": {APP: target}):
            now = self.kept(self.a, automatic=False)     # 45 f; automatic ones go by their age (45 d, test_app_state_kept)
            self.a.appdata.prune_versions()
        gone = [v for v in now if v not in self.everywhere()]
        self.assertEqual(gone, [], "in use until a moment ago, and nowhere now")

    def test_merged_on_one_device_is_merged(self) -> None:
        """The app on A merged the other state and said so, and B has the merged state. B's app mustn't merge it again: what
        was deleted since comes back, what adds up (play time) counts twice."""
        self.small()
        self.two_libraries()
        offered = self.a.appdata.other_state(self.a.target(APP))
        self.library(self.a, "from a"); self.put(self.a, "data/only from a", b"1"); self.used(self.a)
        self.a.appdata.merged(self.a.target(APP), offered["id"])
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), self.files(self.a))
        self.assertIsNone(self.b.appdata.other_state(self.b.target(APP)), "offered once more, on the other device")

    def test_what_the_person_turned_down_is_not_offered(self) -> None:
        """"Use This Version": the state the person just left must not be merged back in by the app at its next start."""
        self.small()
        self.two_libraries()
        target = self.a.target(APP)
        row = self.a.appdata.versions(target)[0]
        left = self.files(self.a)
        self.a.appdata.use_version(target, row["id"]); self.sync(self.a, self.b)
        offered = self.a.appdata.other_state(target)
        if offered:
            place = self.a.appdata.open_version(target, offered["id"])
            self.assertNotEqual({p.relative_to(place).as_posix(): p.read_bytes() for p in place.rglob("*") if p.is_file()}, left)

    def test_rowids_are_content(self) -> None:
        self.small()
        folder = self.a.target(APP).folder / "data"
        folder.mkdir(parents=True)
        path = folder / "lib.db"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE games(name)")
            db.execute("INSERT INTO games(rowid,name) VALUES(1,'one')")
        db.close()
        (folder / "save-1").write_bytes(b"save")
        self.sync(self.a, self.b)
        with sqlite3.connect(path) as db:
            db.execute("UPDATE games SET rowid=7")       # the app names its files by rowid
        db.close()
        self.sync(self.a, self.b)
        with sqlite3.connect(self.b.target(APP).folder / "data/lib.db") as db:
            self.assertEqual(db.execute("SELECT rowid FROM games").fetchall(), [(7,)])
        db.close()

    def test_settings_that_lost_are_kept(self) -> None:
        """Two devices changed the same settings (dconf): the last used wins, the others are kept (design)."""
        store = {}
        here = []
        with mock.patch.object(appdata, "dconf_paths", lambda _a: ["/" + APP.replace(".", "/") + "/"]), \
                mock.patch.object(appdata, "dconf_dump", lambda p: store.get(here[0], "")), \
                mock.patch.object(appdata, "dconf_state", lambda p: store.get(here[0], "")), \
                mock.patch.object(appdata, "dconf_load", lambda p, text: store.__setitem__(here[0], text)):
            def sync(*names):
                for name in names:
                    here[:] = [name]
                    self.sync(getattr(self, name))
            store.update(a="[/]\nk=0\n")
            self.a.target(APP).folder.mkdir(parents=True); self.b.target(APP).folder.mkdir(parents=True)
            sync("a", "b")
            self.assertIn("k=0", store["b"])
            store["a"] = "[/]\nk='mine'\n"; self.used(self.a)
            store["b"] = "[/]\nk='theirs'\n"; self.used(self.b)
            sync("a", "b", "a")
            self.assertIn("theirs", store["a"])
            here[:] = ["a"]
            self.assertTrue(self.a.appdata.versions(self.a.target(APP)), "the other settings aren't kept")


del one.OneStateTests
if __name__ == "__main__":
    unittest.main()
