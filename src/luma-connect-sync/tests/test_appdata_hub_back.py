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

    def kept(self, device) -> list[str]:
        target = device.target(APP)
        return sorted((device.appdata.open_version(target, row["id"]) / "data/doc").read_text() for row in device.appdata.versions(target))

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
        self.assertEqual(self.kept(self.a), [])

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
