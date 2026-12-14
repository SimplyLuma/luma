# SPDX-License-Identifier: Apache-2.0
"""What the stores (passwords, Wi-Fi, app sign-ins, settings) rely on: files that are on the disk, clocks that can't decide
alone, records that may make no sense, and a Hub that may be older than this device."""
from __future__ import annotations

import copy
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
import test_store_mark as marks  # noqa: E402
from luma_connect_sync import clock, keystore  # noqa: E402

YEAR = 365 * 86_400_000
ACCENT = f"{base.LOOK}/accent-color"


class ClockTests(unittest.TestCase):
    def test_a_clock_that_runs_ahead_decides_nothing(self) -> None:
        now = int(time.time() * 1000)
        ahead, later, before = [now + YEAR, 0, "x"], [now, 0, "b"], [now - 5, 0, "a"]
        self.assertTrue(clock.newer(later, before) and not clock.newer(before, later))
        self.assertTrue(clock.newer(later, ahead))          # written on top of it
        self.assertFalse(clock.newer(ahead, ahead))
        self.assertTrue(clock.newer([now + 60_000, 0, "x"], later))

    def test_no_tick_follows_one(self) -> None:
        local = {"t": [int(time.time() * 1000) + YEAR, 4]}
        local_ = mock.Mock(get=lambda key, default=None: local.get(key, default), put=local.__setitem__)
        said = clock.tick(local_, "t", "me", [int(time.time() * 1000) + 2 * YEAR, 0, "x"])
        self.assertFalse(clock.ahead(said))
        self.assertLess(said, clock.tick(local_, "t", "me"))


class DurableTests(unittest.TestCase):
    def test_on_the_disk_before_the_old_one_is_gone(self) -> None:
        with base.tempfile.TemporaryDirectory() as folder:
            store, steps = keystore.FileKeystore(Path(folder)), []
            store.put("any-sign-in", "values", b"1")
            sync, replace = os.fsync, Path.replace
            with mock.patch.object(os, "fsync", lambda handle: (steps.append("sync"), sync(handle))), \
                    mock.patch.object(Path, "replace", lambda self, to: (steps.append("replace"), replace(self, to))[1]):
                store.put("any-sign-in", "values", b"2")
            self.assertEqual((steps, store.get("any-sign-in", "values")), (["sync", "replace", "sync"], b"2"))


class StoreRuleTests(marks.StoreMarkTests):
    """Each with a password, a network and an app's sign-in, and the accent colour."""
    def start_all(self) -> None:
        self.start_with({"one": "value 1", "two": "value 1"})

    def rewrite(self, zone: str, change) -> None:
        """Another device's record, changed: ``change(name, value)`` gives what it writes instead, None for nothing."""
        member = self.members[self.account]
        member.account.refresh()
        member.engine.refresh_zones()
        member.engine.fetch(zone)
        for name, (_version, value, _writer) in list(member.engine.all(zone).items()):
            if value is not None and (new := change(name, copy.deepcopy(value))) is not None:
                self.assertTrue(member.engine.save(zone, name, new)[0])

    def accent(self, value: str | None = None) -> str:
        if value:
            self.backend.write(base.LOOK, "accent-color", "s", f"'{value}'")
        return self.backend.read(base.LOOK, "accent-color")[1].strip("'")

    def test_a_mark_cut_short_deletes_nothing(self) -> None:
        self.start_all()
        for text in ("", '{"id": "1'):
            self.mark_file.write_text(text)
            self.put("sign_ins", "one", None)
            self.cycles()
            self.same({"one": "value 1", "two": "value 1"}, ("sign_ins",))

    def test_records_from_a_clock_that_runs_ahead_dont_win_for_ever(self) -> None:
        self.start_all()
        self.accent("v1")
        self.cycles()
        late = lambda _name, value: {**value, "c": [value["c"][0] + YEAR, 0, value["c"][2]]} if "c" in value else None  # noqa: E731
        for zone in ("keychain", "wifi", "settings-appearance-shared"):
            self.rewrite(zone, late)
        self.cycles()
        self.accent("v2")
        for kind in ("passwords", "wifi"):
            self.put(kind, "one", f"value 2 {kind}")
        self.cycles()
        self.same({"one": "value 2", "two": "value 1"}, ("passwords", "wifi"))
        rows = self.held_by(self.account)
        self.assertEqual(rows["settings-appearance-shared"][ACCENT]["v"], "'v2'")
        self.assertFalse(clock.ahead(rows["settings-appearance-shared"][ACCENT]["c"]))
        self.rewrite("settings-appearance-shared", lambda name, value: {**value, "v": "'v3'", "c": [int(time.time() * 1000), 9, "z"]} if name == ACCENT else None)
        self.cycles()
        self.assertEqual(self.accent(), "v3")

    def test_one_record_that_makes_no_sense_stops_only_itself(self) -> None:
        self.start_all()
        self.accent("v1")
        self.cycles()
        bad = lambda name, value: {**value, "items": [7, {"attributes": None}]} if name.startswith("portal:") else {**value, "attributes": [1]} \
            if (value.get("attributes") or {}).get("account") == "one" else None  # noqa: E731
        self.rewrite("keychain", bad)
        self.rewrite("wifi", lambda _name, value: {**value, "s": 5} if bytes.fromhex(value["ssid"]) == b"one" else None)
        self.rewrite("settings-appearance-shared", lambda name, value: {"t": "s", "c": [int(time.time() * 1000) + 5, 0, "z"], "file": {"sha256": 3}}
                     if name.endswith("color-scheme") else {**value, "v": "'v2'", "c": [int(time.time() * 1000) + 5, 0, "z"]} if name == ACCENT else None)
        for kind in ("passwords", "wifi"):
            self.put(kind, "two", f"value 2 {kind}")
        self.cycles()
        self.assertEqual(self.accent(), "v2")
        for kind in ("passwords", "wifi"):
            self.assertEqual(self.holds(kind)["two"], f"value 2 {kind}")
            self.assertEqual(self.here(kind), {"one": f"value 1 {kind}", "two": f"value 2 {kind}"})
        self.assertEqual(self.here("sign_ins")["one"], "value 1 sign_ins")

    # What the Hub gives back from a backup is refused in engine.py, for every collection; until that is there:
    @unittest.expectedFailure
    def test_a_hub_put_back_takes_nothing_back(self) -> None:
        self.start_all()
        self.accent("v1")
        self.cycles()
        records = lambda: {zone: row["records"] for zone, row in self.fake.accounts[self.account]["zones"].items()}  # noqa: E731
        old = copy.deepcopy(records())
        for kind in marks.KINDS:
            self.put(kind, "one", f"value 2 {kind}")
        self.accent("v2")
        self.cycles()
        with self.fake.changed:
            for zone, rows in old.items():
                records()[zone].clear()
                records()[zone].update(copy.deepcopy(rows))
                for row in records()[zone].values():        # the Hub's own count goes on: the device is told of them again
                    row["seq"] = self.fake.accounts[self.account]["zones"][zone]["seq"] = self.fake.bump(self.fake.accounts[self.account])
        self.cycles(3)
        self.same({"one": "value 2", "two": "value 1"})
        self.assertEqual((self.accent(), self.held_by(self.account)["settings-appearance-shared"][ACCENT]["v"]), ("v2", "'v2'"))


for name in [n for n in dir(marks.StoreMarkTests) if n.startswith("test")]:
    setattr(StoreRuleTests, name, None)

if __name__ == "__main__":
    unittest.main()
