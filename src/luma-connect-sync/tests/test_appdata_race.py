# SPDX-License-Identifier: Apache-2.0
"""Another device sends between this device's merge and its send."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP = "org.example.Kiln"


class RaceTests(test_sync.Base):
    def race(self, first: tuple[str, str], meanwhile: tuple[str, str]) -> tuple:
        """The desktop changes "one", the laptop sends ``first`` before the desktop syncs and ``meanwhile`` before its send."""
        a, b = self.device("Desktop"), self.device("Laptop")
        a.account.setup(a.account.begin_setup().entropy)
        self.joined(a, b)

        def put(device, name: str, text: str) -> None:
            time.sleep(0.003)
            path = device.target(APP).folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        def sync(*devices) -> None:
            for device in devices:
                device.appdata.sync_app(device.target(APP), quiet=True)

        with mock.patch.object(appdata, "dconf_paths", lambda _app: []):
            put(a, "one", "1")
            put(a, "two", "2")
            sync(a, b)
            put(a, "one", "edited on the desktop")
            put(b, *first)
            sync(b)
            real, sent = a.appdata.publish, []

            def publish(*args):
                if not sent:
                    sent.append(1)
                    put(b, *meanwhile)
                    sync(b)
                return real(*args)
            with mock.patch.object(a.appdata, "publish", publish):
                sync(a)
            sync(b, a)
        self.assertEqual(test_sync.tree(a.target(APP).folder), test_sync.tree(b.target(APP).folder))
        return a, test_sync.tree(a.target(APP).folder)

    def test_a_change_made_here_stays(self) -> None:
        _a, files = self.race(("two", "edited on the laptop"), ("three", "new on the laptop"))
        self.assertEqual(files, {"one": b"edited on the desktop", "two": b"edited on the laptop", "three": b"new on the laptop"})

    def test_a_file_the_other_device_changes_twice_is_no_conflict(self) -> None:
        a, files = self.race(("two", "edited on the laptop"), ("two", "edited again"))
        self.assertEqual(files, {"one": b"edited on the desktop", "two": b"edited again"})
        self.assertEqual(a.local.get("conflicts", []), [])
        self.assertEqual([path for path in a.appdata.versions_root.rglob("*") if path.is_file()], [])


if __name__ == "__main__":
    unittest.main()
