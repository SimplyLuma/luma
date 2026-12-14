# SPDX-License-Identifier: Apache-2.0
"""A Hub that serves records as they were before, restored or on purpose: no device goes back, in any collection."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402


class OlderRecordTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.c = self.device("Desktop"), self.device("Laptop"), self.device("Third")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        for device in (self.b, self.c):
            self.joined(self.a, device)
        for value in range(3):
            self.assertTrue(self.a.engine.save("apps", "one", value)[0])
        self.zone = self.a.engine.zone_id("apps")
        self.read(self.b)
        self.before = copy.deepcopy(self.hub_zone()["records"])
        for value in (3, 4):
            self.a.engine.save("apps", "one", value)
        self.a.engine.save("apps", "two", "new")
        self.read(self.b)

    def hub_zone(self) -> dict:
        return self.fake.accounts[self.account]["zones"][self.zone]

    def read(self, *devices) -> list:
        for device in devices:
            device.engine.refresh_zones()
            device.engine.fetch("apps")
        return [device.engine.get("apps", "one")[1] for device in devices]

    def restore(self) -> None:
        with self.fake.lock:
            records = copy.deepcopy(self.before)
            for row in records.values():
                row["seq"] = self.fake.bump(self.fake.accounts[self.account])
            self.hub_zone()["records"] = records
            if "seq" in self.hub_zone():
                self.hub_zone()["seq"] = row["seq"]

    def test_the_newer_value_stays(self) -> None:
        self.restore()
        self.assertEqual(self.read(self.a, self.b), [4, 4])
        self.assertEqual(self.read(self.c), [2])        # it never saw anything newer

    def test_the_next_write_reaches_everyone_with_one_sight_of_it(self) -> None:
        self.restore()
        self.read(self.a)
        self.assertEqual(self.a.engine.save("apps", "one", "next"), (True, "next"))
        self.assertEqual(self.read(self.a, self.b, self.c), ["next"] * 3)
        for device, value in ((self.b, "b"), (self.c, "c"), (self.a, "a")):
            self.read(device)
            self.assertTrue(device.engine.save("apps", "one", value)[0])
            self.assertEqual(self.read(self.a, self.b, self.c), [value] * 3)

    def test_a_write_before_anything_was_read(self) -> None:
        self.restore()
        self.assertTrue(self.a.engine.save("apps", "one", "next")[0])
        self.assertEqual(self.a.engine.save_many("apps", {"two": "more", "one": "last"}), {"two": (True, "more"), "one": (True, "last")})
        self.assertEqual(self.read(self.b, self.c), ["last"] * 2)
        self.assertEqual(self.b.engine.get("apps", "two")[1], "more")

    def test_two_devices_write_after_it(self) -> None:
        self.restore()
        self.assertTrue(self.a.engine.save("apps", "one", "a")[0])
        self.assertEqual(self.b.engine.save("apps", "one", "b"), (False, "a"))      # a conflict like any other

    def test_without_the_mirror(self) -> None:
        zone, engine = self.zone, self.b.engine
        self.assertIn("one", [row[0] for row in engine.changes(zone, 0)])       # all of it once more is fine
        self.restore()
        self.assertEqual([row[1] for row in engine.changes(zone, 0) if row[0]], [])
        saved, *_ = engine.write(zone, "one", "next", engine.get("apps", "one")[0], pad=True)
        self.assertTrue(saved)
        self.assertEqual(self.read(self.a, self.c), ["next"] * 2)

    def test_a_deletion_stays_one(self) -> None:
        self.a.engine.save("apps", "one", None)
        self.read(self.b)
        self.restore()
        self.assertEqual(self.read(self.a, self.b), [None, None])

    def test_a_zone_made_again_counts_from_one(self) -> None:
        self.a.engine.delete_zone("apps")
        self.a.engine.save("apps", "one", "other zone")
        self.assertEqual(self.read(self.a, self.b, self.c), ["other zone"] * 3)


if __name__ == "__main__":
    unittest.main()
