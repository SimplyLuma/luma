# SPDX-License-Identifier: Apache-2.0
"""A Hub that answers with an older version of a record: refused by every device that knows a newer one."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync.crypto import CryptoError  # noqa: E402
from luma_connect_sync.engine import OlderState  # noqa: E402


class OlderStateTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        self.a.engine.save("apps", "one", "1")
        self.zone = self.a.engine.zone_id("apps")
        self.b.account.refresh()
        self.b.engine.refresh_zones()
        self.b.engine.fetch("apps")

    def hub_zone(self) -> dict:
        return self.fake.accounts[self.account]["zones"][self.zone]

    def back(self, records: dict) -> None:
        """The records as they were, told as if they had just changed."""
        with self.fake.lock:
            zone = self.hub_zone()
            zone["records"] = copy.deepcopy(records)
            seq = self.fake.bump(self.fake.accounts[self.account])
            for row in zone["records"].values():
                row["seq"] = seq
            zone["seq"] = seq

    def older(self, times: int = 2) -> dict:
        kept = copy.deepcopy(self.hub_zone()["records"])
        for number in range(times):
            self.assertTrue(self.a.engine.save("apps", "one", f"newer {number}")[0])
        self.b.engine.refresh_zones()
        self.b.engine.fetch("apps")
        return kept

    def test_a_fetch_keeps_the_newer_one(self) -> None:
        self.back(self.older())
        self.b.engine.refresh_zones()
        self.assertEqual(self.b.engine.fetch("apps"), [])
        self.assertEqual(self.b.engine.get("apps", "one"), (3, "newer 1"))

    def test_callers_with_a_copy_of_their_own(self) -> None:
        self.back(self.older())
        self.b.engine.refresh_zones()
        rows, _seq, _more = self.b.engine.changes_page(self.zone, 0)
        self.assertEqual(rows, [])

    def test_also_after_the_mirror_was_forgotten(self) -> None:
        self.back(self.older())
        self.b.engine.local.forget_zone(self.zone)
        self.b.engine.refresh_zones()
        self.assertEqual(self.b.engine.fetch("apps"), [])

    def test_a_write_brings_the_hub_forward(self) -> None:
        self.back(self.older(5))
        self.assertTrue(self.b.engine.save("apps", "one", "mine")[0])
        self.assertGreater(self.b.engine.get("apps", "one")[0], 6)
        self.a.engine.refresh_zones()
        self.a.engine.fetch("apps")
        self.assertEqual(self.a.engine.get("apps", "one")[1], "mine")

    def test_a_batch_brings_the_hub_forward(self) -> None:
        self.a.engine.save("apps", "two", "x")
        self.back(self.older(3))
        out = self.b.engine.save_many("apps", {"one": "mine", "two": "y", "three": "z"})
        self.assertEqual({name: saved for name, (saved, _now) in out.items()}, {"one": True, "two": True, "three": True})
        self.a.engine.refresh_zones()
        self.a.engine.fetch("apps")
        self.assertEqual([self.a.engine.get("apps", name)[1] for name in ("one", "two", "three")], ["mine", "y", "z"])

    def test_a_record_the_hub_dropped(self) -> None:
        self.older(3)
        self.back({})
        self.assertTrue(self.b.engine.save("apps", "one", "mine")[0])
        self.assertGreater(self.b.engine.get("apps", "one")[0], 4)

    def test_deleting_what_the_hub_dropped(self) -> None:
        self.older(3)
        self.back({})
        self.assertTrue(self.b.engine.save("apps", "one", None)[0])
        self.assertIsNone(self.b.engine.get("apps", "one")[1])

    def test_a_caller_that_is_behind_as_well_writes_nothing(self) -> None:
        self.back(self.older(5))
        with self.assertRaises(OlderState):
            self.b.engine.write(self.zone, "one", "mine", 0)
        with self.assertRaises(OlderState):
            self.b.engine.write_many(self.zone, [("one", "mine", 0), ("other", "o", 0)])
        self.assertEqual(len(self.hub_zone()["records"]), 2, "the others of the batch are written")

    def test_a_zone_made_again_starts_anew(self) -> None:
        self.older(5)
        kept = copy.deepcopy(self.hub_zone())
        self.a.engine.delete_zone("apps")
        self.assertTrue(self.a.engine.save("apps", "one", "again")[0])
        self.b.engine.refresh_zones()
        self.b.engine.fetch("apps")
        self.assertEqual(self.b.engine.get("apps", "one"), (1, "again"))
        self.assertTrue(self.b.engine.save("apps", "one", "goes on")[0])
        # and the zone before it, with its own keys, is never taken again
        self.fake.accounts[self.account]["zones"][self.zone] = kept
        self.back(kept["records"])
        self.b.engine.refresh_zones()
        with self.assertRaises(CryptoError):
            self.b.engine.fetch("apps")
        self.assertEqual(self.b.engine.get("apps", "one"), (2, "goes on"))

    def test_after_an_update_the_versions_are_read_once(self) -> None:
        self.older(2)
        for device in (self.b,):
            device.engine.local.db.execute("DELETE FROM versions")
            device.engine.local.db.execute("DELETE FROM kv WHERE key LIKE 'versions_read:%' OR key LIKE 'zone_made:%'")
        kept = copy.deepcopy(self.hub_zone()["records"])
        self.b.engine.refresh_zones()
        self.assertEqual(self.b.engine.fetch("apps"), [])
        self.assertEqual(self.b.engine.local.newest(self.zone, "one"), 3)
        self.assertEqual(kept, self.hub_zone()["records"])


if __name__ == "__main__":
    unittest.main()
