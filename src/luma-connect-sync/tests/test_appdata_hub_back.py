# SPDX-License-Identifier: Apache-2.0
"""A Hub that was restored from an earlier backup: the newer state stays here, the account gets it again, and nothing
says synced before that (contract 20, 23)."""
from __future__ import annotations

import copy
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_sync  # noqa: E402
from luma_connect_sync.hub import Offline  # noqa: E402

APP = "org.example.Boxes"


class HubBackTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        self.work(self.a, "first")
        self.sync(self.a, self.b)
        self.backup = copy.deepcopy(self.hub())

    def hub(self) -> dict:
        return {key: self.fake.accounts[self.account][key] for key in ("zones", "seq")}

    def restore(self) -> None:
        with self.fake.lock:
            self.fake.accounts[self.account].update(copy.deepcopy(self.backup))

    def work(self, device, text: str) -> None:
        path = device.target(APP).folder / "data/doc"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        test_sync.used(device, APP)

    def doc(self, device) -> str:
        return (device.target(APP).folder / "data/doc").read_text()

    def sync(self, *devices, quiet: bool = True) -> list[str]:
        out = []
        for device in devices:
            device.engine.refresh_zones()
            out.append(device.appdata.sync_app(device.target(APP), quiet=quiet))
        return out

    def kept(self, device, automatic: bool | None = None) -> list[str]:
        """The versions' docs; ``automatic``: only those kept automatically (True, 45 a) or only the person's (False)."""
        target = device.target(APP)
        return sorted((device.appdata.open_version(target, row["id"]) / "data/doc").read_text() for row in device.appdata.versions(target)
                      if automatic is None or row["automatic"] == automatic)

    def test_the_account_gets_it_again(self) -> None:
        self.work(self.a, "weeks of work")
        self.sync(self.a, self.b)
        self.restore()
        self.assertEqual(self.sync(self.a, quiet=False), ["waiting"], "the account hasn't got it")
        self.assertEqual(self.sync(self.a), ["synced"])
        third = self.device("Third")
        self.joined(self.a, third)
        self.sync(self.b, third, self.a, self.b)
        self.assertEqual([self.doc(d) for d in (self.a, self.b, third)], ["weeks of work"] * 3)
        # 45 f: "no version" means none of the person's; the state "weeks of work" replaced is
        # kept automatically, and the Hub gets that record again with the rest.
        self.assertEqual((self.kept(self.a, automatic=False), self.kept(self.a, automatic=True)), ([], ["first"]))

    def test_stopped_before_it_could(self) -> None:
        self.work(self.a, "weeks of work")
        self.sync(self.a)
        self.restore()
        with unittest.mock.patch.object(self.a.appdata, "publish", side_effect=Offline("away")), self.assertRaises(Offline):
            self.sync(self.a)
        self.assertNotEqual(self.a.appdata.info(APP)["state"], "synced")
        self.sync(self.a, self.b)
        self.assertEqual(self.doc(self.b), "weeks of work")

    def test_work_on_top_of_the_older_state_is_kept(self) -> None:
        self.work(self.a, "weeks of work")
        self.sync(self.a)
        self.restore()
        self.work(self.b, "made after the restore")     # b never saw the newer state
        self.sync(self.b, self.a, self.b, self.a)
        self.assertEqual(self.doc(self.a), self.doc(self.b))
        self.assertEqual({self.doc(self.a), *self.kept(self.a)} - {"first"}, {"weeks of work", "made after the restore"})

    def test_what_it_sends_again_over_keeps_what_it_replaces(self) -> None:
        """A Hub put back to an older head, whose newer one's pieces it still has; a device that only read the newer one
        gives it the Hub again (engine.send_again), over what another device wrote on top of the older head meanwhile. That
        is kept first wherever the newer one lacks any of it, as publish() does (45 a, j)."""
        target = self.b.target(APP)
        zone = self.a.engine.zone_id(target.zone)
        old = copy.deepcopy(self.backup["zones"][zone]["records"])
        for text in ("in between", "weeks of work"):
            self.work(self.a, text)
            self.sync(self.a)
        self.b.engine.refresh_zones(), self.b.engine.fetch(target.zone)       # read, not taken yet
        self.backup = copy.deepcopy(self.hub())         # the pieces were up before the backup, the head record not yet
        records = self.backup["zones"][zone]["records"]
        for name, row in old.items():
            if row["version"] < records[name]["version"]:
                records[name] = row
        self.restore()
        third = self.device("Third")
        self.joined(self.a, third)
        self.sync(third)
        self.assertEqual(self.doc(third), "first")
        self.work(third, "made after the restore")     # never saw the newer state
        self.sync(third)
        self.sync(self.b)
        self.assertNotIn("head", self.b.engine.behind(target.zone), "the Hub has it again")
        self.assertIn("made after the restore", self.kept(self.b), "kept before it was replaced, whether the third device comes back or not")
        self.sync(third, self.a, self.b, third)
        self.assertEqual(len({self.doc(d) for d in (self.a, self.b, third)}), 1)
        self.assertTrue({"weeks of work", "made after the restore"} <= {self.doc(self.a), *self.kept(self.a)})

    def test_a_version_deleted_here_and_kept_anew_after_the_restore(self) -> None:
        """A version deleted here after the backup, kept anew by another device after the Hub was put back (its state was the
        account's again): the deletion isn't sent again over it (45 a, j; gate: hub 102, the newer keep went unkept)."""
        self.work(self.b, "second")
        self.sync(self.b)
        first, = (row["id"] for row in self.b.appdata.versions(self.b.target(APP)) if row["automatic"])
        self.b.appdata.delete_version(self.b.target(APP), first)
        self.restore()
        self.work(self.a, "third")          # a never saw "second": "first" is what "third" replaces, kept by 45 a
        self.sync(self.a)
        self.assertIn("first", self.kept(self.a))
        self.sync(self.b, self.a)
        for device in (self.a, self.b):
            self.assertIn("first", self.kept(device), "the state kept after the restore went with a deletion from before it")

    def test_a_state_nobody_has_any_more(self) -> None:
        """Seen, never taken, and the device that made it is gone: what is here counts."""
        self.work(self.a, "weeks of work")
        self.sync(self.a)
        self.sync(self.b, quiet=False)
        self.restore()
        self.sync(self.b, self.b)
        self.assertEqual(self.doc(self.b), "first")
        self.work(self.b, "goes on")
        self.assertEqual(self.sync(self.b), ["synced"])

    def test_the_zone_is_gone(self) -> None:
        self.work(self.a, "weeks of work")
        self.sync(self.a, self.b)
        zone = self.a.engine.zone_id(self.a.target(APP).zone)
        for device in (self.a, self.b):
            device.engine.save("devices", "x", 1), device.engine.save("devices", "y", 1), device.engine.refresh_zones()
        del self.backup["zones"][zone]
        for name, row in self.hub()["zones"].items():
            if name != zone and name not in self.backup["zones"]:
                self.backup["zones"][name] = {**copy.deepcopy(row), "seq": 1}
        self.restore()
        self.assertEqual(self.sync(self.a, self.b, self.a), ["synced"] * 3)
        third = self.device("Third")
        self.joined(self.a, third)
        self.sync(third)
        self.assertEqual(self.doc(third), "weeks of work")


if __name__ == "__main__":
    unittest.main()
