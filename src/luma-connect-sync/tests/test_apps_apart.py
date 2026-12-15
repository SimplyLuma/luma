# SPDX-License-Identifier: Apache-2.0
"""Apps added while another account was signed in stay on the device and never reach the account signed in now
(sync._apps_apart, device_data.kept_apart): whatever the list of apps reads, and what 1.luma.50 sent goes back."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
from luma_connect_sync import apps, device_data  # noqa: E402
from luma_connect_sync.sync import PRESENCE  # noqa: E402

THEIRS = "flatpak:org.example.OnlyB"


class AppsApartTests(base.DeviceDataTests):
    def a_then_b_then_a(self, cycles: int = 3) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.cycles()
        self.installed.add(THEIRS)
        self.cycles()
        self.sign_in(self.account)
        self.cycles(cycles)

    def a_holds(self) -> str:
        """What the account holds now. A record taken back stays a sealed tombstone that names it: devices must read it to
        drop the record."""
        return json.dumps({zone: {name: value for name, value in rows.items() if value is not None}
                           for zone, rows in self.held_by(self.account).items()})

    def listed(self, names: set[str], count: int = 1) -> None:
        """The list of apps reads only these for some cycles: it wasn't read in full, nothing was removed."""
        installed, self.installed = self.installed, set(names)
        try:
            self.cycles(count)
        finally:
            self.installed = installed

    def test_the_rig_lists_store_apps_as_a_device_does(self) -> None:
        self.assertIn("store", apps.listable_kinds())

    def test_the_list_reads_empty_once_after_the_return(self) -> None:
        self.installed |= {"store:org.example.Store", "used:org.example.Tool"}     # every kind listed: 1.luma.50 ended the return
        self.a_then_b_then_a()
        self.listed(set())
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())
        self.assertEqual(self.sync.owners.only_here().get("apps"), 1)

    def test_the_list_misses_the_app_for_a_while_after_the_return(self) -> None:
        self.a_then_b_then_a()
        self.listed({f"flatpak:{base.APP}"}, 3)
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())

    def test_a_kind_the_account_had_none_of_reads_empty_at_the_return(self) -> None:
        self.installed.clear()
        self.first_account()
        self.sign_in(self.other)
        self.cycles()
        self.installed.add(THEIRS)
        self.cycles()
        self.sign_in(self.account)
        self.listed(set())
        self.cycles(3)
        self.assertNotIn("OnlyB", self.a_holds())

    def test_an_app_listed_first_after_the_return_stays_here(self) -> None:
        """Nothing tells an app a list missed until now from one added since: it stays here, unless the account has it."""
        self.a_then_b_then_a()
        self.installed.add("flatpak:org.example.Later")
        self.cycles()
        self.assertNotIn("org.example.Later", self.a_holds())
        self.assertEqual(self.sync.owners.only_here().get("apps"), 2)
        self.assertIn(base.APP, self.a_holds())

    def test_every_write_that_names_a_marked_app_is_refused(self) -> None:
        self.a_then_b_then_a()
        record = {"kind": "flatpak", "id": "org.example.OnlyB", "class": "computer", "from": self.sync.hub.device}
        with self.assertRaises(device_data.Held):
            self.sync.engine.save(apps.ZONE, THEIRS, record)
        with self.assertRaises(device_data.Held):
            self.sync.engine.save(apps.ZONE, PRESENCE + self.sync.hub.device, {"apps": [THEIRS]})
        self.assertNotIn("OnlyB", self.a_holds())

    # -- what 1.luma.50 sent
    def as_50_left_it(self) -> None:
        """A device on 1.luma.50 after the list read empty once: the marks ended, the app went to this account."""
        local, me = self.sync.local, self.sync.hub.device
        local.put("foreign:apps", [])
        local.delete("foreign:apps:checked")
        local.put("apps_seen", sorted(self.installed))
        self.sync.engine.save(apps.ZONE, THEIRS, {"kind": "flatpak", "id": "org.example.OnlyB", "name": THEIRS, "class": "computer", "from": me})
        presence = self.sync.engine.all(apps.ZONE)[PRESENCE + me][1]
        self.sync.engine.save(apps.ZONE, PRESENCE + me, {**presence, "apps": sorted({*presence["apps"], THEIRS})})
        self.assertIn("OnlyB", self.a_holds())

    def test_what_1_luma_50_sent_goes_back_with_the_update(self) -> None:
        self.a_then_b_then_a()
        self.as_50_left_it()
        self.sync = self.start()
        self.cycles()
        held = self.a_holds()
        self.assertNotIn("OnlyB", held)
        self.assertIn(base.APP, held)
        self.assertEqual(self.sync.owners.only_here().get("apps"), 1)
        self.listed(set())
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())
        self.assertTrue(device_data.returning(self.sync.local, "apps"))

    def test_what_1_luma_50_sent_goes_back_after_signing_in_again(self) -> None:
        self.a_then_b_then_a()
        self.as_50_left_it()
        self.sign_in(self.account)          # the same account again: what it had is carried, and checked
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())
        self.sign_in(self.other)            # and once more away and back
        self.cycles()
        self.sign_in(self.account)
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())

    def test_an_app_another_device_of_the_account_has_stays(self) -> None:
        self.a_then_b_then_a()
        self.as_50_left_it()
        member = self.members[self.account]
        self.held_by(self.account)
        member.engine.fetch(apps.ZONE)
        saved, _now = member.engine.save(apps.ZONE, THEIRS, {"kind": "flatpak", "id": "org.example.OnlyB", "name": THEIRS,
                                                             "class": "computer", "from": member.hub.device, "branch": "beta"})
        self.assertTrue(saved)
        self.sync = self.start()
        self.cycles()
        self.assertIn("OnlyB", self.a_holds())     # the account has it: it is the account's, written by whichever device


for name in [n for n in dir(base.DeviceDataTests) if n.startswith("test") and n not in vars(AppsApartTests)]:
    setattr(AppsApartTests, name, None)


class Histories(unittest.TestCase):
    def test_lists_of_apps_that_read_empty_or_short(self) -> None:
        """device_data_histories.py with the list of apps empty or short at any cycle, killed at any write."""
        import device_data_histories as histories
        self.addCleanup(histories.History.tearDownClass)
        histories.History.setUpClass()
        for seed in (3, 17, 19, *range(30, 36)):
            case = type("One", (histories.History,), {"MODE": "two", "SEED": seed, "ABSENT": True, "BLANK": True})("runTest")
            result = unittest.TestResult()
            case.run(result)
            self.assertEqual([text[-600:] for _case, text in result.failures + result.errors], [], f"seed {seed}")


if __name__ == "__main__":
    unittest.main()
