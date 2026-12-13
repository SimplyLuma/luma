# SPDX-License-Identifier: Apache-2.0
"""Over the budget an app's folder goes on syncing without its largest files (appdata.leave_out). A file that stays out is
never read as deleted, by this version or the released one; one the person deletes is."""
from __future__ import annotations

import importlib.util
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_gone  # noqa: E402
import test_sync  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP, MIB = "org.example.Kiln", 1024 * 1024
SAVE, ONE, TWO, THREE = "data/Battery Saves/a.sav", "data/roms/one.iso", "data/roms/two.iso", "data/roms/three.iso"


class Released(appdata.AppData):
    """The released version: a folder over the budget doesn't sync at all, files over MAX_FILE aren't there, and the
    manifest is read and written without anything that stays out."""

    def leaves(self, target):
        return {}

    def sync_app(self, target, **kwargs):
        if appdata.folder_bytes(target.folder, self.patterns_for(target)) > appdata.BUDGET:
            return self._state(target.app, "over_budget")
        return super().sync_app(target, **kwargs)


def released(device):
    old = device.appdata
    cls = Released
    if path := os.environ.get("LUMA_SYNC_RELEASED_APPDATA"):        # the released file itself
        spec = importlib.util.spec_from_file_location("luma_connect_sync.appdata_released", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        module.BUDGET, module.dconf_paths, cls = appdata.BUDGET, lambda _app: [], module.AppData
    device.appdata = cls(device.engine, device.local, old.device, old.device_name)
    device.appdata.versions_root = old.versions_root
    return device


class LargeTests(test_sync.Base):
    sync, kept = test_appdata_gone.GoneTests.sync, test_appdata_gone.GoneTests.kept

    def setUp(self) -> None:
        super().setUp()
        for name, value in (("dconf_paths", lambda _app: []), ("BUDGET", 10 * MIB), ("MAX_FILE", 20 * MIB)):
            patch = mock.patch.object(appdata, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.a, self.b, self.c = self.device("Tablet"), self.device("Laptop"), self.device("Desktop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        self.joined(self.a, self.c)
        self.clock = 1_760_000_000

    def put(self, device, name: str, size: int, fill: bytes = b"a") -> None:
        path = device.target(APP).folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fill * size)
        self.clock += 10
        os.utime(path, (self.clock, self.clock))

    def has(self, device) -> dict[str, tuple[int, bytes]]:
        return {name: (len(data), data[:1]) for name, data in test_sync.tree(device.target(APP).folder).items()}

    def on_account(self, device) -> dict[str, dict]:
        device.engine.fetch(device.target(APP).zone)
        _version, head = device.engine.get(device.target(APP).zone, "head")
        return {rel: e for rel, e in device.appdata.remote_manifest(device.target(APP), head)["files"].items() if e["t"] == "f"}

    def left(self, device) -> list[str]:
        return (device.appdata.info(APP).get("large") or {}).get("units", [])

    def test_saves_go_on_and_nothing_left_out_is_deleted(self) -> None:
        for old in (False, True):
            with self.subTest(released=old):
                self.setUp()
                if old:
                    released(self.b)
                self.put(self.a, SAVE, 100)
                self.put(self.a, ONE, 4 * MIB)                      # on the account
                self.sync(self.a, self.b, self.c)
                self.put(self.a, TWO, 8 * MIB)                      # over the budget: never sent
                self.put(self.a, SAVE, 120, b"b")
                self.sync(self.a, self.b, self.c)
                self.assertEqual(self.left(self.a), [TWO])
                for device in (self.b, self.c):
                    self.assertEqual(self.has(device), {SAVE: (120, b"b"), ONE: (4 * MIB, b"a")})
                self.put(self.a, THREE, 9 * MIB)                    # 21 MiB: everything large but ONE stays out
                self.put(self.b, SAVE, 130, b"c")                   # and an update arrives in that folder
                self.sync(self.b, self.a, self.c)
                self.assertEqual(self.has(self.a), {SAVE: (130, b"c"), ONE: (4 * MIB, b"a"), TWO: (8 * MIB, b"a"), THREE: (9 * MIB, b"a")})
                self.put(self.a, "data/roms/z.iso", 5 * MIB)     # ONE fits no more: the account keeps it as it was
                self.put(self.a, ONE, 7 * MIB, b"x")
                self.put(self.a, SAVE, 140, b"d")
                self.sync(self.a, self.b, self.c, self.a)
                self.assertIn(ONE, self.left(self.a))
                self.assertEqual(self.on_account(self.a)[ONE]["s"], 4 * MIB)
                self.assertEqual(self.has(self.b), {SAVE: (140, b"d"), ONE: (4 * MIB, b"a"), "data/roms/z.iso": (5 * MIB, b"a")})
                for name in (TWO, THREE, "data/roms/z.iso"):     # room again: what was changed meanwhile goes out
                    (self.a.target(APP).folder / name).unlink()
                self.sync(self.a, self.b, self.c)
                self.assertEqual(self.left(self.a), [])
                for device in (self.a, self.b, self.c):
                    self.assertEqual(self.has(device), {SAVE: (140, b"d"), ONE: (7 * MIB, b"x")})

    def test_a_deleted_file_is_deleted_also_one_that_stays_out(self) -> None:
        for where in "ab":
            with self.subTest(where):
                self.setUp()
                self.put(self.a, SAVE, 100)
                self.put(self.a, ONE, 8 * MIB)
                self.sync(self.a, self.b, self.c)
                for device in (self.a, self.b):
                    self.put(device, TWO, 7 * MIB, device.name[0].encode())     # each its own, over the budget: ONE stays out
                self.sync(self.a, self.b)
                self.assertEqual(self.left(self.a), [ONE])
                (getattr(self, where).target(APP).folder / ONE).unlink()
                self.sync(self.a, self.b, self.a, self.c)
                for device in (self.a, self.b, self.c):
                    self.assertNotIn(ONE, self.has(device))
                    self.assertIn(SAVE, self.has(device))

    def test_changed_elsewhere_while_it_stays_out_here_keeps_both(self) -> None:
        for old in (False, True):
            for known in (True, False):
                with self.subTest(released=old, on_the_account_before=known):
                    self.setUp()
                    if old:
                        released(self.b)
                    self.put(self.a, SAVE, 100)
                    if known:
                        self.put(self.a, ONE, 3 * MIB)
                    self.sync(self.a, self.b)
                    self.put(self.a, ONE, 9 * MIB, b"t")
                    self.put(self.a, TWO, 5 * MIB)
                    self.sync(self.a)
                    self.assertEqual(self.left(self.a), [ONE])
                    self.put(self.b, ONE, 4 * MIB, b"l")
                    self.sync(self.b, self.a, self.a)
                    self.assertEqual(self.has(self.a)[ONE], (9 * MIB, b"t"), "nothing is written over")
                    self.assertEqual(self.on_account(self.a)[ONE]["s"], 4 * MIB, "nor on the account")
                    (self.a.target(APP).folder / TWO).unlink()
                    self.sync(self.a, self.b)
                    self.assertEqual((self.has(self.a)[ONE], self.has(self.b)[ONE]), ((4 * MIB, b"l"),) * 2)
                    self.assertEqual([len(text) for text in self.kept(self.a)], [9 * MIB])
                    self.assertFalse(self.a.appdata.info(APP).get("apart"))

    def test_over_the_file_limit_stays_here_and_is_not_deleted(self) -> None:
        self.put(self.a, SAVE, 100)
        self.put(self.a, ONE, 3 * MIB)
        self.sync(self.a, self.b)
        self.put(self.a, ONE, 21 * MIB)
        self.put(self.b, SAVE, 101)
        self.sync(self.a, self.b, self.a)
        self.assertEqual((self.has(self.a)[ONE][0], self.has(self.b)[ONE][0], self.has(self.a)[SAVE][0]), (21 * MIB, 3 * MIB, 101))

    def test_the_choice(self) -> None:
        folder = self.a.target(APP).folder
        choose = lambda before=(), ok=False: sorted(appdata.leave_out(folder, self.a.appdata.patterns, before, ok))  # noqa: E731
        (folder / "data").mkdir(parents=True)
        db = sqlite3.connect(folder / "data/Library")               # no ending that says so
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE t (b BLOB)")
        db.execute("INSERT INTO t VALUES (zeroblob(?))", (7 * MIB // 2,))
        db.commit()
        self.assertTrue((folder / "data/Library-wal").stat().st_size > 3 * MIB)
        self.put(self.a, "data/b.iso", 34 * MIB // 10)
        self.put(self.a, "data/a.iso", 34 * MIB // 10)
        self.assertEqual(choose(), ["data/a.iso"], "equal sizes by name; the larger database goes on syncing")
        self.put(self.a, "data/Save States/s", 7 * MIB)
        self.assertEqual(choose(), ["data/Save States/s", "data/a.iso", "data/b.iso"], "then the largest save, last")
        self.put(self.a, "data/Save States/s", 3 * MIB)
        self.put(self.a, "data/Library-journal", 5 * MIB)
        self.assertEqual(choose(), ["data/Library", "data/a.iso", "data/b.iso"], "a database whole, with its -wal")
        self.assertEqual(choose(ok=True), [], "the person opted in")
        db.close()
        for name in ("data/Library", "data/Library-journal", "data/Save States/s"):
            (folder / name).unlink()
        self.put(self.a, "data/a.iso", 5 * MIB)
        for size, before, out in ((4.8, (), []), (5.2, (), ["data/a.iso"]), (4.8, ("data/a.iso",), ["data/a.iso"]), (4.2, ("data/a.iso",), [])):
            self.put(self.a, "data/b.iso", int(size * MIB) if size < 5 else 5 * MIB + 1)
            got = choose(before)
            self.assertEqual(len(got), len(out), (size, before, got))

    def test_opted_in_syncs_everything(self) -> None:
        self.a.appdata.set_info(APP, large_ok=True)
        self.put(self.a, ONE, 6 * MIB)
        self.put(self.a, TWO, 7 * MIB)
        self.sync(self.a, self.b)
        self.assertEqual(self.has(self.b), self.has(self.a))


if __name__ == "__main__":
    unittest.main()
