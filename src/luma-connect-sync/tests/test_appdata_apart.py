# SPDX-License-Identifier: Apache-2.0
"""Two devices that were apart for weeks (a game library): saves on one, a new game on the other, and the same SQLite
database, with its -wal, changed on both. No file is lost; the database that isn't used is kept whole and can be used."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_gone  # noqa: E402
import test_sync  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP, DB = "org.example.Kiln", "data/Library.sqlite3"
NOV28, DEC9, DEC10, DEC12 = 1795867200, 1796817600, 1796904000, 1797076800


def games(path: Path) -> list[str]:
    with tempfile.TemporaryDirectory() as root:                     # read a copy: opening one would fold its -wal in
        for suffix in ("", "-wal"):
            if Path(f"{path}{suffix}").exists():
                shutil.copy2(f"{path}{suffix}", f"{root}/db{suffix}")
        db = sqlite3.connect(f"{root}/db")
        try:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            return [row[0] for row in db.execute("SELECT name FROM games ORDER BY name")]
        finally:
            db.close()


class ApartTests(test_sync.Base):
    sync = test_appdata_gone.GoneTests.sync

    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(appdata, "dconf_paths", lambda _app: [])
        patch.start()
        self.addCleanup(patch.stop)
        self.a, self.b = self.device("Tablet"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)

    def put(self, device, name: str, text: str, at: int) -> None:
        path = device.target(APP).folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (at, at))

    def add(self, device, game: str, at: int, wal: bool = True) -> None:
        """The app adds a game and is closed hard: the row is only in the -wal. Without ``wal``: folded in on close."""
        path = device.target(APP).folder / DB
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as root:
            for suffix in ("", "-wal"):
                if Path(f"{path}{suffix}").exists():
                    shutil.move(f"{path}{suffix}", f"{root}/db{suffix}")
            db = sqlite3.connect(f"{root}/db")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS games (name TEXT)")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("INSERT INTO games VALUES (?)", (game,))
            db.commit()
            if not wal:
                db.close()
            for suffix in ("", "-wal"):
                if Path(f"{root}/db{suffix}").exists():
                    shutil.copy2(f"{root}/db{suffix}", f"{path}{suffix}")
                    os.utime(f"{path}{suffix}", (at, at))
            db.close()

    def together(self) -> None:
        self.add(self.a, "Old game", NOV28, wal=False)
        self.put(self.a, "data/Battery Saves/old.sav", "28 Nov", NOV28)
        self.sync(self.a, self.b, self.a)

    def apart(self, tablet: int, laptop: int, laptop_wal: bool) -> None:
        self.put(self.a, "data/Battery Saves/old.sav", "9 Dec", DEC9)
        self.put(self.a, "data/Battery Saves/new.sav", "10 Dec", DEC10)
        self.put(self.b, "data/roms/New game.gba", "the game", DEC12)
        self.add(self.a, "Found on the tablet", tablet)
        self.add(self.b, "New game", laptop, laptop_wal)
        for device in (self.a, self.b):
            device.appdata.set_info(APP, last_synced=NOV28)
            device.appdata.mark_opened(APP)

    def check(self, winner: str, loser: str) -> None:
        self.sync(self.b, self.a, self.b, self.a)
        found = [test_sync.tree(device.target(APP).folder) for device in (self.a, self.b)]
        self.assertEqual(found[0], found[1])
        files = {name: data for name, data in found[0].items() if not name.startswith(DB)}
        self.assertEqual(files, {"data/Battery Saves/old.sav": b"9 Dec", "data/Battery Saves/new.sav": b"10 Dec",
                                 "data/roms/New game.gba": b"the game"})
        library = self.a.target(APP).folder / DB
        self.assertEqual(games(library), sorted(["Old game", winner]), f"{loser} is missing from the library")
        kept = [row for row in self.a.appdata.kept_versions(APP) if any(name.startswith(DB) for name in row["files"])]   # where the two met
        self.assertEqual(len(kept), 1, "the database and its -wal are one version")
        self.assertEqual(games(self.a.appdata.versions_root / APP / kept[0]["label"] / DB), sorted(["Old game", loser]))
        self.assertIn(DB, [row["path"] for row in self.b.appdata.siblings(self.b.target(APP))])
        card = self.a.local.get("conflicts")[-1]
        self.assertEqual((card["app"], DB in card["files"]), (APP, True))
        self.a.appdata.use_version(self.a.target(APP), kept[0]["label"])
        self.assertEqual(games(library), sorted(["Old game", loser]), "used, without the other's -wal")
        back = [row for row in self.a.appdata.kept_versions(APP) if any(name.startswith(DB) for name in row["files"])]
        self.assertEqual([games(self.a.appdata.versions_root / APP / row["label"] / DB) for row in back], [sorted(["Old game", winner])])

    def test_the_newer_database_is_used_and_the_other_kept(self) -> None:
        for tablet, laptop, wal in ((DEC10, DEC12, True), (DEC12, DEC10, True), (DEC12, DEC10, False), (DEC10, DEC12, False)):
            with self.subTest(tablet=tablet, laptop=laptop, laptop_wal=wal):
                self.setUp()
                self.together()
                self.apart(tablet, laptop, wal)
                rows = ("Found on the tablet", "New game")
                self.check(*(rows if tablet > laptop else rows[::-1]))

    def test_without_the_base(self) -> None:
        self.together()
        self.apart(DEC10, DEC12, True)
        self.a.appdata._manifest_path(self.a.target(APP)).unlink()
        self.check("New game", "Found on the tablet")

    def labels(self, device) -> dict[str, list[str]]:
        root = device.appdata.versions_root / APP
        return {row["label"]: games(root / row["label"] / DB) for row in device.appdata.kept_versions(APP) if DB in row["files"]}

    def rounds(self) -> list[list[str]]:
        """Three conflicts within a minute; the tablet's database loses each time. Returns what each one held."""
        self.together()
        lost = []
        for number in range(1, 4):
            self.add(self.a, f"Tablet {number}", DEC10 + number)
            self.add(self.b, f"Laptop {number}", DEC12 + number)
            lost.append(games(self.a.target(APP).folder / DB))
            self.sync(self.b, self.a, self.b)
            self.assertEqual(games(self.a.target(APP).folder / DB), games(self.b.target(APP).folder / DB))
        return lost

    def old(self, device, days: int = 40) -> None:
        for path in (device.appdata.versions_root / APP).iterdir():
            os.utime(path, (time.time() - days * 86400,) * 2)

    def prune(self, device) -> None:
        with mock.patch.object(appdata, "targets", lambda _device: {APP: device.target(APP)}):
            device.appdata.prune_versions()

    def test_every_losing_database_is_kept_whole_and_stays(self) -> None:
        lost = self.rounds()
        self.assertCountEqual(self.labels(self.a).values(), lost)
        for label in self.labels(self.a):
            folder = self.a.appdata.versions_root / APP / label / "data"
            alone = sqlite3.connect(f"file:{folder / 'Library.sqlite3'}?immutable=1", uri=True)
            rows = [row[0] for row in alone.execute("SELECT name FROM games ORDER BY name")]
            alone.close()
            self.assertEqual(len(games(folder / "Library.sqlite3")), len(rows) + 1, "the last game is only in the -wal")
        self.old(self.a)
        self.prune(self.a)
        self.assertCountEqual(self.labels(self.a).values(), lost, "no library goes while it is the only copy here")
        self.assertTrue(all(row["stays"] for row in self.a.appdata.kept_versions(APP)))
        for label, held in list(self.labels(self.a).items()):           # each can be used, and keeps what it replaces
            before = games(self.a.target(APP).folder / DB)
            self.a.appdata.use_version(self.a.target(APP), label)
            self.assertEqual(games(self.a.target(APP).folder / DB), held)
            self.assertIn(before, self.labels(self.a).values())

    def test_the_zone_keeps_both_parts_of_every_losing_database(self) -> None:
        """On every device, with its pieces, whichever side lost; the Hub deletes neither before the zone goes."""
        lost = self.rounds()
        self.add(self.a, "Tablet wins", DEC12 + 9)
        self.add(self.b, "Laptop loses", DEC12 + 8)
        lost.append(games(self.b.target(APP).folder / DB))
        self.sync(self.b, self.a, self.b)
        zone = self.b.engine.zone(self.b.target(APP).zone)["zone"]
        rows = {suffix: [row["file"] for row in self.b.appdata.siblings(self.b.target(APP)) if row["path"] == DB + suffix] for suffix in ("", "-wal")}
        found = []
        with tempfile.TemporaryDirectory() as root:
            for number, wal in enumerate(rows["-wal"]):
                for other, main in enumerate(rows[""]):
                    path = Path(root, f"{number}-{other}")
                    self.b.appdata._assemble(zone, main, path, {})
                    self.b.appdata._assemble(zone, wal, Path(f"{path}-wal"), {})
                    try:
                        found.append(games(path))
                    except (sqlite3.Error, AssertionError):
                        pass                                            # parts of two different ones
        for held in lost:
            self.assertIn(held, found)

    def test_what_an_old_version_may_lose(self) -> None:
        self.together()
        root = self.a.appdata.versions_root / APP / "20261001-1000 Laptop"
        for name, size in (("data/roms/game.iso", 3_000_000), ("data/Battery Saves/x.sav", 2_000_000), ("data/a.txt", 600_000), ("data/b.txt", 500_000)):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(b"k" * size)
        shutil.copy2(self.a.target(APP).folder / "data/Battery Saves/old.sav", root / "data/Battery Saves/old.sav")
        self.prune(self.a)
        self.old(self.a, 29)
        self.prune(self.a)
        self.assertEqual(len(test_sync.tree(root)), 5)
        self.old(self.a)
        with mock.patch.object(appdata, "KEEP_SMALL", 700_000):
            self.prune(self.a)
            self.prune(self.a)
        self.assertEqual(sorted(test_sync.tree(root)), ["data/Battery Saves/x.sav", "data/b.txt"])

    def test_a_database_that_changes_while_it_is_kept_is_not(self) -> None:
        self.together()
        self.apart(DEC10, DEC12, True)
        self.sync(self.b)
        keep = self.a.appdata.keep_version

        def opened(target, rel, *args, **kwargs):
            if rel == DB + "-wal":
                (target.folder / rel).write_bytes(b"written by the app meanwhile")
            return keep(target, rel, *args, **kwargs)
        with mock.patch.object(self.a.appdata, "keep_version", opened), self.assertRaises(appdata.SnapshotAborted):
            self.a.appdata.sync_app(self.a.target(APP), quiet=True)


if __name__ == "__main__":
    unittest.main()
