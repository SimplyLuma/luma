# SPDX-License-Identifier: Apache-2.0
"""Review of app data sync (bc44e060): security, privacy, cost. Each test says what should be true; red = finding."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_appdata_big_files as big  # noqa: E402
from luma_connect_sync import appdata, hub as hubmod  # noqa: E402
from luma_connect_sync.apps_api import one_state  # noqa: E402
from luma_connect_sync.appstate import Act, State, Entry, decide  # noqa: E402
from luma_connect_sync.appuse import Moment, UseLog, parse  # noqa: E402

APP = big.APP
DAY = 86400


class Review(big.test_sync.Base):
    put, sync = big.BigFileTests.put, big.BigFileTests.sync

    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(appdata, "dconf_paths", lambda _app: [])
        patch.start()
        self.addCleanup(patch.stop)
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)

    def read(self, device, name):
        path = device.target(APP).folder / name
        return path.read_bytes() if path.is_file() else None

    def targets(self, device, *apps):
        rows = {app: device.target(app) for app in (apps or (APP,))}
        return mock.patch.object(appdata, "targets", lambda _d="": rows)

    def use(self, device) -> None:
        """A real use in the real log, closed by the next answer of the Hub."""
        device.appdata.use_log.seen(APP, front=True, input=True)
        device.engine.refresh_zones()

    def zone(self, device):
        return self.fake.accounts[self.account]["zones"][device.engine.zone_id(device.target(APP).zone)]

    # -- the Hub
    def test_hub_replays_an_old_state(self) -> None:
        """A Hub that serves the account's earlier head again must not put it over the newest state."""
        self.put(self.a, "data/doc", b"first")
        self.sync(self.a, self.b)
        name = next(n for n, row in self.zone(self.a)["records"].items()
                    if self.a.engine._open(self.a.engine.zone_id(self.a.target(APP).zone), {**row, "name": n, "ciphertext": _b64(row["ciphertext"])})[0] == "head")
        old = copy.deepcopy(self.zone(self.a)["records"][name])
        self.put(self.a, "data/doc", b"weeks of work")
        self.sync(self.a, self.b)
        self.assertEqual(self.read(self.b, "data/doc"), b"weeks of work")
        with self.fake.lock:
            account = self.fake.accounts[self.account]
            old["seq"] = self.fake.bump(account)
            self.zone(self.a)["records"][name] = old
            if "seq" in self.zone(self.a):
                self.zone(self.a)["seq"] = old["seq"]
        for device in (self.a, self.b):
            device.engine.refresh_zones()
            try:
                self.sync(device)
            except (appdata.SnapshotAborted, hubmod.HubError) as error:
                print("stopped:", error)
        kept = [len(d.appdata._versions(d.target(APP))) for d in (self.a, self.b)]
        self.assertEqual((self.read(self.a, "data/doc"), self.read(self.b, "data/doc")), (b"weeks of work",) * 2, f"versions kept: {kept}")

    def test_hub_clock_deletes_copies_only_this_device_has(self) -> None:
        """A Hub whose clock is far ahead for one day must not make a device delete local copies at once."""
        target = self.a.target(APP)
        self.put(self.a, "data/doc", b"mine")
        self.sync(self.a)
        kept = self.a.appdata.keep_version(target, "data/doc", target.folder / "data/doc", "Desktop (another account)")
        self.a.appdata.kept_versions(APP)                       # shown in Settings a moment ago
        self.fake.ahead = 100 * DAY * 1000
        self.a.engine.refresh_zones()
        with self.targets(self.a):
            try:
                self.a.appdata.prune_versions()
            except hubmod.HubError as error:
                print("prune:", error)
        self.assertTrue(kept.is_file(), "deleted the day it was made, on the Hub's word")

    def test_control_right_hub_time(self) -> None:
        self.one_use_then_a_right_clock(0)

    def test_one_wrong_hub_time_doesnt_poison_used_last(self) -> None:
        """The Hub's clock is years ahead for one use and right again afterwards: uses must count again."""
        self.one_use_then_a_right_clock(3650)

    def one_use_then_a_right_clock(self, days: int) -> None:
        self.put(self.a, "data/lib.db", b"none yet")
        self.sync(self.a, self.b)
        self.fake.ahead = days * DAY * 1000
        self.a.engine.refresh_zones()
        self.use(self.a)
        self.put(self.a, "data/lib.db", b"a1")
        self.sync(self.a)
        self.fake.ahead = 0
        for device in (self.a, self.b):
            device.engine.refresh_zones()
        self.sync(self.b)
        self.assertEqual(self.read(self.b, "data/lib.db"), b"a1")
        # From here every clock is right. A writes by itself, B is used: B's must win, or A's owner be told.
        self.put(self.a, "data/lib.db", b"a2 by itself")
        self.put(self.b, "data/lib.db", b"b2 the person's")
        time.sleep(0.05)
        self.use(self.b)
        self.sync(self.a, self.b, self.a)
        rows = self.b.appdata._versions(self.b.target(APP))
        self.assertEqual(self.read(self.b, "data/lib.db"), b"b2 the person's", [(r["device_name"], "told" if r["seen"] is None else "no notice") for r in rows.values()])

    def test_a_use_from_the_future_is_no_time(self) -> None:
        """appuse.parse() drops it with now=; the contract asks for that; the rule gets it without."""
        now = int(time.time() * 1000)
        record = {"device": "x", "at": now + 3650 * DAY * 1000, "sure": True, "near": 0}
        self.assertIsNone(parse(record, now=now).at)
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a)
        manifest = self.a.appdata.base_manifest(self.a.target(APP))
        state = appdata.state_of({**manifest, "used": record}, None)
        self.assertIsNone(state.used.at)

    def test_a_sweep_from_the_future_holds_nobody(self) -> None:
        """A device wrote a sweep with a time far ahead (a Hub's wrong clock, or on purpose) and never ended it."""
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        label = self.a.target(APP).zone
        head = self.a.engine.get(label, "head")[1]
        self.a.engine.save(label, "head", {**head, "sweep": {"device": self.a.hub.device, "at": int(time.time() * 1000) + 3650 * DAY * 1000}})
        self.put(self.b, "data/doc", b"2 the person's")
        self.b.engine.refresh_zones()
        real = self.b.appdata.use_log.now
        with mock.patch.object(self.b.appdata.use_log, "now", lambda: real() + 30 * DAY * 1000):      # a month later
            state = self.b.appdata.sync_app(self.b.target(APP), quiet=True)
        self.assertEqual(state, "synced")

    # -- another device that is broken or taken over
    def test_one_bad_version_record_doesnt_empty_the_page(self) -> None:
        other = "org.example.Other"
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        for name, record in (("time", {"time": "yesterday"}), ("seen", {"seen": "x"}), ("kept", {"device": "d", "kept": None})):
            with self.subTest(name):
                self.b.engine.save(self.b.target(APP).zone, f"version:{'0' * 31}1", {"device": "d", "kept": 5, "time": 5, "size": 1, **record})
                self.b.engine.save(self.b.target(APP).zone, f"version:{'0' * 31}2", {"device": "d", "kept": 5, "time": 5, "size": 1})
                self.a.engine.refresh_zones()
                self.a.engine.fetch(self.a.target(APP).zone)
                with self.targets(self.a, APP, other):
                    self.assertEqual(len(self.a.appdata.overview()), 2)

    def test_one_bad_state_doesnt_stop_the_other_apps(self) -> None:
        """sync_appdata lets only SnapshotAborted, OSError and sqlite3.Error pass to the next app."""
        self.put(self.a, "data/doc", b"1")
        self.sync(self.a, self.b)
        target = self.a.target(APP)
        good = self.a.appdata.base_manifest(target)
        for name, change in (("no time", lambda m: m["files"]["data/doc"].pop("mt")), ("no mode", lambda m: m["files"]["data/doc"].pop("m")),
                             ("time too big", lambda m: m["files"]["data/doc"].update(mt=1 << 80)), ("mode a word", lambda m: m["files"]["data/doc"].update(m="rw")),
                             ("left_out a list", lambda m: m.update(left_out=["x"])), ("left_out numbers", lambda m: m.update(left_out={"data": 5})),
                             ("surrogate", lambda m: m["files"].update({"data/\ud800": m["files"]["data/doc"]})),
                             ("long name", lambda m: m["files"].update({"x" * 300: m["files"]["data/doc"]})),
                             ("deep", lambda m: m["files"].update({"/".join("d" * 3000): m["files"]["data/doc"]}))):
            with self.subTest(name):
                bad = json.loads(json.dumps(good))
                change(bad)
                bad["state"] = os.urandom(16).hex()
                zone = self.a.engine.zone(target.zone)["zone"]
                self.a.engine.refresh_zones()
                self.a.engine.fetch(target.zone)
                with mock.patch.object(appdata.records, "write_state", lambda m: json.dumps(m, sort_keys=True).encode()):      # as a device writes it that checks nothing
                    stored = self.a.appdata.store_manifest(zone, bad, None)
                self.a.engine.save(target.zone, "head", {"snapshot": stored["_snapshot"], "manifest": stored["_blobs"], "device": "a", "owner": target.owner,
                                                         "device_name": "Desktop", "created": 1, "state": bad["state"]})
                self.b.engine.refresh_zones()
                try:
                    self.sync(self.b)
                except (appdata.SnapshotAborted, OSError, sqlite3.Error, hubmod.HubError) as error:
                    print(name, "->", type(error).__name__)      # its own row only
                except Exception as error:  # noqa: BLE001
                    self.fail(f"{type(error).__name__}: {error} ends the whole cycle, also for every other app")

    def test_a_state_id_is_what_is_in_it(self) -> None:
        """version:<id of what B has> planted with something else: B must still keep its own before it is replaced."""
        self.put(self.a, "data/lib.db", b"none yet")
        self.sync(self.a, self.b)
        mine = b"b's only copy"
        self.put(self.b, "data/lib.db", mine)
        target = self.b.target(APP)
        victim = self.b.appdata.look(target, self.b.appdata.base_manifest(target))["state"]
        head = self.a.engine.get(target.zone, "head")[1]
        self.a.engine.save(target.zone, f"version:{victim}", {"state": victim, "snapshot": head["snapshot"], "manifest": head["manifest"], "device": "a",
                                                              "device_name": "Desktop", "time": 1, "kept": 1, "size": 1, "winner": "", "seen": None})
        self.put(self.a, "data/lib.db", b"a2")
        self.use(self.a)
        self.sync(self.a)
        self.b.engine.refresh_zones()
        self.sync(self.b)
        self.assertEqual(self.read(self.b, "data/lib.db"), b"a2")
        kept = [self.b.appdata.open_version(target, row["id"]) / "data/lib.db" for row in self.b.appdata.versions(target)]
        self.assertIn(mine, [path.read_bytes() for path in kept if path.is_file()])

    # -- a hostile app
    def test_a_database_made_to_be_slow(self) -> None:
        """20 KB of SQLite whose rows are each a gigabyte when read: the digest is made outside the sandbox."""
        path = self.put(self.a, "data/x.db", b"")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE t(a, b GENERATED ALWAYS AS (zeroblob(200000000)) VIRTUAL)")
        db.executemany("INSERT INTO t(a) VALUES(?)", [(i,) for i in range(1000)])
        db.commit(), db.close()
        done = threading.Event()
        import resource

        def run() -> None:
            appdata.database_digest(path.parent, "x.db", ["x.db"], self.root / "scratch")
            done.set()
        before = time.process_time()
        threading.Thread(target=run, daemon=True).start()
        ended = done.wait(20)
        print(f"file {path.stat().st_size} bytes; {time.process_time() - before:.0f} s CPU; {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MB at most; ended: {ended}")
        self.assertTrue(ended)

    def test_deep_folders_in_the_cache_take_the_services_descriptors(self) -> None:
        folder = self.root / "deep/app"
        at = folder / "cache" / one_state.GIVEN
        at.mkdir(parents=True)
        fd = os.open(at, os.O_RDONLY)
        for _ in range(3000):
            os.mkdir("d", dir_fd=fd)
            new = os.open("d", os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = new
        os.close(fd)
        most = [0]
        real = os.open

        def counted(*a, **k):
            most[0] = max(most[0], len(os.listdir("/proc/self/fd")))
            return real(*a, **k)
        state = one_state.OneState(self.root / "g.json")
        try:
            with mock.patch.object(one_state.os, "open", counted):
                state._clear(folder)
        except RecursionError:
            print("RecursionError")
        print("descriptors at most:", most[0], "still there:", at.exists())
        self.assertLess(most[0], 100)

    def test_a_database_swapped_for_a_link_is_not_opened(self) -> None:
        """The file was a database when the folder was read and is a link to another app's when it is copied."""
        other = self.put(self.b, "data/secret.db", b"")
        db = sqlite3.connect(other)
        db.execute("PRAGMA journal_mode=WAL").fetchall(), db.execute("CREATE TABLE t(a)"), db.execute("INSERT INTO t VALUES('secret')"), db.commit()
        mine = self.put(self.a, "data/x.db", b"").parent
        (mine / "x.db").unlink()
        (mine / "x.db").symlink_to(other)
        digest = appdata.database_digest(mine, "x.db", ["x.db"], self.root / "scratch")
        db.close()
        self.assertIsNone(digest, "read another app's database through the link")

    def test_deep_folders_dont_stop_the_other_apps(self) -> None:
        """One app makes 1,200 folders in each other; taking a state walks them by recursion."""
        self.put(self.a, "data/doc", b"one")
        self.sync(self.a, self.b)
        at = self.b.target(APP).folder / "data"
        fd = os.open(at, os.O_RDONLY)
        for _ in range(1200):
            os.mkdir("d", dir_fd=fd)
            new = os.open("d", os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = new
        os.close(fd)
        self.put(self.a, "data/doc", b"two")
        self.sync(self.a)
        self.b.engine.refresh_zones()
        try:
            self.sync(self.b)
        except (appdata.SnapshotAborted, OSError, sqlite3.Error):
            pass
        except RecursionError:
            self.fail("RecursionError ends the whole cycle, also for every other app")

    # -- what stays on the disk
    def kept_on_b(self) -> None:
        self.put(self.a, "data/lib.db", b"none yet")        # SQLite takes a file of one byte for an empty database
        self.sync(self.a, self.b)
        self.put(self.a, "data/lib.db", b"one from a"), self.put(self.b, "data/lib.db", b"the first person's")
        self.use(self.a), self.sync(self.a), self.b.engine.refresh_zones(), self.sync(self.b)

    def test_an_opened_version_isnt_the_next_accounts(self) -> None:
        self.kept_on_b()
        row = self.b.appdata.versions(self.b.target(APP))[0]
        place = self.b.appdata.open_version(self.b.target(APP), row["id"])
        self.account = "acct-another"
        next_one = self.device("Laptop again")
        next_one.account.setup(next_one.account.begin_setup().entropy)
        next_one.appdata.versions_root = self.b.appdata.versions_root          # one folder per person's home, not per account
        try:
            got = next_one.appdata.open_version(next_one.target(APP), row["id"])
        except Exception:  # noqa: BLE001
            got = None
        self.assertNotEqual(got, place, "the account that has no such version gets the other account's files")

    def test_an_opened_version_is_checked_when_it_is_given(self) -> None:
        """~/.local/share/luma/connect-sync/versions is in reach of every app with access to the home folder, unlike ~/.var/app."""
        self.kept_on_b()
        target = self.b.target(APP)
        other = self.b.appdata.other_state(target)
        file = self.b.appdata.open_version(target, other["id"]) / "data/lib.db"
        before = file.read_bytes()
        file.chmod(0o600), file.write_bytes(b"planted")
        self.assertEqual((self.b.appdata.open_version(target, self.b.appdata.other_state(target)["id"]) / "data/lib.db").read_bytes(), before)

    # -- cost
    def test_the_list_of_100_apps(self) -> None:
        apps = [f"org.example.App{n}" for n in range(100)]
        for app in apps[:20]:
            folder = self.a.target(app).folder
            folder.mkdir(parents=True), (folder / "doc").write_bytes(app.encode())
            self.a.appdata.sync_app(self.a.target(app), quiet=True)
            for n in range(5):
                self.a.engine.save(self.a.target(app).zone, f"version:{n:032x}", {"device": "x", "device_name": "X", "kept": n, "time": n, "size": 1, "seen": None})
        with self.targets(self.a, *apps):
            t = time.time()
            for _ in range(10):
                self.a.appdata.overview()
            print(f"overview of 100 apps: {(time.time() - t) * 100:.0f} ms, without targets(); once per AppDataChanged")

    def test_one_unreadable_file_isnt_the_whole_folder_again(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        for n in range(8):
            self.put(self.a, f"data/big{n}", os.urandom(1 << 20))
        self.put(self.a, "data/zz", b"closed").chmod(0)
        time.sleep(0.2)                     # what was written this moment is read again: another write could leave the same times
        read = [0]
        real = appdata.open_verified

        def counted(root, rel, info):
            fd = real(root, rel, info)
            read[0] += info.st_size
            return fd
        rows = []
        seen = appdata.digests.open_as_seen

        def counted_there(root, rel, info):
            fd = seen(root, rel, info)
            read[0] += info.st_size
            return fd
        with mock.patch.object(appdata, "open_verified", counted), mock.patch.object(appdata.digests, "open_as_seen", counted_there):
            for _ in range(3):
                read[0] = 0
                try:
                    self.sync(self.a)
                except OSError:
                    pass
                rows.append(read[0] >> 20)
        print("MiB read per pass:", rows, self.a.appdata.info(APP).get("state"), self.a.appdata.info(APP).get("reason"))
        self.assertEqual(rows[1:], [0, 0])

    def test_opening_a_version_looks_at_the_room_first(self) -> None:
        self.put(self.a, "data/lib.db", b"0" * 4000)
        self.sync(self.a, self.b)
        self.put(self.a, "data/lib.db", b"1" * 4000), self.put(self.b, "data/lib.db", b"2" * 4000)
        self.use(self.a), self.sync(self.a), self.b.engine.refresh_zones(), self.sync(self.b)
        target = self.b.target(APP)
        row = self.b.appdata.versions(target)[0]
        usage = mock.Mock(free=100)
        got = []
        real = self.b.appdata._assemble
        with mock.patch.object(appdata.shutil, "disk_usage", lambda _p: usage), \
                mock.patch.object(self.b.appdata, "_assemble", lambda *a: (got.append(1), real(*a))):
            try:
                self.b.appdata.open_version(target, row["id"])
            except Exception as error:  # noqa: BLE001
                print(type(error).__name__, error)
        self.assertEqual(got, [], "wrote 4000 bytes on a disk with 100 free")


def _b64(value):
    import base64
    return value if isinstance(value, str) else base64.b64encode(value).decode()


if __name__ == "__main__":
    unittest.main()
