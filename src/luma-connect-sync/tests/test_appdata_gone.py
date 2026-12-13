# SPDX-License-Identifier: Apache-2.0
"""An app's folder that is missing or empty for a while is not a deletion (AppData._away); what is deleted or put back in
the very same folder syncs at once; an update or a send that is stopped loses nothing."""
from __future__ import annotations

import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import appdata, portal_secrets  # noqa: E402
from luma_connect_sync.hub import Offline  # noqa: E402
from luma_connect_sync.sync import Sync  # noqa: E402

APP = "org.example.Kiln"
NOTE, OTHER = "data/note.txt", "data/other.txt"


class GoneTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        patch = mock.patch.object(appdata, "dconf_paths", lambda _app: [])
        patch.start()
        self.addCleanup(patch.stop)
        self.put(self.a, NOTE, "note 1")
        self.put(self.a, OTHER, "other 1")
        self.sync(self.a, self.b, self.a)
        self.folder = self.a.target(APP).folder
        self.disk = self.folder.parent / "disk"

    def put(self, device, name: str, text: str) -> None:
        time.sleep(0.003)
        path = device.target(APP).folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def sync(self, *devices, state: str = "synced") -> None:
        for device in devices:
            self.assertEqual(device.appdata.sync_app(device.target(APP), quiet=True), state)

    def files(self, device) -> dict[str, str]:
        return {name: data.decode() for name, data in test_sync.tree(device.target(APP).folder).items()}

    def kept(self, device) -> list[str]:
        return sorted(p.read_text() for p in device.appdata.versions_root.rglob("*") if p.is_file())

    def both(self, files: dict[str, str]) -> None:
        self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual((self.files(self.a), self.files(self.b)), (files, files))

    def back(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        self.disk.rename(self.folder)

    def looks_again(self) -> bool:
        one = SimpleNamespace(hub=self.a.hub, appdata=self.a.appdata, watcher=SimpleNamespace(quiet=lambda _app: True))
        with mock.patch.object(appdata, "targets", lambda _device: {APP: self.a.target(APP)}):
            return Sync.waiting_and_quiet(one)

    # -- a folder that isn't there
    def test_missing_or_empty_while_the_other_device_changes_a_file(self) -> None:
        for make in ([], [""], ["data", "cache"]):
            with self.subTest(make):
                new = f"note 2 {make}"
                self.put(self.b, NOTE, new)
                self.sync(self.b)
                self.folder.rename(self.disk)
                for name in make:
                    (self.folder / name).mkdir(parents=True, exist_ok=True)
                with mock.patch.object(portal_secrets, "publish") as publish, mock.patch.object(portal_secrets, "restore") as restore:
                    self.sync(self.a, state="waiting")
                self.assertFalse(publish.called or restore.called, "its sign-ins are in the folder that isn't there")
                self.back()
                self.both({NOTE: new, OTHER: "other 1"})
                self.assertEqual(self.kept(self.a) + self.kept(self.b), [])

    def test_missing_for_long_deletes_nothing(self) -> None:
        self.put(self.a, OTHER, "changed here before")
        self.folder.rename(self.disk)
        self.sync(self.a, self.b, self.a, self.b, self.a)
        self.assertEqual(self.files(self.b), {NOTE: "note 1", OTHER: "other 1"})
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        self.sync(self.a, self.a, state="waiting")
        self.assertFalse(self.looks_again(), "no full cycle every time until it is back")
        self.back()
        self.both({NOTE: "note 2", OTHER: "changed here before"})

    def test_another_empty_folder_counts_the_second_time(self) -> None:
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        self.folder.rename(self.disk)
        self.folder.mkdir()
        self.sync(self.a, state="waiting")
        self.assertTrue(self.looks_again())
        self.sync(self.a, self.b)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({NOTE: "note 2"},) * 2)
        self.put(self.b, "data/more", "more")
        self.sync(self.b, self.a)
        self.back()                                     # what this one never had is kept, whatever is in use then
        self.both({NOTE: "note 1", OTHER: "other 1"})
        self.assertEqual(self.kept(self.a), ["more", "note 2", "other 1"])

    # -- the same folder: as ever
    def test_deleted_in_the_app(self) -> None:
        (self.folder / NOTE).unlink()
        self.both({OTHER: "other 1"})
        (self.folder / OTHER).unlink()                  # the last one
        self.sync(self.a, self.b)
        self.assertEqual(self.files(self.b), {})
        self.put(self.a, "list", "1")
        self.both({"list": "1"})
        (self.folder / "list").unlink()
        self.both({})
        self.put(self.a, "settings", "set")
        self.put(self.a, "albums/one", "1")
        self.both({"settings": "set", "albums/one": "1"})
        shutil.rmtree(self.folder / "albums")
        self.both({"settings": "set"})
        self.assertEqual(self.kept(self.a) + self.kept(self.b), [])

    def test_put_back_after_a_reinstall(self) -> None:
        shutil.copytree(self.folder, self.root / "own")
        shutil.rmtree(self.folder)
        (self.folder / "data").mkdir(parents=True)
        self.both({})
        shutil.copytree(self.root / "own", self.folder, dirs_exist_ok=True)
        want = {NOTE: "note 1", OTHER: "other 1"}
        self.both(want)
        (self.folder / "trash").mkdir()                 # the app's trash, and back
        os.replace(self.folder / NOTE, self.folder / "trash/note")
        self.both({"trash/note": "note 1", OTHER: "other 1"})
        os.replace(self.folder / "trash/note", self.folder / NOTE)
        (self.folder / "trash").rmdir()
        self.both(want)
        self.put(self.a, NOTE, "ruined")                # an earlier copy put back
        self.both({NOTE: "ruined", OTHER: "other 1"})
        shutil.copy2(self.root / "own" / NOTE, self.folder / NOTE)
        self.both(want)

    # -- stopped on the way
    def test_offline_between_the_merge_and_the_send(self) -> None:
        self.put(self.a, OTHER, "other of a")
        self.put(self.b, NOTE, "note of b")
        self.sync(self.b)
        with mock.patch.object(self.a.appdata, "publish", side_effect=Offline("away")), self.assertRaises(Offline):
            self.a.appdata.sync_app(self.a.target(APP), quiet=True)
        self.both({NOTE: "note of b", OTHER: "other of a"})

    def test_an_update_that_is_stopped_keeps_what_never_syncs(self) -> None:
        keyring = self.folder / "data/keyrings/default.keyring"
        keyring.parent.mkdir()
        keyring.write_text("locked")
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        with mock.patch.object(self.a.appdata, "still_quiet", lambda _app: False), self.assertRaises(appdata.SnapshotAborted):
            self.a.appdata.sync_app(self.a.target(APP), quiet=True)
        self.assertEqual(keyring.read_text(), "locked")
        real = os.rename
        for stop in (1, 2, 3):                          # killed before the old folder goes, the new one comes, the keyring moves
            calls = []

            def rename(*args):
                calls.append(args)
                if len(calls) == stop:
                    raise KeyboardInterrupt
                real(*args)
            self.put(self.a, OTHER, f"other of a {stop}")
            self.put(self.b, NOTE, f"note of b {stop}")
            self.sync(self.b)
            with self.subTest(stop):
                with mock.patch.object(appdata.os, "rename", rename), self.assertRaises(KeyboardInterrupt):
                    self.a.appdata.sync_app(self.a.target(APP), quiet=True)
                self.sync(self.a)
                self.assertEqual(keyring.read_text(), "locked")
                self.assertEqual(os.listdir(self.folder.parent), [APP])
                self.assertEqual(self.files(self.a) | {NOTE: f"note of b {stop}", OTHER: f"other of a {stop}"}, self.files(self.a))

    def test_stopped_while_the_folder_is_swapped_and_then_the_app_starts(self) -> None:
        self.put(self.a, OTHER, "not sent yet")
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        real = os.rename
        with mock.patch.object(appdata.os, "rename", lambda *a: real(*a) if a[0] == self.folder else (_ for _ in ()).throw(KeyboardInterrupt())), \
                self.assertRaises(KeyboardInterrupt):
            self.a.appdata.sync_app(self.a.target(APP), quiet=True)
        self.assertFalse(self.folder.exists())
        self.put(self.a, "data/new", "new")
        self.sync(self.a, self.b, self.a)
        self.assertEqual(self.files(self.a)["data/new"], "new")
        self.assertIn("not sent yet", self.kept(self.a))
        self.assertEqual(os.listdir(self.folder.parent), [APP])


if __name__ == "__main__":
    unittest.main()
