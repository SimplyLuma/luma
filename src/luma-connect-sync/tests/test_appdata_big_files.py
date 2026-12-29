# SPDX-License-Identifier: Apache-2.0
"""What a snapshot leaves out on this device is never deleted by another device's update."""
from __future__ import annotations

import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP = "org.example.Boxes"


class BigFileTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        for patch in (mock.patch.object(appdata, "MAX_FILE", 1000), mock.patch.object(appdata, "dconf_paths", lambda _app: [])):
            patch.start()
            self.addCleanup(patch.stop)
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)

    def put(self, device, name: str, data: bytes) -> Path:
        path = device.target(APP).folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def sync(self, *devices) -> None:
        for device in devices:
            device.appdata.sync_app(device.target(APP), quiet=True)

    def test_only_the_apps_own_file_system_is_waited_for(self) -> None:
        self.put(self.a, "data/one", b"1")
        self.sync(self.a, self.b)
        with mock.patch.object(appdata.os, "sync", side_effect=AssertionError("every drive")), \
                mock.patch.object(appdata, "write_out", wraps=appdata.write_out) as written:
            self.put(self.a, "data/one", b"2")
            self.sync(self.a, self.b)
        self.assertTrue(written.called)
        self.assertEqual((self.b.target(APP).folder / "data/one").read_bytes(), b"2")
        with self.assertRaises(OSError):
            appdata.write_out(self.b.target(APP).folder / "data/none")

    def test_another_devices_update(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        disk = self.put(self.b, "data/images/disk", b"x" * 5000)
        os.utime(disk, (1, 1))
        self.put(self.a, "data/list", b"22")
        self.sync(self.a, self.b)
        self.assertEqual((self.b.target(APP).folder / "data/list").read_bytes(), b"22")
        self.assertEqual(disk.read_bytes(), b"x" * 5000)
        self.assertEqual(disk.stat().st_mtime, 1)

    def test_both_changed(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        disk = self.put(self.b, "data/images/disk", b"x" * 5000)
        self.put(self.b, "data/own", b"b")
        self.put(self.a, "data/list", b"22")
        self.sync(self.a, self.b, self.a)
        self.assertEqual(disk.read_bytes(), b"x" * 5000)
        self.assertEqual((self.a.target(APP).folder / "data/own").read_bytes(), b"b")

    def test_a_file_that_grew_past_the_limit(self) -> None:
        disk = self.put(self.a, "data/disk", b"small")
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        theirs = self.b.target(APP).folder / "data/disk"
        theirs.write_bytes(b"y" * 5000)
        self.put(self.a, "data/list", b"22")
        self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual(theirs.read_bytes(), b"y" * 5000)
        self.assertTrue(disk.exists())

        self.assertEqual(disk.read_bytes(), b"small")                  # what the account had stays for the others

    def ready(self) -> Path:
        """Both have the app; the next update from A is ready for B. Returns B's folder."""
        self.put(self.a, "data/list", b"1")
        self.put(self.a, "data/sub/one", b"one")
        self.sync(self.a, self.b)
        self.put(self.a, "data/list", b"22")
        return self.b.target(APP).folder

    def stopped(self, at: int) -> None:
        """The service is killed at B's rename number ``at``: nothing after it runs."""
        rename, calls = os.rename, []

        def killed(*args):
            calls.append(1)
            if len(calls) >= at:
                raise SystemExit
            return rename(*args)
        with mock.patch.object(appdata.os, "rename", killed), mock.patch.object(appdata.shutil, "rmtree", lambda *_a, **_k: None), \
                mock.patch.object(appdata.AppData, "_recover", lambda *_a: None), self.assertRaises(SystemExit):
            self.sync(self.b)

    def test_an_update_that_stops(self) -> None:
        for at in (1, 2, 3):                    # before the swap, in the middle, before the cache moves over
            with self.subTest(at=at):
                folder = self.ready()
                self.put(self.b, "cache/page", b"page")
                disk = self.put(self.b, "data/images/disk", b"x" * 5000)
                self.sync(self.a)
                self.stopped(at)
                self.assertEqual(folder.exists(), at != 2)
                self.sync(self.b)
                self.assertEqual(disk.read_bytes(), b"x" * 5000)
                self.assertEqual((folder / "data/list").read_bytes(), b"22")
                self.assertEqual((folder / "data/sub/one").read_bytes(), b"one")
                self.assertEqual((folder / "cache/page").read_bytes(), b"page")
                self.assertEqual([path.name for path in folder.parent.iterdir() if "luma-sync-old" in path.name], [])

    def test_a_folder_that_never_syncs_and_cant_be_read(self) -> None:
        folder = self.ready()
        self.put(self.b, "cache/page", b"page")
        os.chmod(folder / "cache", 0)
        self.sync(self.a, self.b)
        self.assertEqual((folder / "data/list").read_bytes(), b"22")
        self.assertEqual(stat.S_IMODE((folder / "cache").stat().st_mode), 0)
        os.chmod(folder / "cache", 0o700)
        self.assertEqual((folder / "cache/page").read_bytes(), b"page")

    def test_a_folder_that_never_syncs_in_a_read_only_one(self) -> None:
        folder = self.ready()
        self.put(self.b, "data/sub/GPUCache/page", b"page")
        os.chmod(folder / "data/sub", 0o500)
        self.sync(self.a, self.b)
        self.assertEqual((folder / "data/list").read_bytes(), b"22")
        self.assertEqual((folder / "data/sub/GPUCache/page").read_bytes(), b"page")
        self.assertEqual([path.name for path in folder.parent.iterdir() if "luma-sync" in path.name], [])

    def test_a_folder_that_never_syncs_moves_whole(self) -> None:
        folder = self.ready()
        for number in range(300):
            self.put(self.b, f"cache/{number}", b"page")
        self.sync(self.a)
        link, links = os.link, []
        with mock.patch.object(appdata.os, "link", lambda *a, **k: (links.append(a), link(*a, **k))):
            self.sync(self.b)
        self.assertEqual((len(links), len(list((folder / "cache").iterdir()))), (0, 300))

    def test_the_app_opened_after_an_update_that_stopped(self) -> None:
        folder = self.ready()
        self.sync(self.a)
        self.stopped(2)
        self.put(self.b, "data/fresh", b"fresh")
        self.sync(self.b, self.a)
        self.assertEqual((folder / "data/sub/one").read_bytes(), b"one")       # not read as deleted
        self.assertEqual((self.a.target(APP).folder / "data/sub/one").read_bytes(), b"one")

    def test_every_reason_to_stay(self) -> None:
        folder = self.ready()
        self.put(self.b, "data/images/disk", b"x" * 5000)                       # too large
        self.put(self.b, "cache/page", b"page")                                 # excluded
        self.put(self.b, "data/deep/GPUCache/page", b"deep")                       # excluded below
        os.mkfifo(folder / "data/pipe")                                         # neither file, folder nor link
        os.chmod(folder / "data/deep", 0o750)
        self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual((folder / "data/list").read_bytes(), b"22")
        self.assertEqual((folder / "data/images/disk").read_bytes(), b"x" * 5000)
        self.assertEqual((folder / "cache/page").read_bytes(), b"page")
        self.assertEqual((folder / "data/deep/GPUCache/page").read_bytes(), b"deep")
        self.assertFalse((self.a.target(APP).folder / "data/deep/GPUCache").exists())
        self.assertFalse((self.a.target(APP).folder / "cache").exists())
        self.assertTrue((folder / "data/pipe").is_fifo())
        self.assertEqual(stat.S_IMODE((folder / "data/deep").stat().st_mode), 0o750)

    def test_a_reason_added_later(self) -> None:
        folder, walk = self.ready(), appdata.walk
        self.put(self.b, "data/odd", b"odd")

        def without(*args):
            return ((rel, info) for rel, info in walk(*args) if rel != "data/odd")
        with mock.patch.object(appdata, "walk", without):
            self.sync(self.a, self.b)
        self.assertEqual((folder / "data/list").read_bytes(), b"22")
        self.assertEqual((folder / "data/odd").read_bytes(), b"odd")

    @unittest.skipIf(os.geteuid() == 0, "root reads every folder")
    def test_a_folder_that_cant_be_read(self) -> None:
        folder = self.ready()
        os.chmod(folder / "data/sub", 0)
        try:
            self.sync(self.a)
            with self.assertRaises(appdata.SnapshotAborted):
                self.sync(self.b)
        finally:
            os.chmod(folder / "data/sub", 0o700)
        self.assertEqual((folder / "data/sub/one").read_bytes(), b"one")
        self.sync(self.b, self.a)
        self.assertEqual((folder / "data/list").read_bytes(), b"22")
        self.assertEqual((self.a.target(APP).folder / "data/sub/one").read_bytes(), b"one")

    def test_the_folder_of_an_excluded_file_went(self) -> None:
        folder, theirs = self.ready(), self.a.target(APP).folder / "data/sub"
        self.put(self.b, "data/sub/GPUCache/page", b"page")
        (theirs / "one").unlink()
        theirs.rmdir()
        self.sync(self.a, self.b)
        self.assertEqual([path.name for path in (folder / "data/sub").iterdir()], ["GPUCache"])
        self.assertEqual((folder / "data/sub/GPUCache/page").read_bytes(), b"page")

    def test_the_folder_of_an_excluded_file_is_a_file_now(self) -> None:
        folder, theirs = self.ready(), self.a.target(APP).folder / "data/sub"
        self.put(self.b, "data/sub/GPUCache/page", b"page")
        (theirs / "one").unlink()
        theirs.rmdir()
        theirs.write_bytes(b"a file")
        self.sync(self.a)
        for _again in range(2):
            with self.assertRaises(appdata.SnapshotAborted):
                self.sync(self.b)
            self.assertEqual((folder / "data/sub/GPUCache/page").read_bytes(), b"page")
            self.assertEqual((folder / "data/sub/one").read_bytes(), b"one")        # the state it had, whole
            self.assertEqual((folder / "data/list").read_bytes(), b"1")
        (folder / "data/sub/GPUCache/page").unlink()
        (folder / "data/sub/GPUCache").rmdir()
        self.sync(self.b)
        self.assertEqual((folder / "data/sub").read_bytes(), b"a file")

    def test_over_the_budget_in_between(self) -> None:
        folder = self.ready()
        self.sync(self.a)
        for number in range(6):
            self.put(self.b, f"data/part{number}", b"p" * 900)
        with mock.patch.object(appdata, "BUDGET", 4000):
            self.sync(self.b)
            self.assertEqual(len(list((folder / "data").glob("part*"))), 6)
        self.sync(self.b)
        self.assertEqual(len(list((folder / "data").glob("part*"))), 6)
        self.assertEqual((folder / "data/list").read_bytes(), b"22")

    def test_a_link_that_is_refused(self) -> None:
        folder = self.ready()
        self.put(self.b, "data/images/disk", b"x" * 5000)
        self.sync(self.a)
        with mock.patch.object(appdata.os, "link", side_effect=PermissionError(1, "no")), self.assertRaises(appdata.SnapshotAborted):
            self.sync(self.b)
        self.assertEqual((folder / "data/list").read_bytes(), b"1")
        self.assertEqual((folder / "data/images/disk").read_bytes(), b"x" * 5000)
        self.assertEqual([path.name for path in folder.parent.iterdir() if "luma-sync" in path.name], [])

    def test_a_log_from_the_other_device_beside_a_large_database(self) -> None:
        self.put(self.a, "data/big.sqlite3", b"d")
        self.sync(self.a, self.b)
        base = self.put(self.b, "data/big.sqlite3", b"d" * 5000)
        self.put(self.a, "data/big.sqlite3-wal", b"w")
        self.sync(self.a, self.b, self.a)
        self.assertEqual(base.read_bytes(), b"d" * 5000)
        self.assertFalse((base.parent / "big.sqlite3-wal").exists())
        self.assertEqual((self.a.target(APP).folder / "data/big.sqlite3-wal").read_bytes(), b"w")

    def test_a_large_database_and_its_log(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        base, log = self.put(self.b, "data/big.sqlite3", b"d" * 5000), self.put(self.b, "data/big.sqlite3-wal", b"w")
        self.put(self.a, "data/list", b"22")
        self.sync(self.b, self.a, self.b)
        self.assertEqual((base.read_bytes(), log.read_bytes()), (b"d" * 5000, b"w"))
        self.assertEqual([path.name for path in (self.a.target(APP).folder / "data").iterdir()], ["list"])

    def test_a_large_file_deleted_by_the_person(self) -> None:
        disk = self.put(self.a, "data/disk", b"small")
        self.sync(self.a, self.b)
        disk.unlink()
        self.sync(self.a, self.b)
        self.assertFalse((self.b.target(APP).folder / "data/disk").exists())

    def test_the_other_device_put_a_file_where_the_folder_is(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        disk = self.put(self.b, "data/images/disk", b"x" * 5000)
        self.put(self.a, "data/images", b"a file")
        self.sync(self.a)
        try:
            self.sync(self.b)
        except appdata.SnapshotAborted:
            pass
        self.assertEqual(disk.read_bytes(), b"x" * 5000)


if __name__ == "__main__":
    unittest.main()
