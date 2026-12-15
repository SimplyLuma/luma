# SPDX-License-Identifier: Apache-2.0
"""One test per cause that the generated histories (app_state_histories.py) found in AppData."""
from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_appdata_room as room  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402
from luma_connect_sync.hub import HubError, Offline  # noqa: E402
from luma_connect_sync.sync import Sync  # noqa: E402

APP = room.APP


class WholeTests(room.one.OneStateTests):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(appdata, "targets", lambda device="": {APP: (self.a if device == self.a.appdata.device else self.b).target(APP)})
        patch.start()
        self.addCleanup(patch.stop)

    def large(self, device) -> list[bytes]:
        """What the device keeps beside the folder for versions."""
        return [path.read_bytes()[:1] for path in sorted(device.appdata._large_place(device.target(APP)).glob("*"))]

    def test_two_large_files_of_one_name(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        self.put(self.a, "data/disc", b"a" * 5000), self.put(self.a, "data/list", b"a")
        inode = self.put(self.b, "data/disc", b"b" * 5000).stat().st_ino
        self.put(self.b, "data/list", b"b")
        self.used(self.a)
        self.sync(self.a, self.b)
        self.assertEqual((self.files(self.b), self.large(self.b)), ({"data/list": b"a"}, [b"b"]))
        self.assertEqual([row["path"] for row in self.b.appdata._elsewhere(self.b.target(APP))], ["data/disc"])
        version, = (row for row in self.b.appdata.versions(self.b.target(APP)) if not row["automatic"])     # 45 f: the person's; "1" is automatic (45 a)
        self.b.appdata.use_version(self.b.target(APP), version["id"])
        self.assertEqual((self.files(self.b), self.large(self.b)), ({"data/list": b"b", "data/disc": b"b" * 5000}, []))
        self.assertEqual((self.b.target(APP).folder / "data/disc").stat().st_ino, inode)        # never copied
        self.sync(self.b, self.a)
        self.assertEqual((self.files(self.a), self.large(self.a)), ({"data/list": b"b"}, [b"a"]))

    def test_a_large_file_goes_with_its_last_version(self) -> None:
        self.test_two_large_files_of_one_name()
        target = self.a.target(APP)
        self.a.appdata._prune_large(target)
        self.assertEqual(self.large(self.a), [b"a"])
        for version in self.a.appdata.versions(target):
            self.a.appdata._forget_version(target, version["id"])
        self.a.appdata._prune_large(target)
        self.assertEqual(self.large(self.a), [])

    def test_the_same_large_file_stays_where_it_is(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        self.put(self.a, "data/disc", b"a" * 5000), self.put(self.a, "data/list", b"a")
        inode = self.put(self.b, "data/disc", b"a" * 5000).stat().st_ino
        self.put(self.b, "data/list", b"b")
        self.used(self.a)
        self.sync(self.a, self.b)
        self.assertEqual((self.files(self.b), self.large(self.b)), ({"data/list": b"a", "data/disc": b"a" * 5000}, []))
        self.assertEqual((self.b.target(APP).folder / "data/disc").stat().st_ino, inode)

    def test_the_other_state_is_the_same_until_it_is_merged(self) -> None:
        self.two_libraries()
        target, first = self.a.target(APP), self.a.appdata.other_state(APP)
        place = self.a.appdata.open_version(APP, first["id"])
        self.library(self.a, "later a"), self.library(self.b, "later b"), self.used(self.a), self.used(self.b)
        self.sync(self.a, self.b, self.a, self.b)
        self.assertGreater(len(self.a.appdata.versions(target)), 1)                 # a newer one waits
        self.b.engine.fetch(target.zone)
        self.b.appdata.delete_version(APP, first["id"])                             # tidied away on another device
        self.a.engine.fetch(target.zone)
        later, month = time.time, 30 * 86400
        with mock.patch.object(appdata.time, "time", lambda: later() + month):      # past the week an opened one stays
            self.a.appdata.prune_versions()
        again = appdata.AppData(self.a.engine, self.a.local, self.a.appdata.device, self.a.appdata.device_name)     # the service restarts
        again.versions_root = self.a.appdata.versions_root
        self.assertEqual(again.other_state(APP), first)
        self.assertTrue((again.open_version(APP, first["id"]) / "data/library").is_file())
        again.merged(APP, first["id"])
        second = again.other_state(APP)
        self.assertNotIn(second, (first, None))
        again.delete_version(APP, second["id"])                                     # by the person, here
        self.assertNotEqual(again.other_state(APP), second)

    def test_the_other_state_has_this_devices_large_files(self) -> None:
        self.test_two_large_files_of_one_name()
        self.sync(self.b)
        target = self.a.target(APP)
        self.assertIsNone(self.a.appdata.other_state(APP), "turned down by the person (contract 31): not offered for merging")
        other, = (row for row in self.a.appdata.versions(APP) if not row["automatic"])     # 45 f: the person's; "1" is automatic (45 a)
        place = self.a.appdata.open_version(APP, other["id"])
        self.assertEqual((place / "data/disc").read_bytes(), b"a" * 5000)
        self.a.appdata.use_version(target, other["id"])
        self.assertEqual((target.folder / "data/disc").stat().st_nlink, 1)          # the app writes in no other file
        self.assertEqual(self.a.appdata.only_elsewhere(APP), [])

    def test_a_folder_that_cant_be_read_for_a_while(self) -> None:
        """What changed beside it doesn't go out with the old version of what's in it; a file deleted in it later is deleted."""
        self.put(self.a, "data/list", b"1"), self.put(self.a, "config/x", b"1")
        self.sync(self.a, self.b)
        self.put(self.b, "data/list", b"2"), self.put(self.b, "config/x", b"2")
        closed = self.b.target(APP).folder / "data"
        closed.chmod(0)
        self.addCleanup(lambda: closed.exists() and closed.chmod(0o700))
        self.sync(self.b, self.a)
        self.assertEqual((self.files(self.a), self.b.appdata.info(APP)["reason"]), ({"data/list": b"1", "config/x": b"1"}, "unreadable"))
        closed.chmod(0o700)
        (closed / "list").unlink()
        self.sync(self.b, self.a)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({"config/x": b"2"}, {"config/x": b"2"}))

    def test_the_disk_is_full_right_after_the_first_state_was_sent(self) -> None:
        self.put(self.b, "data/list", b"b")
        self.put(self.a, "data/list", b"1")
        with mock.patch.object(self.a.appdata, "_keep_base", side_effect=OSError(28, "full")), self.assertRaises(OSError):
            self.sync(self.a)
        self.assertEqual(self.a.appdata.info(APP)["reason"], "failed")      # not "synced"
        one = SimpleNamespace(hub=self.a.hub, appdata=self.a.appdata, watcher=SimpleNamespace(quiet=lambda _app: True))
        self.assertFalse(Sync.waiting_and_quiet(one))
        with mock.patch("time.time", return_value=time.time() + 200):
            self.assertTrue(Sync.waiting_and_quiet(one), "tried again by itself")
        self.put(self.a, "data/list", b"2")
        self.sync(self.a, self.b)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({"data/list": b"2"},) * 2)

    def test_sent_and_others_sent_since(self) -> None:
        self.put(self.a, "data/list", b"1")
        with mock.patch.object(self.a.appdata, "_keep_base", side_effect=OSError(28, "full")), self.assertRaises(OSError):
            self.sync(self.a)
        self.sync(self.b)
        self.put(self.b, "data/more", b"b")
        self.sync(self.b)
        self.put(self.a, "data/own", b"a")
        self.sync(self.a, self.b)                                           # separate files: both are there
        self.assertEqual(self.files(self.a), {"data/list": b"1", "data/more": b"b", "data/own": b"a"})

    def test_a_combined_state_has_the_last_use_of_both(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        self.put(self.b, "data/b", b"b"), self.used(self.b)
        self.put(self.a, "data/a", b"a"), self.used(self.a)                 # later
        last = self.a.appdata.last_use(APP)
        self.sync(self.a, self.b)
        self.assertEqual(self.b.engine.get(self.b.target(APP).zone, "head")[1]["device"], self.b.appdata.device)
        self.assertEqual(self.b.appdata.base_manifest(self.b.target(APP))["used"], last)

    def test_open_with_what_nobody_else_has(self) -> None:
        self.sync(self.a)
        self.put(self.a, "data/list", b"1")
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=False), "waiting")
        self.sync(self.a)
        self.used(self.a)
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=False), "waiting")
        self.assertEqual(self.a.appdata.overview()[0]["reason"], "app-open")

    def database(self, device, rows: int, wal: bool = False) -> None:
        path = self.put(device, "data/list.db", b"")
        path.unlink()
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=" + ("WAL" if wal else "DELETE"))
            db.execute("CREATE TABLE t (a)")
            db.executemany("INSERT INTO t VALUES (?)", [(f"{n:099}",) for n in range(rows)])
            db.commit()
            if wal:                                                         # as a killed app leaves it
                kept = {name: path.with_name(name).read_bytes() for name in ("list.db", "list.db-wal")}
        for name, data in (kept if wal else {}).items():
            path.with_name(name).write_bytes(data)

    def test_a_database_that_grew_too_large_goes_without_its_old_wal(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 50_000):
            self.database(self.a, 3, wal=True)
            self.sync(self.a)
            target = self.a.target(APP)
            self.assertIn("data/list.db-wal", self.a.appdata.base_manifest(target)["files"])
            (target.folder / "data/list.db-wal").unlink()
            self.database(self.a, 2000)
            self.sync(self.a, self.a)
            files = self.a.appdata.base_manifest(target)["files"]
            self.assertEqual({rel: bool(entry.get("large")) for rel, entry in files.items() if entry["t"] == "f"}, {"data/list.db": True})

    def test_a_file_whose_piece_was_swept_goes_up_again_as_it_is_here(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        self.put(self.b, "data/list", b"2"), self.put(self.b, "data/disc", b"b" * 5000), self.used(self.b)
        self.sync(self.b)
        zone = self.a.engine.zone(self.a.target(APP).zone)["zone"]
        self.a.engine.delete_blobs(zone, sorted(appdata.pieces(self.a.appdata.base_manifest(self.a.target(APP)))))
        self.put(self.a, "data/disc", b"a" * 5000), self.used(self.a)       # used last: its state wins, with the list it has
        self.sync(self.a, self.b)
        self.assertEqual([self.files(device)["data/list"] for device in (self.a, self.b)], [b"1", b"1"])
        # 45 f: the person's versions; A's own "1", which B's send replaced, is an automatic one (45 a), whole again with A's send
        kept = [(row["device"], row["automatic"]) for row in self.a.appdata.versions(self.a.target(APP))]
        self.assertEqual(sorted(kept), [(self.a.appdata.device_name, True), (self.b.appdata.device_name or self.b.appdata.device, False)], "no state in between that was never here")

    def test_its_own_large_database_is_gone_with_the_folder(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 50_000):
            self.database(self.a, 2000)
            self.put(self.a, "data/save", b"1")
            self.sync(self.a)
            target = self.a.target(APP)
            away = target.folder.rename(target.folder.with_name("away"))    # a disk that isn't there
            target.folder.mkdir()
            self.sync(self.a, self.a, self.a)
            self.assertEqual(self.files(self.a), {})                        # not the save without its database
            self.assertIn("data/list.db", self.a.appdata.remote_manifest(target, self.a.engine.get(target.zone, "head")[1])["files"])
            shutil.rmtree(target.folder)
            away.rename(target.folder)
            self.sync(self.a)
            self.assertEqual(self.a.appdata.overview()[0]["status"], "synced")

    def test_open_and_the_app_wrote_by_itself(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a)
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=False), "synced")
        self.put(self.a, "data/list", b"1 and more")
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=False), "waiting")

    def test_an_empty_folder_is_not_synced(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a)
        (self.a.target(APP).folder / "data/list").unlink()                  # not in the app: no change of the person
        self.sync(self.a)
        row, = self.a.appdata.overview()
        self.assertEqual((row["status"], row["reason"]), ("problem", "missing-folder"))
        self.put(self.a, "data/list", b"1")
        self.sync(self.a)
        self.assertEqual(self.a.appdata.overview()[0]["status"], "synced")

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_a_folder_nobody_can_read_is_not_an_empty_one(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        self.put(self.b, "data/more", b"2")
        self.sync(self.b)
        folder = self.a.target(APP).folder
        folder.chmod(0)
        self.addCleanup(lambda: folder.exists() and folder.chmod(0o700))
        self.sync(self.a, self.a)
        row, = self.a.appdata.overview()
        self.assertEqual((row["status"], row["reason"]), ("problem", "unreadable"))
        folder.chmod(0o700)
        self.sync(self.a)
        self.assertEqual(self.files(self.a), {"data/list": b"1", "data/more": b"2"})

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_emptied_in_the_app_after_it_couldn_t_be_read(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        part = self.a.target(APP).folder / "data"
        part.chmod(0)
        self.sync(self.a)
        part.chmod(0o700)
        (part / "list").unlink()
        self.used(self.a)
        with mock.patch.object(appdata.time, "time", lambda now=time.time() + 3600: now):
            self.a.appdata.mark_opened(APP)
        self.sync(self.a, self.b)
        self.assertEqual((self.a.appdata.overview()[0]["status"], self.files(self.b)), ("synced", {}))

    def test_offline_with_unsent_work(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a)
        said = lambda: tuple(self.a.appdata.overview()[0][key] for key in ("status", "reason"))      # noqa: E731
        with mock.patch.object(self.a.hub, "_send", side_effect=Offline("away")):
            with self.assertRaises(Offline):
                self.sync(self.a)
            self.assertEqual(said(), ("synced", ""))                        # nothing is missing in the account
            self.put(self.a, "data/list", b"1 and more")
            self.a.appdata.offline()                                        # a cycle that ended before the apps
            self.assertEqual(said(), ("waiting", "offline"))
            with self.assertRaises(Offline):
                self.sync(self.a)
            self.assertEqual(said(), ("waiting", "offline"))
        self.sync(self.a)
        self.assertEqual(said(), ("synced", ""))

    def test_large_files_count_for_synced_too(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a, self.b)
        self.put(self.a, "data/disc", b"a" * 5000)
        self.a.appdata.offline()
        self.assertEqual(self.a.appdata.info(APP)["reason"], "offline")     # new here, and only here
        self.sync(self.a, self.b, self.a)
        for device in (self.a, self.b):                                     # its own, and one that is elsewhere
            device.appdata.offline()
            self.assertEqual(device.appdata.info(APP)["state"], "synced")
            self.assertEqual(device.appdata.sync_app(device.target(APP), quiet=False), "synced")
        self.put(self.a, "data/disc", b"a" * 6000)
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=False), "waiting")
        self.sync(self.a)
        (self.a.target(APP).folder / "data/disc").unlink()
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=False), "waiting")

    def test_a_new_device_joins_an_emptied_state_too(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a)
        (self.a.target(APP).folder / "data/list").unlink()
        self.used(self.a)
        with mock.patch.object(appdata.time, "time", lambda now=time.time() + 60: now):
            self.a.appdata.mark_opened(APP)
        self.sync(self.a)
        self.put(self.b, "data/own", b"b")
        self.sync(self.b, self.a)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({}, {}))
        target = self.b.target(APP)
        # 45 f: the person's version; the state with "data/list" that the emptied one replaced is kept automatically (45 a)
        self.assertEqual([(self.b.appdata.open_version(target, row["id"]) / "data/own").read_bytes() for row in self.b.appdata.versions(target) if not row["automatic"]], [b"b"])

    def test_a_clock_the_hub_s_time_didn_t_help(self) -> None:
        self.put(self.a, "data/list", b"1")
        self.sync(self.a)
        self.put(self.a, "data/list", b"2")
        with mock.patch.object(self.a.appdata, "publish", side_effect=HubError(401, "This device's clock is wrong.", "clock")), self.assertRaises(HubError):
            self.sync(self.a)
        row, = self.a.appdata.overview()
        self.assertEqual((row["status"], row["reason"]), ("problem", "clock"))

    def test_a_large_file_s_name_in_a_manifest_is_a_digest(self) -> None:
        self.assertFalse(appdata._file_ok({"t": "f", "s": 5, "h": "../../x", "large": "dev"}, False))


if __name__ == "__main__":
    unittest.main()
