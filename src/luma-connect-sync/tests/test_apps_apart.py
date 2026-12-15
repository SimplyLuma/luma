# SPDX-License-Identifier: Apache-2.0
"""An app is the account's that was signed in when it was installed (device_data.Owners.whose_app): kept per app when
it is first seen, with the time the device says it was installed, against the sign-ins here. Apps installed under
another account stay on the device whatever the list of apps reads; apps installed after the return sync; an app whose
install nobody can place stays until the person gives it (ClaimDeviceData("apps:<app>")). What 1.luma.50 sent goes
back."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
from luma_connect_sync import apps, device_data, sync as sync_module  # noqa: E402
from luma_connect_sync.sync import PRESENCE  # noqa: E402

THEIRS, LATER, UNPLACED = "flatpak:org.example.OnlyB", "flatpak:org.example.Later", "flatpak:org.example.Unplaced"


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

    def offers(self) -> dict[str, str | None]:
        return {row["app"]: row.get("offer") for row in sync_module._whose(self.sync.owners)["apps_only_here"]}

    def test_the_rig_lists_store_apps_as_a_device_does(self) -> None:
        self.assertIn("store", apps.listable_kinds())

    def test_the_list_reads_empty_once_after_the_return(self) -> None:
        self.installed |= {"store:org.example.Store", "used:org.example.Tool"}     # every kind listed: 1.luma.50 ended the return
        self.a_then_b_then_a()
        self.listed(set())
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())
        self.assertEqual(self.sync.owners.only_here().get("apps"), 1)
        self.assertEqual(self.offers(), {THEIRS: None})         # installed under the other account: nothing to offer

    def test_the_list_misses_the_app_for_a_while_after_the_return(self) -> None:
        self.a_then_b_then_a()
        self.listed({f"flatpak:{base.APP}"}, 3)
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())

    def test_the_app_is_first_listed_long_after_the_return(self) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.installed.add(THEIRS)
        self.sign_in(self.account)
        self.listed({f"flatpak:{base.APP}"}, 4)
        self.cycles()
        self.sign_in(self.account)          # restarted, signed in again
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

    def test_an_app_installed_after_the_return_syncs_and_follows(self) -> None:
        self.a_then_b_then_a()
        self.installed.add(LATER)
        self.cycles()
        self.assertIn("org.example.Later", self.a_holds())
        self.listed(set(), 2)               # a list that reads empty never changes whose it is
        self.cycles()
        self.assertIn("org.example.Later", self.a_holds())
        self.assertNotIn("OnlyB", self.a_holds())
        self.assertEqual(self.offers(), {THEIRS: None})
        # and it follows to the account's other computer
        member = self.members[self.account]
        member.engine.fetch(apps.ZONE)
        self.assertIn(LATER, member.engine.all(apps.ZONE))
        self.assertNotIn(THEIRS, member.engine.all(apps.ZONE))

    def test_an_app_installed_again_after_the_return_is_this_accounts(self) -> None:
        self.a_then_b_then_a()
        self.installed.discard(THEIRS)
        self.born.pop(THEIRS)
        self.cycles()
        self.installed.add(THEIRS)          # removed and installed again, now: a new install time
        self.cycles()
        self.assertIn("OnlyB", self.a_holds())

    def test_an_app_whose_install_nobody_can_place_waits_for_the_person(self) -> None:
        self.a_then_b_then_a()
        self.unknown.add(UNPLACED)
        self.installed.add(UNPLACED)
        self.cycles()
        self.assertNotIn("Unplaced", self.a_holds())
        self.assertEqual(self.sync.owners.only_here().get("apps"), 2)
        self.assertEqual(self.offers(), {THEIRS: None, UNPLACED: sync_module.OFFER_APP})
        with self.assertRaises(device_data.Held):
            self.sync.claim_device_data(f"apps:{THEIRS}")       # known to be the other account's
        self.assertEqual(self.sync.claim_device_data(f"apps:{UNPLACED}"), [f"apps:{UNPLACED}"])
        self.cycles()
        self.assertIn("Unplaced", self.a_holds())
        self.assertEqual(self.offers(), {THEIRS: None})
        with self.assertRaises(Exception):
            self.sync.claim_device_data(f"apps:{UNPLACED}")     # offered once: it is the account's now
        self.listed(set())
        self.cycles()
        self.assertIn("Unplaced", self.a_holds())

    def test_an_app_of_the_other_account_without_a_time_waits_for_the_person_too(self) -> None:
        self.first_account()
        self.sign_in(self.other)
        self.unknown.add(THEIRS)
        self.installed.add(THEIRS)
        self.cycles()
        self.sign_in(self.account)
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())
        self.assertEqual(self.offers(), {THEIRS: sync_module.OFFER_APP})

    def test_on_a_device_only_one_account_used_every_app_syncs(self) -> None:
        self.first_account()
        self.unknown.add(UNPLACED)
        self.installed |= {UNPLACED, LATER}
        self.cycles()
        self.sign_in(self.account)
        self.cycles()
        held = self.a_holds()
        self.assertIn("Unplaced", held)
        self.assertIn("Later", held)
        self.assertEqual(self.offers(), {})

    def test_every_write_that_names_a_marked_app_is_refused(self) -> None:
        self.a_then_b_then_a()
        record = {"kind": "flatpak", "id": "org.example.OnlyB", "class": "computer", "from": self.sync.hub.device}
        with self.assertRaises(device_data.Held):
            self.sync.engine.save(apps.ZONE, THEIRS, record)
        with self.assertRaises(device_data.Held):
            self.sync.engine.save(apps.ZONE, PRESENCE + self.sync.hub.device, {"apps": [THEIRS]})
        self.assertNotIn("OnlyB", self.a_holds())

    # -- what 1.luma.50 sent
    def as_50_left_it(self, *names: str) -> None:
        """A device on 1.luma.50 after the list read empty once: the marks ended, the apps went to this account. That
        version kept no owners of apps and no sign-in times."""
        local, me = self.sync.local, self.sync.hub.device
        local.put("foreign:apps", [])
        local.delete("foreign:apps:checked")
        local.put("compared:apps", ["flatpak", "store", "used"])        # its return compared every kind, then ended
        local.delete("return:apps")
        local.put("apps_seen", sorted(self.installed))
        with mock.patch.object(self.sync.engine, "kept_apart", lambda *_: ""):
            for name in names:
                self.sync.engine.save(apps.ZONE, name, {"kind": "flatpak", "id": name.split(":")[1], "name": name,
                                                        "class": "computer", "from": me})
            presence = self.sync.engine.all(apps.ZONE)[PRESENCE + me][1]
            self.sync.engine.save(apps.ZONE, PRESENCE + me, {**presence, "apps": sorted({*presence["apps"], *names})})
        path = self.sync.owners.path
        data = json.loads(path.read_text())
        for key in ("app_owner", "sign_ins", "sign_ins_unknown", "sign_ins_since", "named"):
            data.pop(key, None)
        path.write_text(json.dumps(data))
        for name in names:
            self.assertIn(name.split(":")[1], self.a_holds())

    def hub_rows(self) -> dict[str, dict]:
        """Every record of the account as the Hub keeps it, by its name there."""
        zones = self.fake.accounts[self.account]["zones"]
        return {name: dict(row) for zone in zones.values() for name, row in zone["records"].items()}

    def test_what_1_luma_50_sent_goes_back_with_the_update(self) -> None:
        self.a_then_b_then_a()
        self.installed.add(LATER)
        self.cycles()
        self.unknown.add(UNPLACED)
        self.installed.add(UNPLACED)
        self.as_50_left_it(THEIRS, UNPLACED)
        before = self.hub_rows()
        self.sync = self.start()
        self.cycles()
        held = self.a_holds()
        self.assertNotIn("OnlyB", held)
        self.assertNotIn("Unplaced", held)
        self.assertIn("org.example.Later", held)        # installed after the return: this account's
        self.assertIn(base.APP, held)
        self.assertEqual(self.offers(), {THEIRS: None, UNPLACED: sync_module.OFFER_APP})
        # What the Hub sees of a record taken back: the name it already had for it (a keyed hash), now a deletion
        # sealed like any record; nothing that names the app in the clear.
        after = self.hub_rows()
        gone = {name for name, row in after.items() if row["deleted"] and name in before and not before[name]["deleted"]}
        self.assertEqual(len(gone), 2)
        self.assertEqual({name for name in after if name not in before and after[name]["deleted"]}, set())
        for text in ("OnlyB", "Unplaced", "org.example"):
            self.assertNotIn(text, json.dumps(after))
        self.listed(set())
        self.cycles()
        self.assertNotIn("OnlyB", self.a_holds())

    def test_what_1_luma_50_sent_goes_back_after_signing_in_again(self) -> None:
        self.a_then_b_then_a()
        self.as_50_left_it(THEIRS)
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
        self.as_50_left_it(THEIRS)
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
    def run_seeds(self, seeds, **how) -> None:
        import device_data_histories as histories
        self.addCleanup(histories.History.tearDownClass)
        histories.History.setUpClass()
        for seed in seeds:
            case = type("One", (histories.History,), {"MODE": "two", "SEED": seed, "ABSENT": True, **how})("runTest")
            result = unittest.TestResult()
            case.run(result)
            self.assertEqual([text[-600:] for _case, text in result.failures + result.errors], [], f"seed {seed}")

    def test_the_histories_that_found_it(self) -> None:
        """The seeds where 1.luma.50 sent an app of the other account: the list of apps read empty once at the return."""
        self.run_seeds((3, 17, 19), LARGE=True)

    def test_lists_of_apps_that_read_empty_or_short(self) -> None:
        """device_data_histories.py with the list of apps empty or short at any cycle, killed at any write."""
        self.run_seeds((3, 17, 19, *range(30, 40)), BLANK=True)


if __name__ == "__main__":
    unittest.main()
