# SPDX-License-Identifier: Apache-2.0
"""One test per cause that the generated histories (app_state_histories.py) found in AppData."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_appdata_room as room  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP = room.APP


class WholeTests(room.one.OneStateTests):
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
        version, = self.b.appdata.versions(self.b.target(APP))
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

    def test_a_large_file_s_name_in_a_manifest_is_a_digest(self) -> None:
        self.assertFalse(appdata._file_ok({"t": "f", "s": 5, "h": "../../x", "large": "dev"}, False))


if __name__ == "__main__":
    unittest.main()
