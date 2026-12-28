# SPDX-License-Identifier: Apache-2.0
"""The Hub without room, and what is freed on it (room.py)."""
from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_gone  # noqa: E402
from luma_connect_sync import appdata, room, sync as syncmod  # noqa: E402
from luma_connect_sync.hub import HubError  # noqa: E402

APP, OTHER = "org.example.Kiln", "org.example.Zither"
MIB = 1024 ** 2


class Rooms(test_appdata_gone.GoneTests):
    def used(self) -> int:
        return next(iter(self.fake.accounts.values()))["bytes"]

    def zone(self) -> dict:
        return next(iter(self.fake.accounts.values()))["zones"][self.a.engine.zone_id(self.a.target(APP).zone)]

    def fresh(self, *devices) -> None:
        for device in devices:
            device.account.state()
            device.engine.refresh_zones()

    def tidy(self, device, days: float = 0) -> int:
        self.fresh(device)
        key = f"loose:{APP}"
        device.local.put(key, {blob: at - days * 86400 for blob, at in device.local.get(key, {}).items()})
        return device.engine.room.tidy(device.appdata, device.target(APP))

    def write(self, device, app: str, size: int) -> None:
        path = device.target(app).folder / "data/big"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(size))

    def cycle(self, device) -> SimpleNamespace:
        rows = {app: device.target(app) for app in (APP, OTHER)}
        self.fresh(device)
        nothing = lambda *_a, **_k: None  # noqa: E731
        sync = SimpleNamespace(appdata=device.appdata, local=device.local, hub=device.hub, engine=device.engine, account=device.account, owners=None,
                               watcher=SimpleNamespace(quiet=lambda _app: True, is_running=lambda _app: False), emit=nothing, _count_held=nothing,
                               settings=lambda: {"categories": {"app_data": True}})
        sync._no_room = lambda error: syncmod.Sync._no_room(sync, error)
        sync._kv_prefix = lambda prefix: syncmod.Sync._kv_prefix(sync, prefix)
        with mock.patch.object(appdata, "targets", lambda _d="": rows):
            syncmod.Sync.sync_appdata(sync)
            sync.full = syncmod.Sync._full(sync, (device.account.known_state() or {}).get("usage") or {})
        return sync

    # -- freeing
    def test_earlier_states_go_after_some_days(self) -> None:
        for number in range(5):
            self.put(self.a, "data/note.txt", f"note {number}" * 1000)
            self.sync(self.a)
        before = len(self.zone()["blobs"])
        self.assertEqual(self.tidy(self.a), 0)
        self.assertEqual(self.tidy(self.a, days=6), 0)
        self.assertGreater(self.tidy(self.a, days=1.1), 5)
        self.assertLess(len(self.zone()["blobs"]), before)
        self.assertEqual(self.zone()["blobs"].keys(), self.a.appdata.named(self.a.target(APP)))
        self.sync(self.b)
        self.assertEqual(self.files(self.b), self.files(self.a))

    def test_sooner_when_the_account_fills_up(self) -> None:
        self.write(self.a, APP, 3 * MIB)
        self.sync(self.a)
        self.write(self.a, APP, 3 * MIB)
        self.sync(self.a)
        self.fake.quota = self.used() + MIB
        self.assertEqual(self.tidy(self.a), 0)
        self.assertGreaterEqual(self.tidy(self.a, days=1.1), 3)
        self.assertLess(self.used(), 4 * MIB)

    def test_a_wrong_clock_deletes_nothing(self) -> None:
        self.put(self.a, "data/note.txt", "next")
        self.sync(self.a)
        self.tidy(self.a)
        for ahead in (40, -40):
            with mock.patch.object(self.a.hub, "clock", lambda: (time.time() + ahead * 86400) * 1000):
                self.assertEqual(self.tidy(self.a, days=30), 0)

    def test_a_device_that_was_away_reads_its_files_again(self) -> None:
        self.write(self.b, APP, 3 * MIB)
        self.sync(self.b, self.a)
        big = self.files_raw(self.b)["data/big"]
        (self.a.target(APP).folder / "data/big").unlink()
        self.sync(self.a)
        self.tidy(self.a)
        self.assertGreater(self.tidy(self.a, days=8), 0)
        # B never heard of the deletion, changed another file, and what the account has began anew: it sends its state back.
        target, info = self.b.target(APP), self.b.appdata.info(APP)
        self.put(self.b, "data/note.txt", "from B")
        base = self.b.appdata.base_manifest(target)
        self.fresh(self.b)
        self.b.engine.fetch(target.zone)
        head = self.b.engine.get(target.zone, "head")[1]
        snapshot, manifest = self.b.appdata.snapshot(target, head["snapshot"], base)
        self.assertTrue(self.b.appdata.publish(target, snapshot, manifest))
        self.assertFalse(room.pieces(manifest) - self.zone()["blobs"].keys())
        self.assertNotEqual(info["base"], snapshot)
        self.fresh(self.a)
        self.sync(self.a)
        self.assertEqual(self.files_raw(self.a)["data/big"], big)

    def files_raw(self, device) -> dict[str, bytes]:
        return test_appdata_gone.test_sync.tree(device.target(APP).folder)

    def test_pieces_the_hub_lost_are_sent_again(self) -> None:
        self.write(self.a, APP, 2 * MIB)
        self.sync(self.a)
        lost = sorted(room.pieces(self.a.appdata.base_manifest(self.a.target(APP))))[:2]
        for blob in lost:
            self.zone()["blobs"].pop(blob)
        self.tidy(self.a)
        self.sync(self.a)
        self.assertFalse(self.a.appdata.named(self.a.target(APP)) - self.zone()["blobs"].keys())
        self.fresh(self.b)
        self.sync(self.b)
        self.assertEqual(self.files_raw(self.b), self.files_raw(self.a))

    def test_whoever_is_about_to_publish_looks_again(self) -> None:
        target = self.b.target(APP)
        self.put(self.a, "data/note.txt", "two")
        self.sync(self.a)
        self.tidy(self.a)
        self.fresh(self.b)
        self.sync(self.b)
        self.put(self.b, "data/note.txt", "three")
        publish = self.b.appdata.publish

        def late(*args):
            self.b.appdata.publish = publish
            self.assertGreater(self.tidy(self.a, days=8), 0)        # between B's upload and its head
            return publish(*args)
        self.b.appdata.publish = late
        self.sync(self.b)
        self.assertEqual(self.b.engine.get(target.zone, "head")[1]["snapshot"], self.b.appdata.info(APP)["base"])
        self.assertFalse(self.b.appdata.named(target) - self.zone()["blobs"].keys())

    # -- no room
    def test_an_app_that_does_not_fit_isnt_started_and_the_next_goes_on(self) -> None:
        self.fake.quota = self.used() + 2 * MIB
        self.write(self.a, APP, 5 * MIB)
        self.write(self.a, OTHER, 1000)
        used, offered = self.used(), self.fake.offered
        sync = self.cycle(self.a)
        self.assertEqual(self.a.appdata.info(APP)["state"], "no_room")
        self.assertEqual(self.a.appdata.info(OTHER)["state"], "synced")
        self.assertLess(self.used() - used, 100_000)
        self.assertEqual(self.fake.offered - offered, 2)        # the other app's: its file and its list
        self.assertEqual(sync.full["reason"], "quota")
        self.assertRegex(sync.full["detail"], r"^org\.example\.Kiln needs \d+ MB and 2 MB is free, so its newest data stays on this device\.$")
        self.assertEqual(self.a.engine.room.note(), {})
        with mock.patch.object(self.a.appdata, "_snapshot", side_effect=AssertionError("read again")):
            self.cycle(self.a)              # the same folder, the same room
        self.fake.quota += 10 * MIB
        self.assertEqual(self.cycle(self.a).full, {})
        self.assertEqual(self.a.appdata.info(APP)["state"], "synced")

    def test_a_full_server_is_asked_once_and_later_again(self) -> None:
        self.fake.server_full = True
        self.write(self.a, APP, 5 * MIB)
        self.write(self.a, OTHER, 3 * MIB)
        offered = self.fake.offered
        for _again in range(4):
            sync = self.cycle(self.a)
        self.assertEqual(self.fake.offered - offered, 1)
        self.assertEqual(sync.full["reason"], "server_full")
        note = self.a.engine.room.note()
        self.assertTrue(12 * 60 < note["next"] - time.time() < 17 * 60)
        self.a.local.put("full", {**note, "next": int(time.time()) - 1})
        self.cycle(self.a)
        self.assertEqual(self.fake.offered - offered, 2)
        self.assertGreater(self.a.engine.room.note()["next"] - time.time(), 25 * 60)
        self.fake.server_full = False
        self.a.local.put("full", {**note, "next": 0})
        self.cycle(self.a)
        self.a.engine.room.settled()
        self.assertEqual({self.a.appdata.info(app)["state"] for app in (APP, OTHER)}, {"synced"})
        self.assertEqual(self.a.engine.room.note(), {})

    def test_one_apps_own_limit_isnt_the_accounts(self) -> None:
        self.a.engine.room.refused(HubError(413, "", "quota", {"allowance": "app_records"}))
        self.assertEqual(self.a.engine.room.note(), {})

    def test_a_full_part_does_not_stop_the_next(self) -> None:
        sync = SimpleNamespace(engine=self.a.engine)
        sync._no_room = lambda error: syncmod.Sync._no_room(sync, error)

        def full():
            raise HubError(507, "", "server_full")
        syncmod.Sync._as_there_is_room(sync, full)
        self.assertTrue(sync._had_no_room)
        self.assertEqual(self.a.engine.room.closed(), "server_full")
        with self.assertRaises(HubError):
            syncmod.Sync._as_there_is_room(sync, lambda: (_ for _ in ()).throw(HubError(500, "")))


# Only this file's tests: those of the class above run in test_appdata_gone.py.
for name in [name for name in dir(test_appdata_gone.GoneTests) if name.startswith("test_") and name not in Rooms.__dict__]:
    setattr(Rooms, name, None)
del name


if __name__ == "__main__":
    unittest.main()
