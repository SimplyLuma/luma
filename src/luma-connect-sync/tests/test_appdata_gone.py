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

import app_state_files  # noqa: E402
import test_sync  # noqa: E402
from luma_connect_sync import appdata, engine, hub, portal_secrets  # noqa: E402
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
        self.sync(self.a, self.a, state="waiting")
        self.sync(self.b)
        self.sync(self.a, state="waiting")
        self.assertEqual(self.files(self.b), {NOTE: "note 1", OTHER: "other 1"})
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        self.sync(self.a, self.a, state="waiting")
        self.assertFalse(self.looks_again(), "no full cycle every time until it is back")
        self.back()
        self.both({NOTE: "note 2", OTHER: "changed here before"})

    def installed(self, app: str = APP):
        """What is installed on both devices now."""
        return mock.patch.object(appdata, "targets", lambda _device="": {app: None})

    def test_installed_again_and_not_opened_yet(self) -> None:
        """38: the account's state is there before the first start."""
        self.both({NOTE: "note 1", OTHER: "other 1"})
        shutil.rmtree(self.folder)
        with self.installed("org.example.Another"):
            self.sync(self.a, self.a, state="waiting")
            self.assertFalse(self.folder.exists(), "the app isn't here")
        with self.installed(), mock.patch.object(self.a.appdata, "still_quiet", lambda _app: False), self.assertRaises(appdata.SnapshotAborted):
            self.sync(self.a)
        self.assertFalse(self.folder.exists(), "the app runs")
        with self.installed():
            self.sync(self.a, state="synced")
            self.both({NOTE: "note 1", OTHER: "other 1"})
        self.assertEqual(self.kept(self.a) + self.kept(self.b), [])

    def test_the_folder_above_is_another_one(self) -> None:
        self.both({NOTE: "note 1", OTHER: "other 1"})
        above, aside = self.folder.parent, self.folder.parent.with_name("aside")
        above.rename(aside)
        with self.installed():
            self.sync(self.a, self.a, state="waiting")
            above.mkdir()
            self.sync(self.a, self.a, state="waiting")
            self.assertFalse(self.folder.exists())
            above.rmdir()
            aside.rename(above)
            self.both({NOTE: "note 1", OTHER: "other 1"})

    def test_moved_aside_and_put_back_after_the_data_came(self) -> None:
        self.both({NOTE: "note 1", OTHER: "other 1"})
        self.folder.rename(self.disk)
        with self.installed():
            self.sync(self.a, state="synced")
            self.put(self.a, NOTE, "note 2")
            self.both({NOTE: "note 2", OTHER: "other 1"})
            (self.disk / OTHER).write_text("other 3")           # changed where it lay
            self.back()
            self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual(self.files(self.a), self.files(self.b))
        target = self.a.target(APP)
        rows = [self.a.appdata.open_version(target, row["id"]) for row in self.a.appdata.versions(target)]
        there = [*self.files(self.a).values(), *(path.read_text() for row in rows for path in row.rglob("*") if path.is_file())]
        self.assertLessEqual({"note 2", "other 1", "other 3"}, set(there))

    def test_stopped_at_each_write_of_putting_it_back(self) -> None:
        self.both({NOTE: "note 1", OTHER: "other 1"})
        for at in range(200):
            shutil.rmtree(self.folder, ignore_errors=True)
            with self.subTest(at), self.installed():
                faults = app_state_files.Faults(SimpleNamespace(engine=engine, hub=hub, appdata=appdata), "crash", at)
                try:
                    with faults.on():
                        self.sync(self.a)
                except app_state_files.Killed:
                    pass
                self.sync(self.a, state="synced")
                self.both({NOTE: "note 1", OTHER: "other 1"})
                self.assertEqual(self.kept(self.a) + self.kept(self.b), [])
            if not faults.over:
                break
        self.assertGreater(at, 10)

    def test_into_another_empty_folder_the_data_comes_back(self) -> None:
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        self.folder.rename(self.disk)
        self.folder.mkdir()
        self.sync(self.a, state="waiting")
        self.assertTrue(self.looks_again())
        self.sync(self.a, self.b)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({NOTE: "note 2", OTHER: "other 1"},) * 2)       # a new folder takes the account's state
        self.put(self.b, "data/more", "more")
        self.sync(self.b, self.a)
        test_sync.used(self.a, APP)
        self.back()                                     # another folder, without all of the common state: no change of it
        self.both({NOTE: "note 2", OTHER: "other 1", "data/more": "more"})
        target = self.a.target(APP)
        kept = [test_sync.tree(self.a.appdata.open_version(target, row["id"])) for row in self.a.appdata.versions(target)]
        self.assertIn({NOTE: b"note 1", OTHER: b"other 1"}, kept, "what was put back is kept whole")

    # -- the same folder: as ever
    def test_deleted_in_the_app(self) -> None:
        (self.folder / NOTE).unlink()
        self.both({OTHER: "other 1"})
        (self.folder / OTHER).unlink()                  # the last one: an empty folder is no change
        self.sync(self.a, state="waiting")
        self.assertFalse(self.looks_again(), "only a change here or on another device makes a difference")
        self.sync(self.b)
        self.assertEqual(self.files(self.b), {OTHER: "other 1"})
        self.put(self.a, "list", "1")
        test_sync.used(self.a, APP)                     # most of it gone: only the app running here makes it a change
        self.both({"list": "1"})
        (self.folder / "list").unlink()
        test_sync.used(self.a, APP)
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
        want = {NOTE: "note 1", OTHER: "other 1"}
        self.sync(self.a, state="waiting")
        self.both(want)                                 # nobody deleted what a new folder lacks
        shutil.copytree(self.root / "own", self.folder, dirs_exist_ok=True)
        self.both(want)
        shutil.copytree(self.root / "own", self.folder, dirs_exist_ok=True)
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
        self.assertEqual(self.files(self.a), {NOTE: "note 2", OTHER: "not sent yet"})   # what the device had goes on
        target = self.a.target(APP)
        # 45 f: the person's version; the state B's "note 2" replaced is kept automatically besides (45 a)
        made = [self.a.appdata.open_version(target, row["id"]) / "data/new" for row in self.a.appdata.versions(target) if not row["automatic"]]
        self.assertEqual([path.read_text() for path in made], ["new"])
        self.assertEqual(self.files(self.b), self.files(self.a))
        self.assertEqual([name for name in os.listdir(self.folder.parent) if "old" in name], [], "nothing lives on in a hidden folder")

    def stopped_between_the_renames(self) -> Path:
        self.put(self.a, OTHER, "not sent yet")
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        real = os.rename
        with mock.patch.object(appdata.os, "rename", lambda *a: real(*a) if a[0] == self.folder else (_ for _ in ()).throw(KeyboardInterrupt())), \
                self.assertRaises(KeyboardInterrupt):
            self.a.appdata.sync_app(self.a.target(APP), quiet=True)
        self.assertFalse(self.folder.exists())
        old, = self.folder.parent.iterdir()
        return old

    def test_stopped_in_the_version_before_which_noted_nothing(self) -> None:
        self.stopped_between_the_renames()
        self.a.appdata.set_info(APP, swap=None, folder=None)
        self.both({NOTE: "note 2", OTHER: "not sent yet"})
        self.assertEqual(os.listdir(self.folder.parent), [APP])

    def test_stopped_under_an_earlier_sign_in(self) -> None:
        """Signed in again since: the row of the sign-in before is all that knows of the update."""
        old = self.stopped_between_the_renames()
        app = self.a.appdata
        app.local.put(f"base:app:{APP}", app.info(APP))
        app.local.put(f"app:{APP}", {"enabled": True})
        app._recover(self.a.target(APP))
        self.assertEqual((self.folder / OTHER).read_text(), "not sent yet")
        self.assertFalse(old.exists())
        self.assertIsNone(app.local.get(f"base:app:{APP}")["swap"])

    def test_an_old_folder_of_another_time_is_not_put_back(self) -> None:
        stray = self.folder.parent / f".{APP}.luma-sync-old-00000000"
        shutil.copytree(self.folder, stray)
        self.folder.rename(self.disk)
        self.put(self.b, NOTE, "note 2")
        self.sync(self.b)
        self.sync(self.a, state="waiting")
        self.assertFalse(self.folder.exists())
        self.assertTrue(stray.exists())

    def test_the_answer_to_the_send_is_lost(self) -> None:
        self.put(self.a, OTHER, "other of a")
        self.put(self.b, NOTE, "note of b")
        self.sync(self.b)
        real = self.a.appdata.publish
        with mock.patch.object(self.a.appdata, "publish", lambda *args: real(*args) and False):
            self.sync(self.a)
        self.both({NOTE: "note of b", OTHER: "other of a"})


if __name__ == "__main__":
    unittest.main()
