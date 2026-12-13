# SPDX-License-Identifier: Apache-2.0
"""The app writes a record while the service is sending that record (ADR-057 §3.5, §3.6): what was answered stays,
what was deleted stays deleted."""
from __future__ import annotations

import dataclasses
import itertools
import os
import random
import threading
import time
import unittest

from apps_accounts import AccountsBase
from apps_harness import APP, Device, value_of
from test_apps_unseen import Unseen
from luma_connect_sync.apps_api import model
from luma_connect_sync.apps_api.limits import ApiError
from luma_connect_sync.apps_api.store import HELD, QUEUED, AppStore
from luma_connect_sync.hub import Offline

APART = "0" * 32                    # a base nothing has: the write is kept beside what is there


class Races(Unseen):
    def during(self, device, call, *, name: str = "slot", lost: bool = False) -> list:
        """Once, inside the Hub's answer to ``device``'s next write of ``name``: the Hub has it, the service doesn't know
        yet, and the app calls. ``lost``: the answer then never arrives."""
        engine, write, ran = device.cycle.engine, device.cycle.engine.write, []

        def racing(zone, record, *args, **options):
            answer = write(zone, record, *args, **options)
            if record == name and not ran:
                ran.append(True)
                ran.append(call())
                if lost:
                    raise Offline("the connection was lost")
            return answer

        engine.write = racing
        self.addCleanup(setattr, engine, "write", write)
        return ran

    def beside(self, call) -> None:
        """Another thread's call, given the time to finish unless the store is locked."""
        thread = threading.Thread(target=call)
        thread.start()
        thread.join(0.3)
        self.addCleanup(thread.join)

    def store(self, device):
        return device.ctx().store

    def row(self, device, name: str = "slot") -> dict:
        return self.store(device).row("saves", name)

    def delete(self, device, name: str = "slot", base: str | None = None) -> dict:
        base = self.get(device, name)["version"] if base is None else base
        answer = device.api.delete(device.ctx(), "saves", [[name, base]])[0]
        self.assertEqual(answer["outcome"], "saved")
        return answer

    def put_asset(self, device, data: bytes, base: str, name: str = "state", record: str = "slot") -> dict:
        answer = device.api.put_asset(device.ctx(), "saves", record, name, self.memfd(data), base, {})
        self.assertEqual(answer["outcome"], "saved")
        return answer["record"]

    def files(self, device) -> dict[str, str]:
        """The app's asset files on the device and their kinds; every one is on disk, and every one on disk is listed."""
        store = self.store(device)
        kinds = dict(store.db.execute("SELECT asset, kind FROM files").fetchall())
        self.assertEqual(sorted(os.listdir(store.folder / "files")), sorted(kinds))
        return kinds

    def asset(self, device, name: str = "state", record: str = "slot", version: str = "") -> bytes | None:
        state, _info, fd = device.api.open_asset(device.ctx(), "saves", record, name, version)
        if state != "here":
            return None
        try:
            return os.pread(fd, 1 << 20, 0)
        finally:
            os.close(fd)

    def blobs(self) -> int:
        return sum(len(z["blobs"]) for a in self.fake.accounts.values() for z in a["zones"].values())

    def synced(self, value: bytes = b"base") -> str:
        version = self.save(self.a, "slot", value)["record"]["version"]
        self.a.sync(), self.b.sync()
        return version

    def ends(self, live: list[bytes], name: str = "slot") -> None:
        for _ in range(2):
            self.a.sync(), self.b.sync()
        self.assertEqual((self.live(self.a, name), self.live(self.b, name)), (live, live))
        for device in (self.a, self.b):
            row = self.row(device, name) or {"pending": None, "flags": 0}
            self.assertEqual((row["pending"], row["flags"] & (QUEUED | HELD)), (None, 0))
            named = self.store(device).all_asset_ids()
            self.assertEqual(self.files(device), dict.fromkeys(named, "cache"))


class WhileDeleting(Races):
    def test_a_save_stays(self):
        self.synced()

        def call():
            version = self.save(self.a, "slot", b"new")["record"]["version"]
            return self.put_asset(self.a, b"picture", version)["version"]

        self.delete(self.a)
        ran = self.during(self.a, call)
        self.a.sync()
        row = self.row(self.a)
        self.assertEqual([v["i"] for v in (row["pending"] or {"vs": []})["vs"]], [ran[1]])
        self.assertEqual((row["hub"], row["flags"] & QUEUED), ([], QUEUED))
        self.assertGreater(row["size"], 0)
        self.assertEqual(list(self.files(self.a).values()), ["spool"])
        self.ends([b"new"])
        self.assertEqual(self.asset(self.b), b"picture")

    def test_a_save_while_the_delete_gives_way_stays(self):
        base = self.synced()
        self.delete(self.a)
        self.save(self.b, "slot", b"tv", base)
        self.b.sync()
        decide = model.drain_delete

        def slow(*args):
            decision = decide(*args)
            if decision.outcome == "conflict":
                self.beside(lambda: self.save(self.a, "slot", b"new"))
            return decision

        model.drain_delete = slow
        self.addCleanup(setattr, model, "drain_delete", decide)
        self.a.sync()
        self.ends([b"new", b"tv"])

    def test_a_lost_answer_then_a_save(self):
        self.synced()
        self.delete(self.a)
        self.during(self.a, lambda: None, lost=True)
        self.assertRaises(Offline, self.a.sync)
        self.save(self.a, "slot", b"new")
        self.ends([b"new"])

    def test_a_lost_answer_is_not_sent_twice(self):
        self.synced()
        self.delete(self.a)
        self.during(self.a, lambda: None, lost=True)
        self.assertRaises(Offline, self.a.sync)
        self.a.sync()
        self.assertIsNone(self.row(self.a)["pending"])
        self.assertEqual(self.row(self.a)["hub_version"], 2)


class WhileSaving(Races):
    def test_a_delete_of_a_record_the_hub_is_getting_goes_out(self):
        self.save(self.a, "slot", b"first")
        self.during(self.a, lambda: self.delete(self.a))
        self.a.sync()
        self.assertEqual(self.live(self.a, "slot"), [])
        self.ends([])

    def test_a_delete_over_a_newer_save_goes_out(self):
        version = self.save(self.a, "slot", b"first")["record"]["version"]

        def call():
            newer = self.save(self.a, "slot", b"second", version)["record"]["version"]
            self.delete(self.a, base=self.put_asset(self.a, b"picture", newer)["version"])

        self.during(self.a, call)
        self.a.sync()
        self.ends([])
        self.assertEqual(self.blobs(), 0)

    def test_a_save_after_that_delete_is_alone(self):
        self.save(self.a, "slot", b"first")
        self.during(self.a, lambda: (self.delete(self.a), self.save(self.a, "slot", b"again")))
        self.a.sync()
        self.ends([b"again"])

    def test_a_record_that_never_left_just_goes(self):
        self.put_asset(self.a, b"picture", self.save(self.a, "slot", b"first")["record"]["version"])
        self.delete(self.a)
        self.assertIsNone(self.row(self.a)["pending"])
        self.assertEqual(self.files(self.a), {})

    def test_a_save_and_a_resolve(self):
        for call, live in ((lambda mine: self.save(self.a, "slot", b"newer", mine), [b"newer", b"tv"]),
                           (lambda mine: self.resolve(self.a, "slot", mine), [b"desk"])):
            with self.subTest(live=live):
                mine = self.two_versions()["version"]
                mine = self.save(self.a, "slot", b"desk", mine)["record"]["version"]
                self.get(self.a, "slot")
                self.during(self.a, lambda: call(mine))
                self.a.sync()
                self.ends(live)
                self.get(self.a, "slot")
                self.resolve(self.a, "slot", self.get(self.a, "slot")["version"])
                self.delete(self.a)
                self.ends([])

    def test_a_resolve_over_an_unsent_sibling_takes_what_that_replaced(self):
        mine = self.two_versions()["version"]
        tv = next(v["version"] for v in self.get(self.a, "slot")["siblings"] + [self.get(self.a, "slot")] if v["version"] != mine)
        top = self.get(self.a, "slot")["version"]
        self.save(self.a, "slot", b"newer", top)
        self.get(self.a, "slot")
        answer = self.resolve(self.a, "slot", mine if top == tv else tv)
        self.assertEqual((answer["outcome"], len(self.values(answer["record"]))), ("saved", 1))
        self.ends(self.values(answer["record"]))

    def test_a_refused_send_keeps_the_newer_save(self):
        base = self.synced()
        mine = self.save(self.a, "slot", b"desk", base)["record"]["version"]
        write, ran = self.a.cycle.engine.write, []

        def late(zone, record, *args, **options):
            if record == "slot" and not ran:
                ran.append(True)
                self.save(self.b, "slot", b"tv", base)
                self.b.sync()
                self.save(self.a, "slot", b"desk 2", mine)
            return write(zone, record, *args, **options)

        self.a.cycle.engine.write = late
        self.addCleanup(setattr, self.a.cycle.engine, "write", write)
        self.a.sync()
        self.assertTrue(ran)
        self.ends([b"desk 2", b"tv"])

    def test_a_held_write_resolved_while_it_is_judged(self):
        """The fifth version's asset goes up before the service finds no room for it; the person resolves meanwhile."""
        for i in range(4):
            self.save(self.a, "slot", b"%d" % i, APART)
        self.put_asset(self.b, b"picture", "")
        self.a.sync()
        upload, ran = self.b.cycle.engine.upload, []

        def racing(*args):
            upload(*args)
            if not ran:
                ran.append(True)
                top = self.get(self.b, "slot")["version"]
                self.assertEqual(self.resolve(self.b, "slot", top)["outcome"], "saved")

        self.b.cycle.engine.upload = racing
        self.b.sync()
        self.assertTrue(ran)
        self.assertEqual(self.row(self.b)["flags"] & HELD, 0)
        self.a.sync(), self.b.sync()
        self.assertEqual(len(self.live(self.b, "slot")), 1)
        self.ends(self.live(self.b, "slot"))


class LostAnswers(Races):
    def lose(self, call=lambda: None) -> None:
        self.during(self.a, call, lost=True)
        self.assertRaises(Offline, self.a.sync)

    def test_the_write_is_there_once(self):
        base = self.synced()
        version = self.save(self.a, "slot", b"new", base)["record"]["version"]
        self.put_asset(self.a, b"picture", version)
        self.lose()
        blobs = self.blobs()
        self.ends([b"new"])
        self.assertEqual((self.blobs(), self.asset(self.b)), (blobs, b"picture"))

    def test_a_first_write_deleted_after_it(self):
        self.save(self.a, "slot", b"first")
        self.lose()
        self.delete(self.a)
        self.ends([])

    def test_a_first_write_deleted_during_it(self):
        self.save(self.a, "slot", b"first")
        self.lose(lambda: self.delete(self.a))
        self.ends([])

    def test_a_delete_of_a_write_that_didnt_arrive(self):
        self.save(self.a, "slot", b"first")
        write = self.a.cycle.engine.write

        def refused(zone, record, *args, **options):
            if record == "slot":
                raise Offline("no connection")
            return write(zone, record, *args, **options)

        self.a.cycle.engine.write = refused
        self.assertRaises(Offline, self.a.sync)
        self.delete(self.a)
        self.a.cycle.engine.write = write
        self.ends([])

    def test_a_newer_write_replaces_it(self):
        version = self.save(self.a, "slot", b"first")["record"]["version"]
        self.lose(lambda: self.save(self.a, "slot", b"second", version))
        self.ends([b"second"])

    def test_the_tv_replaced_it_meanwhile(self):
        self.save(self.a, "slot", b"first")
        self.lose()
        self.b.sync()
        self.save(self.b, "slot", b"tv", self.get(self.b, "slot")["version"])
        self.b.sync()
        self.ends([b"tv"])


class AssetsWhileSending(Races):
    def test_a_version_that_carries_the_asset_keeps_its_file(self):
        version = self.put_asset(self.a, b"picture", self.save(self.a, "slot", b"1")["record"]["version"])["version"]
        ran = self.during(self.a, lambda: self.save(self.a, "slot", b"2", version)["record"]["version"])
        self.a.sync()
        self.assertEqual(list(self.files(self.a).values()), ["spool"], "version 2 isn't on the Hub yet")
        self.a.api.evict_asset(self.a.ctx(), "saves", "slot", "state")
        blobs = self.blobs()
        # The TV takes the asset off the version it knows: its pieces go, and version 2 still has it.
        self.b.sync()
        self.b.api.remove_asset(self.b.ctx(), "saves", "slot", "state", version)
        self.b.sync()
        self.assertEqual(self.blobs(), 0)
        self.a.sync(), self.b.sync()
        self.assertEqual(self.asset(self.b, version=ran[1]), b"picture")
        self.assertEqual(self.blobs(), blobs)

    def test_an_asset_replaced_meanwhile(self):
        version = self.put_asset(self.a, b"old", self.save(self.a, "slot", b"1")["record"]["version"])["version"]
        self.during(self.a, lambda: self.put_asset(self.a, b"new", version))
        self.a.sync()
        self.assertEqual(sorted(self.files(self.a).values()), ["cache", "spool"])
        self.ends([b"1"])
        self.assertEqual((self.asset(self.a), self.asset(self.b)), (b"new", b"new"))

    def test_an_asset_removed_meanwhile(self):
        version = self.put_asset(self.a, b"old", self.save(self.a, "slot", b"1")["record"]["version"])["version"]
        self.during(self.a, lambda: self.a.api.remove_asset(self.a.ctx(), "saves", "slot", "state", version))
        self.a.sync()
        self.ends([b"1"])
        self.assertEqual((self.files(self.a), self.blobs()), ({}, 0))

    def test_an_asset_replaced_before_it_left(self):
        """Only the one that is still named has a file, also when the record is deleted."""
        version = self.synced()
        version = self.put_asset(self.a, b"old", version)["version"]
        version = self.put_asset(self.a, b"new", version)["version"]
        self.a.sync()
        self.assertEqual(len(self.files(self.a)), 1)
        self.put_asset(self.a, b"newest", version)
        self.delete(self.a)
        self.ends([])
        self.assertEqual((self.files(self.a), self.blobs()), ({}, 0))


class ZoneGone(Races):
    def test_a_zone_deleted_during_a_send(self):
        for first in (True, False):
            for op in ("save", "delete"):
                with self.subTest(op=op, first=first):
                    name = f"{op}-{first}"
                    if not first or op == "delete":
                        self.save(self.a, name, b"base")
                        self.a.sync(), self.b.sync()
                        base = self.get(self.a, name)["version"]
                    self.save(self.a, name, b"gone", "" if first and op == "save" else base)
                    if op == "delete":
                        self.delete(self.a, name)
                    epoch = self.store(self.a).zone("saves")["epoch"]

                    def call():
                        self.a.api.delete_zone(self.a.ctx(), "saves")
                        self.save(self.a, "kept", b"kept")

                    self.during(self.a, call, name=name)
                    self.a.sync()
                    self.assertEqual(self.store(self.a).zone("saves")["epoch"], epoch + 1)
                    self.assertIsNone(self.row(self.a, name))
                    self.ends([], name)
                    self.ends([b"kept"], "kept")

    def test_a_zone_deleted_during_a_fetch(self):
        self.synced()
        self.save(self.b, "slot", b"tv", self.get(self.b, "slot")["version"])
        self.b.sync()
        changes, ran = self.a.cycle.engine.changes, []

        def racing(zone, after):
            for row in changes(zone, after):
                if row[0] == "slot" and not ran:
                    ran.append(True)
                    self.a.api.delete_zone(self.a.ctx(), "saves")
                    self.save(self.a, "kept", b"kept")
                yield row

        self.a.cycle.engine.changes = racing
        self.addCleanup(setattr, self.a.cycle.engine, "changes", changes)
        self.a.sync()
        self.assertTrue(ran)
        self.assertIsNone(self.row(self.a))
        self.ends([])
        self.ends([b"kept"], "kept")

    def test_a_zone_deleted_while_the_directory_is_written(self):
        """The deletion the service is publishing is of another zone; this one is published next."""
        self.synced()
        self.save(self.a, "book", b"1"), self.a.api.save(self.a.ctx(), "library", [["book", b"1", ""]], {})
        self.a.sync(), self.b.sync()
        self.a.api.delete_zone(self.a.ctx(), "library")
        update, ran = self.a.api.directory.update, []

        def racing(owner, app, change):
            out = update(owner, app, change)
            if app == APP and not ran:
                ran.append(True)
                self.a.api.delete_zone(self.a.ctx(), "saves")
                self.save(self.a, "kept", b"kept")
            return out

        self.a.api.directory.update = racing
        self.a.sync()
        self.assertTrue(ran)
        self.ends([])
        self.ends([b"kept"], "kept")
        self.assertIsNone(self.store(self.b).row("library", "book"))

    def test_the_app_is_stopped_during_a_send(self):
        version = self.save(self.a, "slot", b"1")["record"]["version"]

        def call():
            self.save(self.a, "slot", b"2", version)
            self.store(self.a).keep_pending_local()

        self.during(self.a, call)
        self.a.sync()
        row = self.row(self.a)
        self.assertEqual([model.unb64(v["v"]) for v in row["pending"]["vs"]], [b"2"])
        self.assertEqual((row["pending"]["local"], row["flags"] & QUEUED), (True, 0))
        self.assertEqual(self.live(self.a, "slot"), [b"2"])

    def test_the_app_is_stopped_during_its_own_write(self):
        store, waits = self.store(self.a), self.store(self.a).pending
        version = self.save(self.a, "slot", b"1")["record"]["version"]

        def slow(*args):
            rows = waits(*args)
            self.beside(lambda: self.save(self.a, "slot", b"2", version))
            return rows

        store.pending = slow
        store.keep_pending_local()
        store.pending = waits
        self.ends([b"2"])

    def test_turned_off_during_a_send(self):
        version = self.save(self.a, "slot", b"1")["record"]["version"]

        def call():
            self.a.settings["enabled"] = False
            self.save(self.a, "slot", b"2", version)

        self.during(self.a, call)
        self.a.sync()
        self.assertEqual(self.live(self.a, "slot"), [b"2"])
        self.a.settings["enabled"] = True
        self.ends([b"2"])


class Stress(Races):
    """Two windows of the app on each of two devices write three records at random, also from inside the Hub's answers,
    some of which get lost. Every version an app was told it has is there at the end, or a connection that had it
    replaced it; what left the Hub never comes back; both devices end equal, with every asset and no file too many."""

    SEED = 57
    CALLS = 500
    NAMES = ("one", "two", "three")

    def setUp(self) -> None:
        super().setUp()
        self.rng = random.Random(self.SEED)
        ticks = itertools.count(int(time.time() * 1000))     # one clock, so a seed is one run
        self.windows = [(device, number) for device in (self.a, self.b) for number in (1, 2)]
        for device in (self.a, self.b):
            device.api.hlc.wall = lambda: next(ticks)
            self.watch(device)
        self.numbers = itertools.count()
        self.answered: dict[str, tuple] = {}        # version -> what the app was told: (record, value, {asset: bytes})
        self.replaced: set[str] = set()             # versions a connection that had them wrote over, resolved or deleted
        self.given = {w: {n: {} for n in self.NAMES} for w in range(4)}      # window -> record -> its versions, ever
        self.last = {w: dict.fromkeys(self.NAMES) for w in range(4)}         # window -> record -> its last answer
        self.on_hub = {n: set() for n in self.NAMES}
        self.left_hub = {n: set() for n in self.NAMES}
        self.unheard: set[str] = set()              # sent, and the answer was lost
        self.back: list[str] = []
        self.assets: dict[str, dict[str, str]] = {}                          # version -> asset name -> asset
        self.pieces: dict[str, set[str]] = {}                                # asset -> its pieces, once on the Hub
        self.collected = {self.a.api.device: set(), self.b.api.device: set()}      # device -> pieces it deleted there
        self.calm = False
        self.syncing: list = []

    def watch(self, device) -> None:
        engine = device.cycle.engine
        write, upload, delete_blobs = engine.write, engine.upload, engine.delete_blobs

        def racing(zone, name, value, *args, **options):
            if name not in self.NAMES:
                return write(zone, name, value, *args, **options)
            self.meanwhile(device, 0.3)
            answer = write(zone, name, value, *args, **options)
            for asset in [a for v in value["vs"] for a in v["a"].values()] if value else []:
                self.pieces[asset["id"]] = set(asset["p"])
            if answer[0]:
                ids = {v["i"] for v in value["vs"]} if value else set()
                self.back += sorted((ids & self.left_hub[name]) - self.unheard)
                self.left_hub[name] |= self.on_hub[name] - ids
                self.on_hub[name] = ids
            self.meanwhile(device, 0.5)
            if not self.calm and self.rng.random() < 0.05:
                self.unheard |= {v["i"] for v in value["vs"]} if value else set()
                raise Offline("the connection was lost")
            return answer

        def uploading(*args):
            self.meanwhile(device, 0.3)
            return upload(*args)

        def deleting(zone, ids):
            self.collected[device.api.device].update(ids)
            return delete_blobs(zone, ids)

        engine.write, engine.upload, engine.delete_blobs = racing, uploading, deleting

    def meanwhile(self, device, chance: float) -> None:
        while not self.calm and self.rng.random() < chance:
            if self.rng.random() < 0.1:
                self.sync(self.b if device is self.a else self.a)
            else:
                self.call()

    def sync(self, device) -> None:
        if device in self.syncing:
            return
        self.syncing.append(device)
        try:
            device.sync()
        except Offline:
            pass
        finally:
            self.syncing.remove(device)

    def show(self, window: int, name: str, record: dict | None) -> None:
        """The window has this answer now."""
        self.last[window][name] = record
        for item in [record, *record["siblings"]] if record and record["version"] else []:
            self.given[window][name][item["version"]] = item

    def call(self) -> None:
        rng, window, name = self.rng, self.rng.randrange(4), self.rng.choice(self.NAMES)
        device, number = self.windows[window]
        ctx, api, last = self.window(device, number), device.api, self.last[window][name]
        base = last["version"] if last else ""
        kind = rng.choices(("save", "apart", "put", "remove", "resolve", "delete", "get", "evict", "switch"),
                           (8, 2, 5, 2, 4, 4, 6, 2, 1))[0]
        if kind == "switch":
            device.settings["enabled"] = not device.settings["enabled"]
        elif kind == "get":
            self.show(window, name, api.get(ctx, "saves", name))
        elif kind == "evict":
            api.evict_asset(ctx, "saves", name, rng.choice("xy"))
        elif kind in ("save", "apart"):
            value = b"%d" % next(self.numbers)
            base = APART if kind == "apart" else base
            self.took(window, name, api.save(ctx, "saves", [[name, value, base]], {})[0], value, {base})
        elif kind == "put":
            asset, data = rng.choice("xy"), b"asset %d" % next(self.numbers)
            answer = api.put_asset(ctx, "saves", name, asset, self.memfd(data), base, {})
            self.took(window, name, answer, None, {base}, {asset: data})
        elif kind == "remove" and last and last["assets"]:
            answer = api.remove_asset(ctx, "saves", name, rng.choice(last["assets"])["name"], base)
            self.took(window, name, answer, None, {base})
        elif kind == "resolve" and base:
            keep = rng.choice([last, *last["siblings"]])["version"]
            self.took(window, name, api.resolve_siblings(ctx, "saves", name, keep), None, set(self.given[window][name]))
        elif kind == "delete" and base:
            had = set(self.given[window][name])
            answer = api.delete(ctx, "saves", [[name, base]])[0]
            self.show(window, name, answer["record"])
            if answer["outcome"] in ("saved", "queued"):
                self.replaced |= had

    def took(self, window: int, name: str, answer: dict, value: bytes | None, over: set[str], assets: dict = {}) -> None:  # noqa: B006
        record = answer["record"]
        self.show(window, name, record)
        if answer["outcome"] not in ("saved", "queued", "kept_both"):
            return
        new = record if value is None else next(v for v in [record, *record["siblings"]] if v["value"] == value)
        self.assertNotIn(new["version"], self.answered)
        self.replaced |= over
        row = self.row(self.windows[window][0], name)
        self.assets[new["version"]] = {n: a["id"] for v in AppStore.view(row) if v["i"] == new["version"] for n, a in v["a"].items()}
        self.answered[new["version"]] = (name, new["value"], {**{a["name"]: None for a in new["assets"]}, **assets})

    def lost(self, asset: str, writer: str) -> bool:
        """The other device took the asset off the record and its pieces off the Hub while ``writer`` sent a version with
        it. The Hub can't refuse that yet, so the asset may be missing where there is no copy of it; never the version."""
        return any(self.pieces.get(asset, set()) & ids for other, ids in self.collected.items() if other != writer)

    def test_random_calls_during_random_sends(self):
        for _ in range(self.CALLS):
            if self.rng.random() < 0.25:
                self.sync(self.rng.choice((self.a, self.b)))
            else:
                self.call()
        self.calm = True
        for device in (self.a, self.b):
            device.settings["enabled"] = True
        for _ in range(8):
            self.a.sync(), self.b.sync()
            for window, (device, number) in enumerate(self.windows):
                for name in self.NAMES:
                    if (self.row(device, name) or {"flags": 0})["flags"] & HELD:     # full: the person has to choose
                        ctx = self.window(device, number)
                        self.show(window, name, device.api.get(ctx, "saves", name))
                        self.took(window, name, device.api.resolve_siblings(ctx, "saves", name, self.last[window][name]["version"]),
                                  None, set(self.given[window][name]))
        self.assertEqual(self.back, [], "left the Hub and came back")
        there = {}
        for device in (self.a, self.b):
            rows = {name: self.row(device, name) for name in self.NAMES}
            self.assertEqual({name: row["pending"] for name, row in rows.items()}, dict.fromkeys(self.NAMES))
            there[device.name] = {name: sorted(v["i"] for v in row["hub"]) for name, row in rows.items()}
            files, named = self.files(device), {a["id"]: v["w"] for row in rows.values() for v in row["hub"] for a in v["a"].values()}
            self.assertEqual(files, {asset: "cache" for asset in named if asset in files or not self.lost(asset, named[asset])})
        first, second = there.values()
        self.assertEqual(first, second)
        live = {version: name for name, versions in first.items() for version in versions}
        self.assertEqual(sorted(set(self.answered) - set(live) - self.replaced), [], "answered, and gone")
        for version, name in live.items():
            _name, value, assets = self.answered[version]
            for device in (self.a, self.b):
                item = next(v for v in self.row(device, name)["hub"] if v["i"] == version)
                self.assertEqual(model.unb64(item["v"]), value)
                gone = {n for n in assets if self.lost(self.assets[version][n], item["w"])}
                self.assertEqual(set(item["a"]) - gone, set(assets) - gone)
                for asset, data in [(n, d) for n, d in assets.items() if n not in gone]:
                    got = self.asset(device, asset, name, version)
                    self.assertTrue(got is not None and data in (None, got), (device.name, asset, got, data))


class AccountSwitches(AccountsBase):
    """Two accounts on the same two devices, switched at random, also from inside the Hub's answers. Each window of the
    app writes values that carry whose they are. Other people sign in too and never join Sync, or join late; for some
    sign-ins Sync can't start; and a switch or a join comes in between a call's look at the sign-in and its store.
    Nothing written under one is ever read under another, here or on a third device of each account, ``account`` never
    names two of them, and every write that was answered is there at the end."""

    SEED = 58
    CALLS = 500
    LIVELY = True                       # this seed does all of it; another one may not

    def test_random_switches_during_random_calls_and_sends(self):
        rng = random.Random(self.SEED)
        self.ready()
        first = {d: d.dev for d in (self.a, self.b)}
        other, one = self.new_account(), self.enrol
        second = {self.a: one(self.a, other)}
        second[self.b] = one(self.b, other, second[self.a])
        signs = [first, second]
        windows = [(d, dataclasses.replace(d.callers[APP], sender=f":8.{n}")) for d in (self.a, self.b) for n in (1, 2)]
        handle: dict[int, str] = {}                 # window -> the account it was last told about
        people = {sign[d].hub.device: f"p{n}" for n, sign in enumerate(signs) for d in sign}    # device id -> whose sign-in
        joined_as: dict[str, str] = {}              # whose sign-in -> the account it joined
        named: dict[tuple, str] = {}                # (device, account value) -> whose
        guests: list[tuple] = []                    # (device, sign-in, whose): never joined so far
        joins, own = [0], []                        # own: guests who joined an account of their own
        last: dict[int, dict[str, str]] = {n: {} for n in range(4)}
        written: dict[str, str] = {}                # record -> whose
        refused, numbers, busy, calm, died = [0], itertools.count(), [], [False], [0]

        class Died(BaseException):
            """The service's process ends here."""

        def whose(person: str) -> str:
            return joined_as.get(person, person)

        def check(window: int, ctx, record: dict | None) -> None:
            for item in [record, *record["siblings"]] if record and record["version"] else []:
                self.assertEqual(whose(value_of(item).split(b":")[0].decode()), whose(people[ctx.binding.device]))
                last[window][record["name"]] = item["version"]

        def call() -> None:
            window = rng.randrange(4)
            device, caller = windows[window]
            api = device.api
            identity = api.resolver.identity

            def in_the_gap(*args):
                found = identity(*args)
                api.resolver.identity = identity
                if not calm[0] and rng.random() < 0.1:
                    rng.choice((switch, switch, join_late))(device)
                return found
            api.resolver.identity = in_the_gap
            try:
                ctx = api.context(caller)
            finally:
                api.resolver.identity = identity
            person = people[ctx.binding.device]
            kind = rng.choices(("new", "over", "get", "fetch", "lease", "file", "status", "enabled"), (6, 4, 4, 2, 1, 2, 1, 1))[0]
            if kind == "status" or window not in handle:
                before, handle[window] = handle.get(window), api.get_status(ctx)["account"]
                self.assertTrue(handle[window])
                self.assertEqual(whose(named.setdefault((device, handle[window]), person)), whose(person))
                if before != handle[window]:
                    last[window].clear()
                return
            name, value = f"n{next(numbers)}", person.encode() + b":%d" % next(numbers)
            try:
                if kind == "new":
                    check(window, ctx, api.save(ctx, "saves", [[name, value, ""]], {})[0]["record"])
                    written[name] = person
                elif kind == "over" and last[window]:
                    old = rng.choice(sorted(last[window]))
                    check(window, ctx, api.save(ctx, "saves", [[old, value, last[window][old]]], {})[0]["record"])
                elif kind == "get" and last[window]:
                    check(window, ctx, api.get(ctx, "saves", rng.choice(sorted(last[window]))))
                elif kind == "file" and last[window]:
                    old = rng.choice(sorted(last[window]))
                    check(window, ctx, api.put_asset(ctx, "saves", old, "x", self.memfd(value), last[window][old], {})["record"])
                elif kind == "fetch":
                    for record in api.fetch_changes(ctx, "saves", "", 20)["records"] if ctx.knows else ():
                        check(window, ctx, record)
                elif kind == "lease":
                    api.lease(ctx, "saves", name, 60, False)
                elif kind == "enabled":
                    device.settings["enabled"] = not device.settings["enabled"]
            except ApiError as error:
                self.assertEqual(error.kind, "failed")
                self.assertFalse(ctx.knows)
                refused[0] += 1
                handle[window] = api.get_status(api.context(caller))["account"]
                last[window].clear()

        def sync(device) -> None:
            if device not in busy:
                busy.append(device)
                try:
                    device.sync()
                except Offline:
                    pass
                except Died:
                    self.next_process(device)
                    died[0] += 1
                finally:
                    busy.remove(device)

        def meanwhile() -> None:
            while not calm[0] and rng.random() < 0.4:
                rng.choice((call, call, call, lambda: switch(rng.choice((self.a, self.b)))))()

        def switch(device) -> None:
            if rng.random() < 0.15:
                guest = self.enrol(device, self.new_account(), setup=False, attach_first=False, allow=False)
                people[guest.hub.device] = f"g{next(numbers)}"
                guests.append((device, guest, people[guest.hub.device]))
                return
            dev = rng.choice([signs[0][device], signs[1][device], *(g[1] for g in guests if g[0] is device)])
            device.api.detach(dev.hub.device)       # what the service does first
            if rng.random() < 0.8:                  # else Sync can't start for this sign-in
                self.attach(device, dev)

        def join_late(device) -> None:
            """Somebody who has used the device for a while joins Sync: an account that is known here, or a new one."""
            mine = [g for g in guests if g[0] is device and g[1] is device.dev and device.api.binding.engine is not None]
            if not mine or busy:
                return
            guests.remove(mine[0])
            joins[0] += 1
            self.join(mine[0][1])
            if rng.random() < 0.5:
                device.api.settle_account()
            own.append(mine[0])

        def watch(engine) -> None:
            write, upload = engine.write, engine.upload

            def racing(*args, **options):
                meanwhile()
                answer = write(*args, **options)
                meanwhile()
                if not calm[0] and rng.random() < 0.05:
                    raise Offline("the connection was lost")
                if not calm[0] and rng.random() < 0.05 and len(busy) == 1:
                    raise Died                  # in the middle of a send, the answer not read
                return answer
            engine.write = racing
            engine.upload = lambda *args: (meanwhile(), upload(*args))[1]
        for sign in signs:
            for dev in sign.values():
                watch(dev.engine)
        for _ in range(self.CALLS):
            rng.choices((lambda: join_late(rng.choice((self.a, self.b))), call, lambda: sync(rng.choice((self.a, self.b))), lambda: switch(rng.choice((self.a, self.b))),
                         lambda: self.next_process(rng.choice((self.a, self.b)))), (1, 24, 6, 2, 1))[0]()
        calm[0] = True
        if self.LIVELY:
            self.assertGreater(refused[0], 5)
            self.assertGreater(died[0], 1)
            self.assertGreater(joins[0], 1)
            self.assertGreater(len(guests), 5)
        handles = set()
        for number, sign in enumerate(signs):
            for device in (self.a, self.b):
                device.settings["enabled"] = True
                self.attach(device, sign[device])
            for device in (self.a, self.b) * 3:
                device.sync()
            third = Device(self, f"Third {number}")
            third.install()
            third.allow()
            self.enrol(third, self.account if sign is first else other, sign[self.a])
            third.sync()
            third.sync()
            for device in (self.a, self.b, third):
                mine = device.api.get_status(device.ctx())["account"]
                rows = device.api.store(self.keys.owner, APP).names("saves", "", 1 << 30)
                values = {model.unb64(v["v"]).split(b":")[0].decode() for row in rows for v in AppStore.view(row)}
                self.assertLessEqual({whose(v) for v in values}, {f"p{number}"})
                self.assertEqual({r["name"] for r in rows}, {n for n, p in written.items() if whose(p) == f"p{number}"})
                handles.add((device.name, mine))
        self.assertEqual(len(handles), 6)
        for device, guest, person in guests + own:          # joined an account of their own, or never joined: all still here
            self.attach(device, guest)
            rows = device.api.store(self.keys.owner, APP).names("saves", "", 1 << 30)
            self.assertEqual({r["name"] for r in rows}, {n for n, p in written.items() if p == person})


if __name__ == "__main__":
    unittest.main()
