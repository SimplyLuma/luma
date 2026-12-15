# SPDX-License-Identifier: Apache-2.0
"""An app whose data was deleted and that is installed again gets the account's data; its fresh folder replaces nothing."""
from __future__ import annotations

import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_gone  # noqa: E402
import test_sync  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

NOTE, OTHER = test_appdata_gone.NOTE, test_appdata_gone.OTHER
WORK = "data/library"
OLD = {NOTE: "note 1", OTHER: "other 1", WORK: "years of work"}


class Tests(test_appdata_gone.GoneTests):
    def setUp(self) -> None:
        super().setUp()
        self.put(self.a, WORK, OLD[WORK])
        self.sync(self.a, self.b, self.a)

    def sync(self, *devices) -> None:
        """An empty folder waits for one pass (it says so); then its data comes back."""
        for device in devices:
            self.assertIn(device.appdata.sync_app(device.target(test_appdata_gone.APP), quiet=True), ("synced", "waiting"))

    def put(self, device, name: str, text: str) -> None:
        super().put(device, name, text)
        test_sync.used(device, test_appdata_gone.APP)

    def kept(self, device) -> list[str]:
        target = device.target(test_appdata_gone.APP)
        return [text.decode() for row in device.appdata.versions(target)
                for text in test_sync.tree(device.appdata.open_version(target, row["id"])).values()]

    def again(self, files: dict[str, str]) -> None:
        self.folder.rename(self.disk)           # beside, so its inode isn't used again
        for name, text in files.items():
            self.put(self.a, name, text)

    def test_what_it_writes_at_its_first_start(self) -> None:
        for number, files in enumerate(({WORK: "empty library"}, {NOTE: "", OTHER: "", WORK: ""}, {"data/first-start": "x"},
                                        {NOTE: "note 1", WORK: "empty library", "cfg": "default"})):
            with self.subTest(files):
                if number:      # 45 k: a second new start over the same state goes out; each case starts from its own
                    self.doCleanups()
                    self.setUp()
                self.again(files)
                self.both(OLD)
                kept = self.kept(self.a)
                for name, text in files.items():
                    if text and text not in OLD.values():
                        self.assertIn(text, kept)

    def test_a_second_new_start_goes_out(self) -> None:
        """45 c, k: taken back once. A second new start with nothing synced in between goes out, whatever kind of change
        it is; the account's state it replaces is an automatic version (publish(), 45 a), and the person is told once."""
        self.again({WORK: "empty library"})
        self.both(OLD)
        self.disk.rename(self.disk.with_name("disk0"))
        second = {NOTE: "", OTHER: "", WORK: ""}
        self.again(second)
        self.both(second)
        target = self.a.target(test_appdata_gone.APP)
        rows = self.a.appdata.versions(target)
        held = [{name: data.decode() for name, data in test_sync.tree(self.a.appdata.open_version(target, row["id"])).items()}
                for row in rows if row["automatic"]]
        self.assertIn(OLD, held, "the account's state it replaced isn't an automatic version (45 a, k)")
        self.assertEqual(len([row for row in rows if not row["seen"]]), 1, "one notice in total (45 k)")

    def test_it_wrote_only_caches(self) -> None:
        self.again({"cache/x": "cache"})
        (self.folder / "data").mkdir()
        self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual((self.files(self.a), self.files(self.b)), ({**OLD, "cache/x": "cache"}, OLD))

    def test_the_other_device_went_on(self) -> None:
        self.again({WORK: "empty library"})
        self.put(self.b, WORK, "more work")
        self.sync(self.b)
        self.both({**OLD, WORK: "more work"})

    def test_an_app_with_one_file(self) -> None:
        for name in (NOTE, OTHER):
            (self.folder / name).unlink()
        test_sync.used(self.a, test_appdata_gone.APP)
        self.both({WORK: OLD[WORK]})
        self.again({WORK: "empty library"})
        self.both({WORK: OLD[WORK]})

    def test_stopped_before_the_data_is_back(self) -> None:
        self.again({WORK: "empty library"})
        with mock.patch.object(appdata.AppData, "apply", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.a.appdata.sync_app(self.a.target(test_appdata_gone.APP), quiet=True)
        self.sync(self.b)
        self.both(OLD)

    def test_what_is_written_afterwards_goes_out(self) -> None:
        self.again({WORK: "empty library"})
        self.both(OLD)
        self.put(self.a, WORK, "new work")
        self.both({**OLD, WORK: "new work"})

    def test_an_earlier_version_ran_in_between(self) -> None:
        """It made a new folder for a state it took and noted only that state: work done since is no reinstall."""
        self.put(self.b, WORK, "from the other device")
        self.sync(self.b)
        noted = {key: self.a.appdata.info(test_appdata_gone.APP)[key] for key in ("folder", "folder_of")}
        self.sync(self.a)
        self.a.local.put(f"app:{test_appdata_gone.APP}", {**self.a.appdata.info(test_appdata_gone.APP), **noted})
        for name in (NOTE, OTHER, WORK):
            self.put(self.a, name, f"new in {name}")
        self.both({name: f"new in {name}" for name in (NOTE, OTHER, WORK)})

    def test_an_earlier_version_ran_after_a_start_with_nothing(self) -> None:
        """The folder was empty once and its data came back. The new folder an earlier version made later is no other disk."""
        self.again({})
        self.folder.mkdir()
        self.both(OLD)
        noted = {key: self.a.appdata.info(test_appdata_gone.APP)[key] for key in ("folder", "folder_of")}
        self.put(self.b, WORK, "from the other device")
        self.sync(self.b)
        self.sync(self.a)
        self.a.local.put(f"app:{test_appdata_gone.APP}", {**self.a.appdata.info(test_appdata_gone.APP), **noted})
        self.put(self.a, NOTE, "changed before the update")
        self.both({**OLD, NOTE: "changed before the update", WORK: "from the other device"})

    def test_the_disk_comes_back_after_a_start_without_it(self) -> None:
        """Its older files don't replace what another device did since."""
        for files in ({}, {"cache/x": "cache"}):
            with self.subTest(files):
                self.again(files)
                self.folder.mkdir(exist_ok=True)
                self.sync(self.a, self.a)
                self.put(self.b, NOTE, f"a day of work {len(files)}")
                self.sync(self.b, self.a)
                shutil.rmtree(self.folder)
                self.disk.rename(self.folder)
                self.sync(self.a, self.b, self.a)
                self.assertEqual((self.files(self.a)[NOTE], self.files(self.b)[NOTE]), (f"a day of work {len(files)}",) * 2)

    def test_a_disk_comes_back_after_an_earlier_version_ran(self) -> None:
        """That version's folders aren't noted. What is on the disk replaces nothing, and is kept."""
        self.again({})
        self.folder.mkdir()
        self.both(OLD)
        info = self.a.appdata.info(test_appdata_gone.APP)
        self.a.local.put(f"app:{test_appdata_gone.APP}", {**info, "folder_of": "a state before"})
        self.folder.parent.rename(self.folder.parent.with_name("away"))
        super().put(self.a, NOTE, "from that disk")         # nobody used the app since
        super().put(self.a, "data/more", "more from that disk")
        self.both(OLD)
        self.assertLessEqual({"from that disk", "more from that disk"}, set(self.kept(self.a)))

    def test_an_update_stopped_after_a_start_with_nothing(self) -> None:
        for number, files in enumerate(({}, {"cache/x": "cache"})):
            with self.subTest(files):
                self.again(files)
                self.folder.mkdir(exist_ok=True)
                self.sync(self.a, self.a, self.b, self.a)
                self.put(self.b, NOTE, f"note {number}")
                self.sync(self.b)
                finish = self.a.appdata._finish

                def stopped(*args):
                    finish(*args)
                    raise KeyboardInterrupt
                with mock.patch.object(self.a.appdata, "_finish", stopped), self.assertRaises(KeyboardInterrupt):
                    self.a.appdata.sync_app(self.a.target(test_appdata_gone.APP), quiet=True)
                self.put(self.a, OTHER, f"work since {number}")
                self.sync(self.a, self.b, self.a)
                self.assertEqual([self.files(one)[OTHER] for one in (self.a, self.b)], [f"work since {number}"] * 2)
                shutil.rmtree(self.disk)

    def test_a_folder_moved_to_another_disk(self) -> None:
        """As it was it is the same. Changed before the next pass it could be a new install: the account's stays, and the
        work done here is kept."""
        self.folder.rename(self.disk)
        shutil.copytree(self.disk, self.folder, copy_function=shutil.copy2)
        self.both(OLD)
        self.put(self.a, WORK, "new work")
        self.both({**OLD, WORK: "new work"})
        shutil.rmtree(self.disk)
        self.folder.rename(self.disk)
        shutil.copytree(self.disk, self.folder, copy_function=shutil.copy2)
        self.put(self.a, WORK, "newer work")
        self.both({**OLD, WORK: "new work"})
        self.assertIn("newer work", self.kept(self.a))


for inherited in [name for name in dir(test_appdata_gone.GoneTests) if name.startswith("test_")]:
    setattr(Tests, inherited, None)       # they run in their own file


if __name__ == "__main__":
    unittest.main()
