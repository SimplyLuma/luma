# SPDX-License-Identifier: Apache-2.0
"""Review of #710: files over the limit, sequences found by hand."""
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_big_files as big  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP = big.APP


class StaysTests(big.test_sync.Base):
    put, sync = big.BigFileTests.put, big.BigFileTests.sync

    def setUp(self) -> None:
        super().setUp()
        for patch in (mock.patch.object(appdata, "MAX_FILE", 1000), mock.patch.object(appdata, "dconf_paths", lambda _app: [])):
            patch.start()
            self.addCleanup(patch.stop)
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)

    def at(self, device, name):
        return device.target(APP).folder / name

    def killed_writer(self, path: Path, rows: int, size: int, checkpoint_first: bool = False) -> None:
        """A program that writes to a database and is killed: its -wal stays, as flatpak apps leave it."""
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-c", f"""
import sqlite3, os
db = sqlite3.connect({str(path)!r}, isolation_level=None)
db.execute('pragma journal_mode=wal'); db.execute('pragma wal_autocheckpoint=0')
db.execute('create table if not exists t(x)')
if {checkpoint_first}: db.execute('pragma wal_checkpoint(truncate)')
for i in range({rows}): db.execute('insert into t values (randomblob({size}))')
os._exit(0)"""], check=True)

    def large(self, device) -> list:
        """The large files this device keeps for versions."""
        return sorted(device.target(APP).folder.parent.glob(".*.luma-sync-large/*"))

    def test_the_accounts_log_beside_a_large_database(self) -> None:
        """A -wal of the account's small copy must not land beside this device's large database: SQLite replays it."""
        with mock.patch.object(appdata, "MAX_FILE", 100_000):
            theirs, mine = self.at(self.a, "data/lib.sqlite"), self.at(self.b, "data/lib.sqlite")
            self.killed_writer(theirs, 2, 500)
            self.sync(self.a, self.b)
            db = sqlite3.connect(mine)                                # B's app runs, grows it and closes: no -wal left
            db.executemany("insert into t values (?)", [(b"precious" * 60,) for _ in range(400)])
            db.commit(), db.close()
            self.assertGreater(mine.stat().st_size, 100_000)
            self.assertFalse(mine.with_name("lib.sqlite-wal").exists())
            time.sleep(0.01)
            self.killed_writer(theirs, 3, 500)                        # A writes too, its -wal changes
            self.sync(self.a, self.b)
            kept, = self.large(self.b)                                # B's whole library went with B's version
            db = sqlite3.connect(kept)
            try:
                count = db.execute("select count(*) from t where x = ?", (b"precious" * 60,)).fetchone()[0]
                check = db.execute("pragma integrity_check").fetchone()[0]
            except sqlite3.DatabaseError as error:
                count, check = 0, str(error)
            db.close()
            self.assertEqual((count, check[:60]), (400, "ok"))

    def test_the_accounts_log_stays_on_the_others(self) -> None:
        """B's large database without a -wal doesn't delete the -wal of the copy the account keeps for the others."""
        with mock.patch.object(appdata, "MAX_FILE", 100_000):
            theirs, mine = self.at(self.a, "data/lib.sqlite"), self.at(self.b, "data/lib.sqlite")
            self.killed_writer(theirs, 2, 500)
            self.sync(self.a, self.b)
            before = sqlite3.connect(f"file:{theirs}?mode=ro", uri=True).execute("select count(*) from t").fetchone()[0]
            self.assertEqual(before, 2)
            db = sqlite3.connect(mine)
            db.executemany("insert into t values (?)", [(bytes(500),) for _ in range(400)])
            db.commit(), db.close()
            self.sync(self.b, self.a)
            self.assertTrue(theirs.with_name("lib.sqlite-wal").exists())

    def test_deleting_a_large_file_the_account_never_had(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        mine = self.put(self.b, "data/disk", b"x" * 5000)
        theirs = self.put(self.a, "data/disk", b"another file, made on A")
        self.sync(self.a, self.b)
        self.assertEqual(mine.read_bytes(), b"another file, made on A")     # one state, whole
        kept, = self.large(self.b)
        self.assertEqual(kept.stat().st_size, 5000)
        mine.unlink()
        self.sync(self.b, self.a)
        self.assertFalse(theirs.exists())                                   # deleted by hand, after it had arrived
        self.assertTrue(kept.exists())

    def test_shrinking_over_a_change_never_seen(self) -> None:
        self.put(self.a, "data/disk", b"v1")
        self.sync(self.a, self.b)
        mine = self.put(self.b, "data/disk", b"x" * 5000)
        time.sleep(0.01)
        self.put(self.a, "data/disk", b"A's work")
        self.sync(self.a, self.b)
        self.assertEqual(mine.read_bytes(), b"A's work")
        self.assertEqual([p.read_bytes() for p in self.large(self.b)], [b"x" * 5000])

    def test_a_log_made_during_the_update(self) -> None:
        self.put(self.a, "data/lib.db", b"1")
        self.sync(self.a, self.b)
        self.put(self.a, "data/lib.db", b"22")
        self.sync(self.a)
        real = self.b.appdata._assemble

        def assemble(*args) -> None:
            self.put(self.b, "data/lib.db-wal", b"B's log")
            real(*args)
        with mock.patch.object(self.b.appdata, "_assemble", assemble):
            try:
                self.sync(self.b)
            except appdata.SnapshotAborted:
                pass
        self.assertFalse(self.at(self.b, "data/lib.db").read_bytes() == b"22" and self.at(self.b, "data/lib.db-wal").exists())

    def test_a_link_out_of_the_folder(self) -> None:
        """A Wine prefix's dosdevices/z: -> / (or any absolute link): other devices drop it, nobody deleted it here."""
        self.put(self.a, "data/list", b"1")
        link = self.at(self.a, "data/prefix/dosdevices/z:")
        link.parent.mkdir(parents=True)
        link.symlink_to("/")
        self.sync(self.a, self.b)
        self.put(self.b, "data/list", b"22")
        self.sync(self.b, self.a)
        self.assertTrue(link.is_symlink())

    def test_a_data_folder_on_another_drive(self) -> None:
        """B keeps ``data`` elsewhere, behind a link: B goes on syncing the rest, its files stay out of it, and A keeps A's."""
        drive = self.root / "drive"
        drive.mkdir()
        (drive / "list").write_bytes(b"B's own")
        self.put(self.a, "data/list", b"1")
        self.put(self.a, "data/deep/two", b"2")
        self.at(self.a, "data/empty").mkdir()
        self.at(self.a, "data/to").symlink_to("list")
        link = self.at(self.b, "data")
        link.parent.mkdir(parents=True)
        link.symlink_to(drive)
        self.sync(self.a, self.b)                                  # B joins: the account's state first
        for number in range(3):
            self.put(self.b, "config/b", b"b%d" % number)
            self.put(self.a, "config/a", b"a%d" % number)
            self.put(self.a, "data/list", b"list %d" % number)
            self.sync(self.a, self.b, self.a, self.b)
            self.assertEqual(self.at(self.b, "config/a").read_bytes(), b"a%d" % number)
            self.assertEqual(self.at(self.a, "config/b").read_bytes(), b"b%d" % number)
        self.assertTrue(link.is_symlink())
        self.assertEqual({p.name: p.read_bytes() for p in drive.iterdir()}, {"list": b"B's own"})
        self.assertEqual(self.at(self.a, "data/list").read_bytes(), b"list 2")
        self.assertEqual(self.at(self.a, "data/deep/two").read_bytes(), b"2")
        self.assertTrue(self.at(self.a, "data/empty").is_dir())
        self.assertTrue(self.at(self.a, "data/to").is_symlink())
        link.unlink()                                              # B gives the link up: what never arrived comes now
        self.sync(self.b, self.a)
        for device in (self.a, self.b):
            self.assertEqual(self.at(device, "data/list").read_bytes(), b"list 2")
            self.assertEqual(self.at(device, "data/deep/two").read_bytes(), b"2")
            self.assertTrue(self.at(device, "data/empty").is_dir())
            self.assertTrue(self.at(device, "data/to").is_symlink())

    def test_a_synced_folder_that_moves_to_another_drive(self) -> None:
        """The person moves ``data`` away and puts a link there: the other devices keep theirs; moved back, all goes on."""
        mine = self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        here, drive = self.at(self.b, "data"), self.root / "drive"
        here.rename(drive)
        here.symlink_to(drive)
        self.put(self.b, "config/b", b"b")
        self.sync(self.b, self.a)
        self.assertEqual(mine.read_bytes(), b"1")
        self.assertEqual(self.at(self.a, "config/b").read_bytes(), b"b")
        self.put(self.a, "data/list", b"A's newer")
        self.sync(self.a, self.b)
        self.assertEqual((drive / "list").read_bytes(), b"1", "never written through the link")
        here.unlink()
        drive.rename(here)
        self.sync(self.b, self.a)
        self.assertEqual(mine.read_bytes(), b"A's newer")
        self.assertEqual((here / "list").read_bytes(), b"A's newer")

    def test_a_kept_copy_is_not_put_back_through_a_link(self) -> None:
        self.put(self.b, "data/list", b"1")
        target, drive = self.b.target(APP), self.root / "drive"
        self.b.appdata.keep_version(target, "data/list", target.folder / "data/list", "Laptop")
        label = self.b.appdata.kept_versions(APP)[0]["label"]
        (target.folder / "data").rename(drive)
        (target.folder / "data").symlink_to(drive)
        (drive / "list").write_bytes(b"outside")
        with self.assertRaises(appdata.SnapshotAborted):
            self.b.appdata.use_version(target, label)
        self.assertEqual((drive / "list").read_bytes(), b"outside")
        self.assertEqual([v["label"] for v in self.b.appdata.kept_versions(APP)], [label], "the copy is still kept")

    def test_a_link_out_of_the_folder_in_a_files_place(self) -> None:
        mine = self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        outside = self.root / "elsewhere"
        outside.write_bytes(b"outside")
        here = self.at(self.b, "data/list")
        here.unlink()
        here.symlink_to(outside)
        self.put(self.b, "data/b", b"b")
        self.sync(self.b, self.a)
        self.put(self.a, "data/list", b"22")
        self.sync(self.a, self.b, self.a)
        self.assertEqual(mine.read_bytes(), b"22")
        self.assertTrue(here.is_symlink())
        self.assertEqual(outside.read_bytes(), b"outside")
        self.assertEqual(self.at(self.a, "data/b").read_bytes(), b"b")

    def test_a_never_sync_list_that_differs(self) -> None:
        """B syncs less than A (a newer Luma, or the app's own list there): A's files aren't deleted, whoever changes what."""
        self.put(self.a, "data/list", b"1")
        mine = self.put(self.a, "data/index/one", b"one")
        self.sync(self.a, self.b)
        self.b.appdata.patterns = [*self.b.appdata.patterns, "index"]
        for number in range(3):
            self.put(self.b, "data/list", b"b%d" % number)
            self.sync(self.b, self.a, self.b)
            self.put(self.a, "data/own", b"a%d" % number)
            self.put(self.b, "data/theirs", b"b%d" % number)
            self.sync(self.b, self.a, self.b, self.a)
        self.assertEqual(mine.read_bytes(), b"one")
        self.assertEqual(self.at(self.a, "data/theirs").read_bytes(), b"b2")
        self.assertEqual(self.at(self.b, "data/own").read_bytes(), b"a2")
        self.assertEqual(self.at(self.b, "data/index/one").read_bytes(), b"one")       # B's own copy, as it was
        mine.unlink()
        mine.parent.rmdir()
        self.put(self.b, "data/list", b"last")
        self.sync(self.a, self.b, self.a)
        self.assertFalse(mine.exists())                                                 # deleted by the person

    def test_a_third_device_that_never_had_the_file(self) -> None:
        c = self.device("Third")
        self.joined(self.a, c)
        self.put(self.a, "data/list", b"1")
        self.b.appdata.patterns = [*self.b.appdata.patterns, "index"]
        mine = self.put(self.a, "data/index/one", b"one")
        self.sync(self.a, self.b)
        self.put(self.b, "data/list", b"b")
        self.sync(self.b, c)
        self.assertEqual(self.at(c, "data/index/one").read_bytes(), b"one", "it gets it, though the state came from B")
        self.put(c, "data/list", b"cc")
        self.sync(c, self.a)
        self.assertEqual(mine.read_bytes(), b"one")
        self.assertFalse(self.at(self.b, "data/index").exists(), "never lands on B")

    def test_a_never_sync_list_that_grows_and_shrinks_again(self) -> None:
        self.put(self.a, "data/index/one", b"one")
        self.sync(self.a, self.b)
        patterns = self.b.appdata.patterns
        self.b.appdata.patterns = [*patterns, "index"]
        self.put(self.b, "data/index/one", b"B's own")
        self.put(self.a, "data/index/one", b"A's new one")
        self.sync(self.b, self.a, self.b)
        self.assertEqual(self.at(self.b, "data/index/one").read_bytes(), b"B's own")
        self.b.appdata.patterns = patterns
        self.sync(self.b, self.a)
        everywhere = [p.read_bytes() for d in (self.a, self.b) for p in (self.at(d, "data/index/one"),
                      *(d.appdata.open_version(d.target(APP), row["id"]) / "data/index/one" for row in d.appdata.versions(d.target(APP)))) if p.exists()]
        self.assertIn(b"B's own", everywhere)
        self.assertIn(b"A's new one", everywhere)

    def test_a_never_sync_list_that_differs_and_a_deletion(self) -> None:
        self.put(self.a, "data/list", b"1")
        theirs = self.put(self.a, "data/one", b"one")
        self.sync(self.a, self.b)
        self.b.appdata.patterns = [*self.b.appdata.patterns, "index"]
        self.at(self.b, "data/one").unlink()
        self.sync(self.b, self.a)
        self.assertFalse(theirs.exists(), "a file that does sync there was deleted there")

    def test_an_abort_that_repeats(self) -> None:
        """A folder that can't be applied: nothing may pile up, cycle after cycle."""
        self.put(self.a, "data/list", b"1")
        self.put(self.a, "data/both", b"1")
        self.sync(self.a, self.b)
        self.put(self.b, "data/images/disk", b"x" * 5000)
        self.put(self.b, "data/both", b"bb")
        self.put(self.a, "data/both", b"aaa")
        self.put(self.a, "data/images", b"a file")
        self.sync(self.a)
        stamps = iter(f"2026121{n}-0101" for n in range(10))
        real = time.strftime
        blobs = []
        for _ in range(4):
            stamp = next(stamps)
            with mock.patch.object(appdata.time, "strftime", lambda f, *a: stamp if f == "%Y%m%d-%H%M" else real(f, *a)):
                try:
                    self.sync(self.b)
                except appdata.SnapshotAborted:
                    pass
            blobs.append(sum(1 for p in self.b.appdata.versions_root.rglob("*") if p.is_file()))
        self.assertEqual(blobs[0], blobs[-1])


if __name__ == "__main__":
    import unittest
    unittest.main()
