# SPDX-License-Identifier: Apache-2.0
"""What was taken is on the disk before it replaces the app's folder."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_gone  # noqa: E402
from luma_connect_sync import appdata, sync as syncmod  # noqa: E402

NOTE, OTHER = test_appdata_gone.NOTE, test_appdata_gone.OTHER
APP, OTHER_APP = "org.example.Kiln", "org.example.Zither"


class Tests(test_appdata_gone.GoneTests):
    def test_written_before_the_swap(self) -> None:
        self.put(self.a, NOTE, "note 2")
        self.sync(self.a)
        folder, seen = self.b.target(APP).folder, []

        def written(_staging) -> None:
            new = [p for p in folder.parent.glob(f".{folder.name}.luma-sync-*") if (p / NOTE).is_file()]
            seen.append(([(p / NOTE).read_text() for p in new], (folder / NOTE).read_text()))
        with mock.patch.object(appdata, "write_out", written):
            self.sync(self.b)
        self.assertEqual(seen, [(["note 2"], "note 1")])
        self.assertEqual(self.files(self.b)[NOTE], "note 2")


for inherited in [name for name in dir(test_appdata_gone.GoneTests) if name.startswith("test_")]:
    setattr(Tests, inherited, None)       # they run in their own file


if __name__ == "__main__":
    unittest.main()
