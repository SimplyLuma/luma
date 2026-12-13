# SPDX-License-Identifier: Apache-2.0
"""What a snapshot leaves out on this device is never deleted by another device's update."""
from __future__ import annotations

import os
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

    def test_an_update_that_stops(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        disk = self.put(self.b, "data/images/disk", b"x" * 5000)
        self.put(self.a, "data/list", b"22")
        self.sync(self.a)
        rename, calls = os.rename, []
        for stop in (1, 2):                                             # before the swap, and in the middle of it
            calls.clear()

            def stopped(*args):
                calls.append(1)
                if len(calls) == stop:
                    raise RuntimeError("killed")
                return rename(*args)
            with mock.patch.object(appdata.os, "rename", stopped), self.assertRaises(RuntimeError):
                self.sync(self.b)
            parent = self.b.target(APP).folder.parent
            self.assertIn(b"x" * 5000, [path.read_bytes() for path in parent.rglob("disk")])
            if not self.b.target(APP).folder.exists():
                rename(next(parent.glob(".*luma-sync-old-*")), self.b.target(APP).folder)
        self.sync(self.b)
        self.assertEqual(disk.read_bytes(), b"x" * 5000)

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
