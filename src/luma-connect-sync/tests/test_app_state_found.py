# SPDX-License-Identifier: Apache-2.0
"""Histories the generated ones found, shrunk. Each names the decision of the app data contract it went against."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import app_state_apart as apart  # noqa: E402
import app_state_histories as histories  # noqa: E402
from luma_connect_sync import appdata, appuse  # noqa: E402


class Found(unittest.TestCase):
    def good(self, steps: str, profile: str, app: str, devices: int = 2, old: tuple[str, ...] = ()) -> None:
        names = ["Desk", "Lap", "Tab"][:devices]
        history = {"seed": 0, "profile": profile, "app": app, "devices": names, "old": list(old), "steps": json.loads(steps)}
        fault = histories.trial(history, "new")
        self.assertIsNone(fault, fault and histories.report(history, fault))

    def test_the_power_goes_while_a_state_is_sent(self) -> None:
        """22: the note about the folder is on the disk before anything counts on it."""
        self.good('[["edit", "Desk", "doc", 1, 2], ["sync", "Desk"], ["edit", "Desk", "doc", 3, 6], ["sync", "Desk", "power", 16], '
                  '["edit", "Desk", "set", 2, 8]]',
                  "power", "docs")

    def test_installed_again_both_empty(self) -> None:
        """21, 35: an empty library never replaces the account's."""
        self.good('[["edit", "Desk", "start", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["reinstall", "Lap", "empty", 1, 2], '
                  '["edit", "Lap", "first", 0, 3]]',
                  "again", "library")

    def test_a_clock_ten_years_behind(self) -> None:
        """11, 24, 37: a wrong date ends no kept version."""
        self.good('[["edit", "Desk", "add", 2, 2], ["clock", "Desk", -87600], ["sync", "Desk"], ["edit", "Desk", "add", 1, 3], '
                  '["sync", "Desk"], ["pick", "Desk", 0], ["sync", "Desk"], ["edit", "Desk", "add", 1, 5]]',
                  "dates", "library")

    def test_the_hub_is_from_before_the_app(self) -> None:
        """23, 36: the zone was made again by another device."""
        self.good('[["hub", "save"], ["edit", "Lap", "play", 3, 9], ["sync", "Lap"], ["hub", "restore"]]',
                  "hub", "library")

    def test_the_hub_counts_on_from_an_earlier_number(self) -> None:
        """23, 36: other changes have the numbers of those it lost."""
        self.good('[["edit", "Desk", "play", 3, 1], ["edit", "Desk", "vacuum", 3, 2], ["sync", "Desk"], ["hub", "save"], '
                  '["edit", "Lap", "play", 3, 9], ["sync", "Lap"], ["edit", "Desk", "play", 3, 10], ["hub", "restore"]]',
                  "hub", "library")

    def test_merged_on_another_device(self) -> None:
        """31, 31a: it is offered nowhere any more."""
        self.good('[["edit", "Desk", "doc", 1, 4], ["edit", "Lap", "doc", 3, 8], ["sync", "Desk"], ["sync", "Lap"], '
                  '["edit", "Lap", "merge", 1, 12]]',
                  "largemerges", "docs")

    def test_used_last_goes_out_again(self) -> None:
        """36: the state used last goes out again, whoever syncs first."""
        self.good('[["edit", "Desk", "play", 3, 1], ["sync", "Desk"], ["sync", "Lap"], ["hub", "save"], ["edit", "Desk", "play", 3, 9], '
                  '["edit", "Lap", "play", 3, 10], ["sync", "Lap"], ["hub", "restore"], ["sync", "Desk"]]',
                  "hub", "library")

    def test_used_last_goes_out_again_the_other_way(self) -> None:
        """36: the state used last goes out again, whoever syncs first."""
        self.good('[["edit", "Desk", "play", 3, 1], ["sync", "Desk"], ["sync", "Lap"], ["hub", "save"], ["edit", "Lap", "play", 3, 9], '
                  '["edit", "Desk", "play", 3, 10], ["sync", "Desk"], ["hub", "restore"], ["sync", "Lap"]]',
                  "hub", "library")

    def test_reset_in_its_folder_both_empty(self) -> None:
        """21, 35: the same folder, another library."""
        self.good('[["edit", "Desk", "start", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["reinstall", "Lap", "reset", 1, 4]]',
                  "again", "library")

    def undone(self, user: str) -> None:
        """Both use a state with a large file that is on Desk. ``user`` goes to an older version, then back again."""
        steps = [["edit", "Desk", "doc", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Lap", "doc", 1, 3], ["edit", "Desk", "doc", 1, 5],
                 ["sync", "Lap"], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Desk", "big", 1, 7], ["sync", "Desk"], ["sync", "Lap"],
                 ["edit", "Lap", "doc", 2, 9], ["sync", "Lap"], ["sync", "Desk"]]
        made = histories.adapter("new")
        self.addCleanup(made.close)
        world = histories.World({"seed": 0, "profile": "parts", "app": "docs", "devices": ["Desk", "Lap"], "old": [], "steps": steps}, made)

        def go(*some) -> None:
            for step in some:
                world.now += 60_000
                if world.step(step, histories.told(step)) is not False:
                    world.check(histories.told(step))
        both = ["sync", user], ["sync", "Desk"], ["sync", "Lap"], ["sync", "Desk"]
        go(*steps)
        before, known = {d: made.read(d) for d in ("Desk", "Lap")}, {row[0] for row in made.versions(user)}
        self.assertTrue([value for value in before["Desk"].values() if histories.is_large(value)])
        go(["pick", user, 0], *both)
        self.assertFalse([value for value in made.read("Desk").values() if histories.is_large(value)])
        at, = (at for at, row in enumerate(made.versions(user)) if row[0] not in known)
        go(["pick", user, at], *both)
        self.assertEqual({d: made.read(d) for d in ("Desk", "Lap")}, before)
        world.finish()

    def test_going_back_undoes_on_the_device_that_has_the_large_file(self) -> None:
        """40b: as before on every device."""
        self.undone("Desk")

    def test_going_back_undoes_on_the_other_device(self) -> None:
        """40b: the device that keeps the file with a version puts it back by itself."""
        self.undone("Lap")

    def test_installed_again_and_not_opened_yet(self) -> None:
        """38: the data is there ahead of the first start."""
        self.good('[["edit", "Desk", "add", 1, 1], ["sync", "Desk"], ["reinstall", "Desk", "none", 1, 3]]',
                  "again", "library")

    def test_settings_of_a_new_device_go_whole(self) -> None:
        """1, 32: settings the account's state has none of don't stay."""
        self.good('[["edit", "Desk", "doc", 3, 1], ["edit", "Desk", "set", 1, 2], ["edit", "Lap", "doc", 1, 5], ["sync", "Lap"]]',
                  "settings", "settings")

    def test_settings_of_the_side_that_lost(self) -> None:
        """32: they are kept, not mixed into the other state."""
        self.good('[["edit", "Desk", "doc", 3, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Desk", "start", 1, 6], '
                  '["edit", "Lap", "set", 1, 8], ["edit", "Desk", "doc", 1, 9]]',
                  "settings", "settings")

    def test_settings_changed_and_the_folder_gone(self) -> None:
        """8, 32: they go out, the files come back."""
        self.good('[["edit", "Desk", "doc", 2, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Lap", "set", 1, 6], '
                  '["bad", "Lap", "missing"], ["sync", "Lap"]]',
                  "settings", "settings")

    def test_a_record_that_is_no_object(self) -> None:
        """25: it stops its own app only."""
        for seed in (2, 27):
            with self.subTest(seed):
                self.assertIsNone(apart.trial(seed, "record"))

    def test_a_version_without_anothers_large_file(self) -> None:
        """One folder is one state: the version used lacks the file, so it goes, and nobody brings it back."""
        self.good('[["edit", "Lap", "start", 1, 8], ["sync", "Lap"], ["edit", "Lap", "big", 0, 14], ["edit", "Desk", "doc", 1, 13], '
                  '["sync", "Desk"], ["sync", "Lap"], ["pick", "Desk", 0]]',
                  "offers", "both")

    def test_a_large_file_that_came_back_is_deleted(self) -> None:
        """40b: waited for only until it is in the folder; deleted there before the next sync, it is gone."""
        self.good('[["edit", "Desk", "add", 1, 1], ["edit", "Lap", "big", 1, 3], ["sync", "Desk"], ["sync", "Lap"], ["pick", "Lap", 0], '
                  '["edit", "Lap", "del-big", 2, 5], ["edit", "Lap", "add", 1, 6]]',
                  "largemerges", "library")

    def test_settings_changed_on_both_and_the_folder_gone(self) -> None:
        """8: a missing folder is no change, so what is kept is the files and the settings, not the settings alone."""
        self.good('[["edit", "Desk", "doc", 2, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Lap", "set", 1, 3], '
                  '["edit", "Desk", "set", 1, 5], ["sync", "Desk"], ["bad", "Lap", "missing"], ["sync", "Lap"]]',
                  "settings", "settings")

    def test_a_list_that_holds_a_number(self) -> None:
        """25: "tied" and "merged" of a state are checked like every other field."""
        self.assertIsNone(apart.trial(8, "manifest"))

    def test_one_file_nobody_can_read(self) -> None:
        """17: the row says so, with its path."""
        self.assertIsNone(apart.trial(0, "unreadable"))

    def test_a_large_file_the_version_never_had(self) -> None:
        """40a: Lap's state names Desk's file and Lap never had it. Desk saved another since: that one stays when Lap's state is used."""
        for who in ("Desk", "Lap"):
            with self.subTest(who):
                self.good('[["edit", "Desk", "big", 1, 9], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Lap", "doc", 1, 10], ["edit", "Desk", "big", 1, 11], '
                          f'["edit", "Desk", "doc", 1, 12], ["sync", "Desk"], ["sync", "Lap"], ["pick", "{who}", 0], ["sync", "{who}"]]',
                          "parts", "docs")

    def test_a_large_file_the_version_left_out(self) -> None:
        """40a: not readable, or only on that device by choice, when the version was made; the file here isn't in the account yet."""
        for seed in (7, 8):
            with self.subTest(seed):
                self.assertIsNone(apart.trial(seed, "chosen"))

    def test_a_large_file_the_versions_folder_lacked(self) -> None:
        """40a: it isn't in the state used, and is kept with the one replaced."""
        self.good('[["edit", "Desk", "doc", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["edit", "Lap", "doc", 1, 10], ["edit", "Desk", "big", 1, 11], '
                  '["edit", "Desk", "doc", 1, 12], ["sync", "Desk"], ["sync", "Lap"], ["pick", "Desk", 0], ["sync", "Desk"], ["sync", "Lap"]]',
                  "parts", "docs")

    def test_reset_after_it_was_installed_again(self) -> None:
        """21: both times the app began anew. The first new library, in the folder of the app that was installed again, was
        taken for the app's way of saving, so the second one went to every device, and nothing was kept (again, 63). Since 45 c
        and k the second goes out, and the account's state it replaces is an automatic version."""
        for first in ("equal", "reset"):
            with self.subTest(first):
                self.good(f'[["edit", "Desk", "play", 3, 3], ["sync", "Desk"], ["reinstall", "Desk", "{first}", 2, 4], ["edit", "Desk", "first", 0, 5], '
                          '["sync", "Desk"], ["reinstall", "Desk", "reset", 3, 7]]',
                          "again", "library")

    def test_installed_again_where_settings_were_all_there_was(self) -> None:
        """21: a new folder with the app's own settings in it is a first start, too (again with many resets, 10 and 172)."""
        self.good('[["edit", "Desk", "set", 1, 1], ["sync", "Desk"], ["reinstall", "Desk", "reset", 1, 4], ["edit", "Desk", "first", 0, 5], ["edit", "Desk", "set", 1, 6]]',
                  "again", "both")
        self.good('[["edit", "Desk", "set", 1, 1], ["sync", "Desk"], ["edit", "Desk", "doc", 1, 4], ["sync", "Lap"], ["reinstall", "Lap", "reset", 1, 10], ["edit", "Lap", "set", 2, 13]]',
                  "again", "docs")

    def test_a_version_that_differs_only_by_the_apps_own_writes_is_chosen(self) -> None:
        """7, 45 i: the version chosen goes out. It held the library before the app wrote to it by itself (an automatic one),
        so it was "unchanged" against the account's, and the choice was dropped while the device said it was synced (person, 76)."""
        self.good('[["edit", "Desk", "play", 3, 2], ["sync", "Desk"], ["sync", "Tab"], ["edit", "Tab", "start", 2, 3], ["sync", "Tab"], ["pick", "Desk", 2]]',
                  "person", "both", 3)

    def test_an_empty_library_reset_twice(self) -> None:
        """35: also between two empty libraries the account's stays (again with many resets, 168); since 45 c and k the second
        new start goes out over it, and it is an automatic version."""
        self.good('[["edit", "Desk", "start", 1, 1], ["sync", "Desk"], ["sync", "Lap"], ["reinstall", "Lap", "reset", 1, 3], ["sync", "Lap"], ["reinstall", "Lap", "reset", 1, 5]]',
                  "again", "library")

    def test_a_chosen_version_is_deleted_elsewhere_meanwhile(self) -> None:
        """7, 14: the choice is refused, and what was kept for it goes: the other device's sweep may have taken its pieces, so it
        was a version nobody could open (picks, 300 and 397)."""
        self.good('[["edit", "Lap", "set", 2, 8], ["edit", "Tab", "set", 2, 9], ["edit", "Desk", "doc", 1, 14], ["sync", "Desk"], ["sync", "Lap"], '
                  '["pick", "Tab", 2, "race", 0, "Lap"]]',
                  "picks", "docs", 3)
        self.good('[["edit", "Lap", "play", 2, 3], ["sync", "Lap"], ["edit", "Desk", "play", 2, 7], ["edit", "Lap", "start", 3, 10], ["sync", "Desk"], '
                  '["pick", "Lap", 3, "race", 0, "Desk"]]',
                  "picks", "library")

    @unittest.skipUnless(os.environ.get("LUMA_OLD_SYNC"), "needs an older version's code")
    def test_updated_while_the_app_is_open(self) -> None:
        """1, 20: nothing is in the new place yet, and the folder is what the old place has, where every device finds it: synced.
        What the app wrote since isn't (older@43, 228)."""
        steps = '[["edit", "Desk", "play", 2, 2], ["sync", "Desk"], ["update", "Desk"], ["open", "Desk"], ["sync", "Desk"]'
        for more in (']', ', ["edit", "Desk", "play", 2, 3], ["sync", "Desk"]]'):
            with self.subTest(more):
                self.good(steps + more, "older", "library", old=("Desk", "Lap"))
        with mock.patch.object(appdata.AppData, "local_changed", lambda *_a: False), mock.patch.object(appuse.UseLog, "count", lambda *_a: 0), \
                self.assertRaisesRegex(AssertionError, "false-synced"):
            self.good(steps + more, "older", "library", old=("Desk", "Lap"))


if __name__ == "__main__":
    unittest.main()
