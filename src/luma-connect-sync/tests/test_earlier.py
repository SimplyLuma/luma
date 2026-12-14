# SPDX-License-Identifier: Apache-2.0
"""A state that another one took the place of is found in the account and becomes a version on this device."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_started_over as over  # noqa: E402
from luma_connect_sync import appdata, earlier  # noqa: E402

APP, ALL, CONFIG, NOTE, WORK = over.APP, over.ALL, over.CONFIG, over.NOTE, over.WORK
NAMES = {"one": "Desktop"}


class Tests(over.Tests):
    def lost(self) -> None:
        """Both devices as after an update to this version that came too late."""
        self.old(self.b)
        self.again({})
        self.sync(self.a, self.b, self.a)
        self.assertEqual(self.files(self.b), {})
        self.assertEqual(self.b.appdata.kept_versions(APP), [])

    def test_the_state_before(self) -> None:
        self.lost()
        account = earlier.Earlier(self.b.appdata, self.b.target(APP))
        head = self.b.engine.get(self.b.target(APP).zone, "head")[1]["snapshot"]
        rows = account.rows({self.b.hub.device: "Laptop"})
        self.assertNotIn(head, [row["state"] for row in rows])
        whole = [row for row in rows if row["files"] == len(ALL)]
        self.assertEqual({row["from"] for row in whole} & {"Laptop"}, {"Laptop"})
        state = next(row for row in whole if row["from"] == "Laptop")["state"]
        before = len(self.b.engine.list_blobs(account.zone))
        label = account.keep(state, {self.b.hub.device: "Laptop"})
        self.assertIn("Laptop (state of ", label)
        self.assertEqual((self.files(self.b), len(self.b.engine.list_blobs(account.zone))), ({}, before))
        self.assertEqual(account.keep(state, {self.b.hub.device: "Laptop"}), label)         # once
        self.assertEqual(len(self.b.appdata.kept_versions(APP)), 1)
        self.b.appdata.use_version(self.b.target(APP), label)
        self.assertEqual(self.files(self.b), ALL)
        self.sync(self.b, self.a)
        self.assertEqual((self.files(self.a), self.files(self.b)), (ALL, ALL))

    def test_a_piece_is_gone(self) -> None:
        self.lost()
        target = self.b.target(APP)
        account = earlier.Earlier(self.b.appdata, target)
        manifest = next(one for one in account.states() if len(appdata.view(one, "")) >= len(ALL))
        self.b.engine.delete_blobs(account.zone, [manifest["files"][NOTE]["p"][0][0]])
        with self.assertRaisesRegex(appdata.SnapshotAborted, "all of data/"):
            account.keep(manifest["_snapshot"], {})
        self.assertEqual(list((self.b.appdata.versions_root / APP).glob("*")), [])
        self.assertEqual(list((self.b.appdata.versions_root / APP).glob(".new-*")), [])

    def test_no_room(self) -> None:
        self.lost()
        account = earlier.Earlier(self.b.appdata, self.b.target(APP))
        state = account.states()[0]["_snapshot"]
        with mock.patch.object(earlier.shutil, "disk_usage", return_value=mock.Mock(free=1)), self.assertRaisesRegex(appdata.SnapshotAborted, "free space"):
            account.keep(state, {})
        with self.assertRaisesRegex(appdata.SnapshotAborted, "doesn't have that state"):
            account.keep("0" * 32, {})

    def test_what_isnt_a_state(self) -> None:
        """An app's own file that looks like one can name no other app, no place outside, and nothing that isn't there."""
        account = earlier.Earlier(self.b.appdata, self.b.target(APP))
        good = {key: value for key, value in account.states()[0].items() if not key.startswith("_")}

        def read(manifest: object) -> dict | None:
            return account._manifest(json.dumps(manifest, sort_keys=True).encode())
        self.assertIsNotNone(read(good))
        for bad in ({**good, "app": "org.example.Other"}, {**good, "owner": "x"}, {**good, "files": {"../x": {"t": "d"}}}, {**good, "files": 1}, [good], 1):
            self.assertIsNone(read(bad))
        self.assertIsNone(account._manifest(json.dumps(good, sort_keys=True, indent=1).encode()))

    def test_a_list_of_two_pieces(self) -> None:
        account = earlier.Earlier(self.b.appdata, self.b.target(APP))
        size = max(len(json.dumps({key: value for key, value in one.items() if not key.startswith("_")}, sort_keys=True)) for one in account.states())
        with mock.patch.object(appdata, "MANIFEST_PIECE", size * 2 // 3), mock.patch.object(earlier, "MANIFEST_PIECE", size * 2 // 3):
            self.put(self.b, WORK, "one more")
            self.sync(self.b)
            in_two = self.b.engine.get(self.b.target(APP).zone, "head")[1]
            self.assertEqual(len(in_two["manifest"]), 2)
            self.put(self.b, WORK, "and more")
            self.sync(self.b)
            self.assertIn(in_two["snapshot"], [one["_snapshot"] for one in account.states()])


# Only this file's own tests, not those of the class they build on.
for _name in [name for name in dir(over.Tests) if name.startswith("test_") and name not in vars(Tests)]:
    setattr(Tests, _name, None)


if __name__ == "__main__":
    unittest.main()
