# SPDX-License-Identifier: Apache-2.0
"""What a state leaves behind: pieces nobody needs, files of one device, a folder emptied by the person, lists for the pages."""
from __future__ import annotations

import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_appdata_one_state as one  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402
from luma_connect_sync.account import SyncStateError  # noqa: E402

APP = one.APP
DAY = 86400


class RoomTests(one.OneStateTests):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(appdata, "MAX_FILE", 1 << 30)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(appdata, "targets", lambda device="": {APP: (self.a if device == self.a.appdata.device else self.b).target(APP)})
        patch.start()
        self.addCleanup(patch.stop)

    def blobs(self) -> set[str]:
        engine = self.a.engine
        return {row["id"] for row in engine.list_blobs(engine.zone(self.a.target(APP).zone)["zone"])}

    def whole(self, device) -> None:
        """Every state in the account can be read, and no piece is there for nothing."""
        target = device.target(APP)
        device.engine.fetch(target.zone)
        zone = device.engine.zone(target.zone)["zone"]
        self.assertFalse(device.engine.missing(zone, sorted(device.appdata._needed(target))))

    def test_a_deleted_version_frees_its_room(self) -> None:
        mine, theirs = self.two_libraries()
        self.put(self.b, "data/film", os.urandom(3 << 20))
        self.sync(self.b, self.a)
        (self.b.target(APP).folder / "data/film").unlink()
        self.sync(self.b, self.a)
        before, target = self.blobs(), self.a.target(APP)
        self.a.appdata.delete_version(APP, self.a.appdata.versions(APP)[0]["id"])
        self.assertLess(len(self.blobs()), len(before) - 2)
        self.assertEqual(self.blobs(), self.a.appdata._needed(target))
        self.assertNotIn("sweep", self.a.engine.get(target.zone, "head")[1])
        self.put(self.b, "data/new", b"after")
        self.sync(self.b, self.a, self.b)
        self.assertEqual(self.files(self.a), {**theirs, "data/new": b"after"})
        self.whole(self.a)
        with self.assertRaises(SyncStateError) as caught:
            self.a.appdata.delete_version(APP, "0" * 32)
        self.assertEqual(caught.exception.code, "no_version")

    def test_a_sweep_at_any_moment_of_another_devices_sending(self) -> None:
        """The same content comes back while its pieces are being deleted: at every request of the sender a sweep runs."""
        film, at, short, swept = os.urandom(2 << 20), 0, 0, 0
        while short < 3:
            at += 1
            self.used(self.a)
            self.put(self.a, "data/film", film), self.put(self.a, "data/doc", f"a{at}".encode())
            self.sync(self.a, self.b, self.a)
            (self.a.target(APP).folder / "data/film").unlink()
            self.sync(self.a, self.b, self.a)
            with mock.patch.object(self.a.appdata, "sweep", return_value=0):    # 45 a kept the state with the film
                for row in self.a.appdata.versions(APP):                        # automatically: forgotten, its pieces
                    self.a.appdata.delete_version(APP, row["id"])               # are still there, but in no state now
            self.put(self.b, "data/film", film), self.used(self.b)
            if at % 3:                                  # and a version is kept on the way: theirs, or ours
                self.put(self.b, "data/doc", f"ours{at}".encode())
                self.put(self.a, "data/doc", f"theirs{at}".encode()), self.used(self.a)
                if at % 3 == 1:
                    self.used(self.b)
                self.sync(self.a)
            calls, real = [], self.b.hub._send

            def send(*args, **more):
                calls.append(1)
                if len(calls) == at:
                    nonlocal swept
                    swept += self.a.appdata.sweep(self.a.target(APP), force=True) > 0
                return real(*args, **more)
            with mock.patch.object(self.b.hub, "_send", send):
                try:
                    self.sync(self.b)
                except appdata.SnapshotAborted:
                    pass
            self.whole(self.b)
            self.sync(self.b, self.a, self.b)
            self.whole(self.a)
            self.assertEqual(self.files(self.a), self.files(self.b))
            films = [self.files(self.a).get("data/film")]
            for row in self.a.appdata.versions(APP):
                films += [path.read_bytes() for path in self.a.appdata.open_version(APP, row["id"]).glob("data/film")]
                self.a.appdata.delete_version(APP, row["id"])
            self.assertIn(film, films)
            short = short + 1 if len(calls) < at else 0
        self.assertGreater(min(at, swept), 7)

    def test_a_sweep_that_never_ended(self) -> None:
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        target = self.a.target(APP)
        head = self.a.engine.get(target.zone, "head")[1]
        self.a.engine.save(target.zone, "head", {**head, "sweep": {"device": self.a.appdata.device, "at": self.a.appdata.use_log.now()}})
        self.put(self.b, "data/doc", b"2")
        self.sync(self.b)
        self.assertEqual(self.b.engine.get(target.zone, "head")[1]["snapshot"], head["snapshot"], "nobody sends while pieces go")
        with mock.patch.object(self.b.appdata.use_log, "now", lambda: int(time.time() * 1000) + 3_700_000):
            self.sync(self.b)
        self.sync(self.a)
        self.assertEqual(self.files(self.a), {"data/doc": b"2"})

    def test_files_of_this_device(self) -> None:
        self.put(self.a, "data/notes.json", b"both"), self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        for device, text in ((self.a, b"desktop"), (self.b, b"laptop")):
            device.appdata.device_globs = lambda _app: ["data/notes.json", "data/own", "data/lib"]
            self.put(device, "data/notes.json", text), self.put(device, "data/own/x", text)
        self.library(self.a, "one")
        shutil.move(self.a.target(APP).folder / "data/library", self.a.target(APP).folder / "data/lib")
        self.put(self.a, "data/doc", b"2")
        self.sync(self.a, self.b, self.a)
        self.assertEqual(self.files(self.b)["data/notes.json"], b"laptop")
        self.assertEqual(self.files(self.b)["data/own/x"], b"laptop")
        self.assertEqual(self.files(self.b)["data/doc"], b"2")
        self.assertIn("data/lib", self.files(self.b), "a database is never a device's own")
        base = self.a.appdata.base_manifest(self.a.target(APP))
        self.assertEqual({rel for rel, why in base["left_out"].items() if why == "device"} & {"data/notes.json", "data/own/x"}, {"data/notes.json", "data/own/x"})
        self.assertEqual(self.files(self.a)["data/notes.json"], b"desktop")
        (self.a.target(APP).folder / "data/notes.json").unlink()
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b)["data/notes.json"], b"laptop")

    def emptied(self, ran: bool, wipe: bool = False) -> None:
        self.put(self.a, "data/doc", b"1"), self.put(self.a, "data/other", b"1")
        (self.a.target(APP).folder / "cache").mkdir()
        self.sync(self.a, self.b)
        folder = self.a.target(APP).folder
        for name in ("doc", "other"):
            (folder / "data" / name).unlink()
        if wipe:
            shutil.rmtree(folder / "cache")
        if ran:
            self.a.appdata.mark_opened(APP), self.used(self.a)
        self.sync(self.a, self.b, self.a, self.b)

    def test_the_last_file_deleted_in_the_app(self) -> None:
        self.emptied(ran=True)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({}, {}))
        self.put(self.b, "data/new", b"2")
        self.sync(self.b, self.a)
        self.assertEqual(self.files(self.a), {"data/new": b"2"})

    def test_a_folder_emptied_any_other_way(self) -> None:
        self.emptied(ran=False)
        self.assertEqual(set(self.files(self.b)), {"data/doc", "data/other"})
        with mock.patch.object(appdata.time, "time", lambda now=time.time() + DAY: now):
            self.a.appdata.mark_opened(APP), self.used(self.a)       # the app starts in the empty folder, later
            self.sync(self.a, self.b)
        self.assertEqual(set(self.files(self.b)), {"data/doc", "data/other"})

    def test_a_folder_wiped_whole(self) -> None:
        self.emptied(ran=True, wipe=True)
        self.assertEqual(set(self.files(self.b)), {"data/doc", "data/other"})

    def test_each_deletes_what_the_other_has(self) -> None:
        self.put(self.a, "data/x", b"1"), self.put(self.a, "data/y", b"1")
        self.sync(self.a, self.b)
        (self.a.target(APP).folder / "data/x").unlink(), (self.b.target(APP).folder / "data/y").unlink()
        self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({}, {}))

    def test_data_comes_ahead_of_the_first_start(self) -> None:
        """Nobody opened the app here, and nobody asked for it: it never opens empty."""
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), {"data/doc": b"1"})

    def test_opened_before_its_data_could_come(self) -> None:
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a)
        self.put(self.b, "data/doc", b"empty")
        self.used(self.b)
        self.sync(self.b)
        self.assertEqual(self.files(self.b), {"data/doc": b"1"})
        row, = self.b.appdata.overview()
        self.assertEqual((row["status"], row["versions"], bool(row["notice"])), ("synced", 1, True))

    def test_no_room_on_this_device(self) -> None:
        self.put(self.a, "data/doc", b"12345")
        self.sync(self.a)
        with mock.patch.object(appdata.shutil, "disk_usage", lambda _path: mock.Mock(free=3)):
            self.sync(self.b)
        row, = self.b.appdata.overview()
        self.assertEqual((row["status"], row["reason"], row["detail"]), ("problem", "no-room-here", {"needed": 5, "free": 3}))
        self.assertEqual(self.files(self.b), {})
        self.sync(self.b)
        self.assertEqual(self.files(self.b), {"data/doc": b"12345"})

    def test_only_on_a_device_that_is_gone(self) -> None:
        with mock.patch.object(appdata, "MAX_FILE", 1000):
            self.put(self.a, "data/list", b"1"), self.put(self.a, "data/film", b"x" * 5000)
            self.sync(self.a, self.b)
        seen, now = int(time.time()) - 30 * DAY, self.b.appdata.now
        self.b.appdata.account_state = lambda: {"devices": [{"device": self.a.appdata.device, "name": "Desktop", "class": "computer", "last_seen_at": seen * 1000}]}
        row, = self.b.appdata.devices()
        self.assertEqual((row["name"], row["last_seen"], [app["app"] for app in row["apps"]]), ("Desktop", seen, [APP]))
        self.assertEqual(self.b.appdata.only_elsewhere(APP), [("data/film", "Desktop")])
        self.b.appdata.remove_device(self.a.appdata.device)
        self.assertEqual(self.b.appdata.devices(), [])
        with self.assertRaises(SyncStateError) as caught:
            self.b.appdata.remove_device(self.a.appdata.device)
        self.assertEqual(caught.exception.code, "unknown_device")
        self.assertTrue(now())

    def test_changes_of_an_app_left_open(self) -> None:
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        self.put(self.a, "data/doc", b"2"), self.used(self.a)
        for later in (0, 4000):
            with mock.patch.object(self.a.appdata, "now", lambda later=later: int(time.time()) + later):
                self.a.appdata.sync_app(self.a.target(APP), quiet=False)
        self.sync(self.b)
        self.b.appdata.account_state = lambda: {"devices": [{"device": self.a.appdata.device, "name": "Desktop", "last_seen_at": 1}]}
        self.assertEqual([row["name"] for row in self.b.appdata.devices()], ["Desktop"])
        self.sync(self.a, self.b)
        self.assertEqual(self.b.appdata.devices(), [])

    def test_open_on_both(self) -> None:
        self.put(self.a, "data/doc", b"0")
        self.sync(self.a, self.b)
        for number in range(4):
            first, second = (self.a, self.b) if number % 2 else (self.b, self.a)
            for device in (first, second):
                self.put(device, "data/doc", f"{number} {device.name}".encode()), self.used(device)
            self.sync(first, second, first)
        notice = self.a.appdata.overview()[0]["notice"]
        self.assertEqual((notice["kind"], notice["devices"]), ("both-open", ["Desktop", "Laptop"]))
        self.a.appdata.seen(APP, notice["id"])
        self.assertIsNone(self.a.appdata.overview()[0]["notice"])
        self.sync(self.b)
        self.assertEqual(self.b.appdata.overview()[0]["notice"]["kind"], "replaced", "said once")

    def test_codes(self) -> None:
        self.two_libraries()
        state = self.a.appdata.versions(APP)[0]["id"]
        for call, code in ((lambda: self.a.appdata.versions("org.example.Other"), "unknown_app"), (lambda: self.a.appdata.use_version(APP, "0" * 32), "no_version"),
                           (lambda: self.a.appdata.open_version(APP, "0" * 32), "no_version")):
            with self.assertRaises(SyncStateError) as caught:
                call()
            self.assertEqual(caught.exception.code, code)
        self.a.appdata.still_quiet = lambda _app: False
        with self.assertRaises(SyncStateError) as caught:
            self.a.appdata.use_version(APP, state)
        self.assertEqual(caught.exception.code, "app_running")

    def test_a_full_account(self) -> None:
        self.put(self.a, "data/doc", os.urandom(1 << 20))
        self.sync(self.a, self.b)
        self.fake.quota = self.fake.accounts[self.account]["bytes"] + 1000
        self.put(self.a, "data/doc", os.urandom(1 << 20))
        self.assertEqual(self.a.appdata.sync_app(self.a.target(APP), quiet=True), "held")
        row, = self.a.appdata.overview()
        self.assertEqual((row["status"], row["reason"]), ("problem", "no-room"))
        self.fake.quota = 1 << 40
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.a), self.files(self.b))


for name in [name for name in dir(one.OneStateTests) if name.startswith("test_")]:
    setattr(RoomTests, name, None)                      # only the helpers


if __name__ == "__main__":
    unittest.main()
