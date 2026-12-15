# SPDX-License-Identifier: Apache-2.0
"""45 a: what a state holds is a database with its log, not the file alone."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luma_connect_sync.appfiles import lacks  # noqa: E402


def state(**files: dict) -> dict:
    return {"files": {rel.replace("_", "."): {"t": "f", **entry} for rel, entry in files.items()}}


class Lacks(unittest.TestCase):
    def test_the_same_file_beside_a_new_log_is_other_content(self) -> None:
        """The app wrote to its log only: the database's own bytes are the same, what it holds isn't (unreadable or not)."""
        self.assertTrue(lacks(state(lib_db={"h": "A"}), state(lib_db={"h": "A"}, **{"lib_db-wal": {"h": "W"}})))
        self.assertTrue(lacks(state(lib_db={"h": "A", "c": "C1"}), state(lib_db={"h": "A", "c": "C2"}, **{"lib_db-wal": {"h": "W"}})))

    def test_the_same_rows_in_another_layout_are_held(self) -> None:
        """A checkpoint: other bytes, the same content."""
        self.assertFalse(lacks(state(lib_db={"h": "A", "c": "C"}, **{"lib_db-wal": {"h": "W"}}), state(lib_db={"h": "B", "c": "C"})))
        self.assertFalse(lacks(state(lib_db={"h": "A"}, **{"lib_db-wal": {"h": "W"}}), state(other={"h": "X"}, lib_db={"h": "A"}, **{"lib_db-wal": {"h": "W"}})))

    def test_a_file_elsewhere_is_held(self) -> None:
        self.assertFalse(lacks(state(doc={"h": "D"}), state(moved={"h": "D"})))
        self.assertTrue(lacks(state(doc={"h": "D"}), state(doc={"h": "E"})))


if __name__ == "__main__":
    unittest.main()
