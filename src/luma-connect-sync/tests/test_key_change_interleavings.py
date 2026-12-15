# SPDX-License-Identifier: Apache-2.0
"""Random interleavings of the service's threads on three devices, switched at every request to the Hub and at every
answer: key changes, writes, reads, listings that arrive late, zones deleted and made again. Afterwards everyone takes
the account key, lists and reads once more, and all must hold the Hub's newest records.

LUMA_SYNC_SEEDS=first-last runs other seeds (12 by default); LUMA_SYNC_REMAKE=none|known|fresh only one kind."""
from __future__ import annotations

import contextlib
import copy
import json
import os
import queue
import random
import sys
import threading
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_hub  # noqa: E402
import test_sync  # noqa: E402

ZONES = ("apps", "settings-look-shared", "records-app")
APP = ZONES[2]
THREADS = ("cycle", "poll", "app")
FIRST, LAST = (int(part) for part in os.environ.get("LUMA_SYNC_SEEDS", "1-12").split("-"))


class Worker(threading.Thread):
    """One service thread: runs its jobs, and stops before each request and after each answer until told to go on."""

    def __init__(self, name: str) -> None:
        super().__init__(daemon=True, name=name)
        self.jobs: queue.Queue = queue.Queue()
        self.go, self.stopped = threading.Semaphore(0), threading.Semaphore(0)
        self.busy, self.weight, self.raised = False, 1.0, Counter()
        self.start()

    def run(self) -> None:
        while True:
            job = self.jobs.get()
            self.go.acquire()
            if job is None:
                return
            try:
                job()
            except Exception as error:  # noqa: BLE001 - a refused write or a vanished zone: the next pass tries again
                self.raised[f"{type(error).__name__}: {error}"[:80]] += 1
            self.busy = False
            self.stopped.release()

    def stop_here(self) -> None:
        self.stopped.release()
        self.go.acquire()

    def step(self) -> None:
        self.go.release()
        if not self.stopped.acquire(timeout=20):
            raise AssertionError(f"{self.name} hangs")


class StrictHub(fake_hub.FakeHub):
    """As the Hub: a refused key change changes nothing, a zone is made only under the current account key, and a key
    change moves the sequence of each zone that got a key."""

    def handle(self, method: str, path: str, query: dict, token: str, body: bytes, *rest, **more):
        change = method == "POST" and path.endswith("/keys/epoch")
        if method == "PUT" and "/zones/" in path and "/blobs/" not in path:
            account = self.accounts[self.tokens[token]["account"]]
            if account["epoch"] != json.loads(body)["epoch"]:
                raise fake_hub.Refused(409, "epoch_conflict")
        before = copy.deepcopy(self.accounts) if change else None
        try:
            answer = super().handle(method, path, query, token, body, *rest, **more)
        except fake_hub.Refused:
            self.accounts = before or self.accounts
            raise
        if change:
            account = self.accounts[self.tokens[token]["account"]]
            for key in json.loads(body).get("zone_keys", []):
                account["zones"][key["zone"]]["seq"] = account["seq"]
        return answer


class InterleavingTests(test_sync.Base):
    def setUp(self) -> None:
        """Each seed has its own Hub (run_seed)."""

    def tearDown(self) -> None:
        pass

    def world(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.devices = [self.device(f"D{i}-{seed}") for i in range(3)]
        self.devices[0].account.setup(self.devices[0].account.begin_setup().entropy)
        for device in self.devices[1:]:
            self.joined(self.devices[0], device)
        self.written: dict[tuple, set] = {}
        self.app_view = [{} for _ in self.devices]
        self.app_token = [0 for _ in self.devices]
        self.count = 0
        self.unread, self.used, self.bundles = [], [], {}
        self.settings = [None] * 3               # the thread in the settings pass (Sync._settings_lock)
        for zone in ZONES:
            self.save(0, zone)
        for index in range(3):
            self.read_all(index)
            self.watch(index)

    def watch(self, index: int) -> None:
        """Stops its threads at the Hub, and notes each key it writes with and each record it passes over."""
        device = self.devices[index]
        send, opened, current, keep = device.hub._send, device.engine._open, device.engine.current, device.account._keep
        self.bundles[device.account.bundle().epoch] = device.account.bundle()

        def slow(*args, **kwargs):
            worker = threading.current_thread()
            if not isinstance(worker, Worker):
                return send(*args, **kwargs)
            worker.stop_here()
            try:
                return send(*args, **kwargs)
            finally:
                worker.stop_here()

        def noted(zone, row):
            try:
                return opened(zone, row)
            except Exception as error:
                there = self.fake.accounts[self.account]["zones"].get(zone, {"records": {}})["records"].get(row["name"], {})
                if type(error).__name__ != "KeyComes" and there.get("ciphertext") == row["ciphertext"]:
                    self.unread.append((index, zone, row, self.listed(device, zone, row["generation"]), device.account.bundle().epoch))
                raise

        def used(zone):
            generation, key = current(zone)
            self.used.append((index, zone, generation, key, self.listed(device, zone, generation), device.account.bundle().epoch))
            return generation, key

        def kept(bundle):
            self.bundles[bundle.epoch] = bundle
            return keep(bundle)
        device.hub._send, device.engine._open, device.engine.current, device.account._keep = slow, noted, used, kept

    @staticmethod
    def listed(device, zone: str, generation: int) -> dict:
        """The key's entry in the listing the device has now."""
        return next((k for k in device.engine._zones.get(zone, {}).get("keys", []) if k["generation"] == generation), {})

    def broken(self) -> list[str]:
        """Keys used, and records passed over, though the device's own listing said otherwise. A zone deleted and made
        again since that listing doesn't count: nobody told the device."""
        wrong = []
        for index, zone, generation, key, entry, epoch in self.used:
            if entry and entry["epoch"] < epoch:
                continue        # a late listing from before the key change, which replaced every envelope at once: the key used is the newer one
            if entry and self.bundles[entry["epoch"]].unwrap_zone_key(zone, generation, test_sync.crypto.unb64(entry["envelope"])) != key:
                wrong.append(f"D{index} at epoch {epoch} writes with another key than the one listed for epoch {entry['epoch']}")
        for index, zone, row, entry, epoch in self.unread:
            if not entry:
                continue        # another thread's listing from before the zone was made again took the place of this one's
            key = self.bundles[entry["epoch"]].unwrap_zone_key(zone, row["generation"], test_sync.crypto.unb64(entry["envelope"]))
            try:
                test_sync.crypto.open_sealed(key, test_sync.crypto.unb64(row["ciphertext"]), test_sync.crypto.record_ad(
                    self.account, zone, row["name"], row["generation"], row["version"]))
            except test_sync.crypto.CryptoError:
                continue
            wrong.append(f"D{index} at epoch {epoch} passes seq {row['seq']} over: its key is listed for epoch {entry['epoch']}")
        return wrong

    # ---- what the threads do
    def value(self) -> dict:
        self.count += 1
        return {"n": self.count}

    def save(self, index: int, zone: str, many: bool = False) -> None:
        engine = self.devices[index].engine
        names = [f"r{self.random.randrange(4)}" for _ in range(2 if many else 1)]
        values = {name: self.value() for name in names}
        for name, value in values.items():      # noted before: an answer may come after others read it
            self.written.setdefault((zone, name), set()).add(value["n"])
        if many:
            engine.save_many(zone, values)
        else:
            engine.save(zone, names[0], values[names[0]])

    def app_write(self, index: int) -> None:
        engine, view = self.devices[index].engine, self.app_view[index]
        name, value = f"r{self.random.randrange(4)}", self.value()
        self.written.setdefault((APP, name), set()).add(value["n"])
        saved, version, now, _writer, _at = engine.write(engine.zone(APP)["zone"], name, value, view.get(name, (0, None))[0], pad=True)
        if saved:
            view[name] = (version, value)

    def app_read(self, index: int) -> None:
        engine = self.devices[index].engine
        info = engine.zone(APP, create=False)
        more = info is not None
        while more:
            rows, after, more = engine.changes_page(info["zone"], self.app_token[index], limit=2)
            for name, value, version, _writer, _at in rows:
                if version >= self.app_view[index].get(name, (0, None))[0]:
                    self.app_view[index][name] = (version, value)
            self.app_token[index] = after

    @contextlib.contextmanager
    def settings_pass(self, index: int):
        while self.settings[index]:
            threading.current_thread().stop_here()
        self.settings[index] = threading.current_thread()
        try:
            yield
        finally:
            self.settings[index] = None

    def cycle(self, index: int) -> None:
        device = self.devices[index]
        device.account.refresh()
        seq = device.account.state(fresh=False)["seq"]
        device.engine.refresh_zones()
        device.engine.listed_for = seq
        device.engine.listing_fresh = True
        try:
            device.engine.fetch(ZONES[0])
            if self.random.random() < .4:
                self.save(index, ZONES[0])
            with self.settings_pass(index):
                device.engine.fetch(ZONES[1])
                if self.random.random() < .4:
                    self.save(index, ZONES[1])
        finally:
            device.engine.listing_fresh = False

    def poll(self, index: int) -> None:
        device, zone = self.devices[index], ZONES[1]
        seq = device.hub.get("account")["seq"]
        if not device.engine.heard(seq):
            device.engine.refresh_zones()
            device.engine.listed_for = seq
        with self.settings_pass(index):
            info = device.engine.known(zone)
            if info and device.local.token(info["zone"]) < info["seq"]:
                device.engine.fetch(zone)
            if self.random.random() < .5:
                self.save(index, zone, many=True)

    def remake(self, index: int, fresh: bool) -> None:
        device, zone = self.devices[index], self.random.choice(ZONES[:2])
        device.engine.delete_zone(zone)
        if fresh:                               # as a device that joined since and never saw the zone
            for name in ("zone_generations", "zone_floor"):
                device.local.put(name, {})
        self.save(index, zone)

    def job(self, index: int, thread: str, remake: str):
        if thread == "app":
            return (lambda: self.app_write(index)) if self.random.random() < .4 else (lambda: self.app_read(index))
        if thread == "poll":
            return lambda: self.poll(index)
        chance = self.random.random()
        if chance < .25:
            return lambda: self.devices[index].account.replace_recovery()
        if chance < .4 and remake != "none":
            return lambda: self.remake(index, remake == "fresh")
        return lambda: self.cycle(index)

    # ---- the end
    def read_all(self, index: int) -> None:
        device = self.devices[index]
        device.account.refresh()
        device.engine.refresh_zones()
        for zone in ZONES[:2]:
            device.engine.fetch(zone)
        self.app_read(index)

    def run_seed(self, seed: int, remake: str) -> list[str]:
        with mock.patch.object(test_sync, "FakeHub", StrictHub):
            super().setUp()
        workers: list = []
        try:
            self.world(seed)
            workers = [(index, thread, Worker(f"D{index} {thread}")) for index in range(3) for thread in THREADS]
            for _step in range(260):
                index, thread, worker = self.random.choices(workers, [w.weight for _i, _t, w in workers])[0]
                if not worker.busy:
                    worker.weight = self.random.choice((.1, 1, 1, 3))       # some passes' answers arrive late
                    worker.busy = True
                    worker.jobs.put(self.job(index, thread, remake))
                worker.step()
            while any(worker.busy for _i, _t, worker in workers):
                self.random.choice([w for _i, _t, w in workers if w.busy]).step()
            for _i, _t, worker in workers:
                self.raised.update(worker.raised)
            for index in (0, 1, 2, 0, 1, 2):
                self.read_all(index)
            return self.broken() + (self.differences() if remake == "none" else [])
        finally:
            for _i, _t, worker in workers:
                if not worker.busy:
                    worker.jobs.put(None)
                    worker.go.release()
            super().tearDown()

    def differences(self) -> list[str]:
        wrong = []
        engine = self.devices[0].engine
        hashed = {(zone, test_sync.crypto.record_name(engine.bundle().names, engine.zone_id(zone), f"r{i}")): f"r{i}"
                  for zone in ZONES for i in range(4)}
        for zone in ZONES:
            for row in self.fake.accounts[self.account]["zones"][engine.zone_id(zone)]["records"].values():
                name = hashed[zone, row["name"]]
                held = [self.app_view[i].get(name, (0, None)) if zone == APP else device.engine.get(zone, name)
                        for i, device in enumerate(self.devices)]
                if any(version != row["version"] or value is None or value != held[0][1] or value["n"] not in self.written[zone, name]
                       for version, value in held):
                    wrong.append(f"{zone} {name} version {row['version']} generation {row['generation']} seq {row['seq']}: {held}")
        return wrong

    def many(self, remake: str) -> None:
        if os.environ.get("LUMA_SYNC_REMAKE", remake) != remake:
            self.skipTest("another kind asked for")
        if os.environ.get("LUMA_SYNC_TEST_HUB"):
            self.skipTest("reads the fake Hub's storage")
        self.raised, failed = Counter(), {}
        for seed in range(FIRST, LAST + 1):
            wrong = self.run_seed(seed, remake)
            if wrong:
                failed[seed] = wrong
        if os.environ.get("LUMA_SYNC_SEEDS"):
            print(remake, f"{len(failed)} of {LAST - FIRST + 1} seeds failed;", "raised on the way:", dict(self.raised.most_common(12)))
        self.assertFalse(failed, "\n".join(f"seed {seed}: {'; '.join(wrong)}" for seed, wrong in failed.items()))

    def test_key_changes(self) -> None:
        self.many("none")

    def test_key_changes_and_zones_made_again(self) -> None:
        self.many("known")

    def test_key_changes_and_zones_made_again_by_a_newer_device(self) -> None:
        self.many("fresh")


if __name__ == "__main__":
    unittest.main()
