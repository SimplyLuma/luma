#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Photos library sync between devices: deletions go to the Trash and follow
restores and emptying; albums, favourites, captions and edits follow; a new
or empty catalog never deletes anything; a late device never brings a deleted
photo back. Two or three devices share an in-memory zone with version CAS."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from connect_records_fake import FakeAccount, Service  # noqa: E402
from prairie_apps import connect_photo_library as cpl  # noqa: E402
from prairie_apps import connect_photos  # noqa: E402
from prairie_apps.photos_adjustments import AdjustmentStore  # noqa: E402
from prairie_apps.photos_backend import PhotoLibrary  # noqa: E402


def png(seed: int) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"\x00" + bytes([seed % 256, (seed * 7) % 256, (seed * 13) % 256])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class Device:
    def __init__(self, root: Path, name: str, hub: FakeAccount, seeds=()):
        self.home = root / name
        self.pictures = self.home / "Photos"
        self.pictures.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "XDG_DATA_HOME": str(self.home / ".local/share"),
                    "XDG_PICTURES_DIR": str(self.pictures), "XDG_CONFIG_HOME": str(self.home / ".config")}
        for seed in seeds:
            (self.pictures / f"photo-{seed}.png").write_bytes(png(seed))
        self.service = Service(hub, name)
        self.zone = cpl.Zone(self.env, client=self.service.client())
        self.state: dict = {}
        self.scope = f"hub|{name}"
        self.catalog = PhotoLibrary(cpl.catalog_path(self.env))
        self.source = self.catalog.add_source(self.pictures)
        self.rescan()

    def rescan(self):
        record = self.state.setdefault(f"{self.scope}|photos", {})
        _items, record["cache"] = connect_photos.scan(self.pictures, record.get("cache", {}))
        self.catalog.scan_source(self.source.id)

    def sync(self, **kwargs):
        self.rescan()
        return cpl.sync_photo_library(environment=self.env, state=self.state, scope=self.scope, zone=self.zone, **kwargs)

    def asset(self, seed: int) -> str:
        uri = (self.pictures / f"photo-{seed}.png").resolve().as_uri()
        with closing(sqlite3.connect(self.catalog.database)) as connection:
            row = connection.execute("SELECT asset_id FROM copies WHERE uri=? OR original_uri=?", (uri, uri)).fetchone()
        return row[0]

    def copy_of(self, seed: int) -> str:
        with closing(sqlite3.connect(self.catalog.database)) as connection:
            return connection.execute("SELECT id FROM copies WHERE asset_id=?", (self.asset(seed),)).fetchone()[0]

    def record(self, seed: int):
        return self.catalog.asset(self.asset(seed))

    def trashed(self, seed: int) -> bool:
        with closing(sqlite3.connect(self.catalog.database)) as connection:
            rows = connection.execute("SELECT trashed FROM copies WHERE asset_id=?", (self.asset(seed),)).fetchall()
        return bool(rows) and all(row[0] for row in rows)

    def album(self, name: str):
        return next((album for album in self.catalog.albums() if album.name == name), None)

    def members(self, album_id: str) -> list[str]:
        with closing(sqlite3.connect(self.catalog.database)) as connection:
            rows = connection.execute("SELECT a.display_name FROM album_assets x JOIN assets a ON a.id=x.asset_id "
                                      "WHERE x.album_id=? ORDER BY x.position", (album_id,)).fetchall()
        return [row[0] for row in rows]


class PhotoLibrarySyncTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.hub = FakeAccount()
        self.a = Device(self.root, "a", self.hub, range(1, 6))
        self.b = Device(self.root, "b", self.hub, range(1, 6))

    def tearDown(self):
        shutil.rmtree(self.root)

    def both(self):
        self.a.sync()
        self.b.sync()

    def test_albums_favourites_captions_and_edits_follow(self):
        self.both()
        album = self.a.catalog.create_album("Sync test")
        self.a.catalog.add_to_album(album.id, [self.a.asset(3), self.a.asset(1)])
        self.a.catalog.set_favorite(self.a.asset(2), True)
        self.a.catalog.set_metadata(self.a.asset(2), caption="Lake")
        AdjustmentStore(self.a.catalog.database).update(self.a.asset(4), {"e": 25, "pre": "warm"})
        self.both()
        there = self.b.album("Sync test")
        self.assertIsNotNone(there)
        self.assertEqual(there.id, album.id, "the same album id everywhere")
        self.assertEqual(self.b.members(album.id), ["photo-3.png", "photo-1.png"], "order kept")
        self.assertTrue(self.b.record(2).favorite)
        self.assertEqual(self.b.record(2).caption, "Lake")
        self.assertEqual(AdjustmentStore(self.b.catalog.database).load(self.b.asset(4)), {"e": 25, "pre": "warm"})
        # Back the other way: rename, remove one, unfavourite, revert the edit.
        self.b.catalog.rename_album(album.id, "Sync test 2")
        self.b.catalog.remove_from_album(album.id, [self.b.asset(1)])
        self.b.catalog.set_favorite(self.b.asset(2), False)
        AdjustmentStore(self.b.catalog.database).update(self.b.asset(4), {"e": None, "pre": None})
        self.b.sync()
        self.a.sync()
        self.assertEqual(self.a.album("Sync test 2").id, album.id)
        self.assertEqual(self.a.members(album.id), ["photo-3.png"])
        self.assertFalse(self.a.record(2).favorite)
        self.assertEqual(AdjustmentStore(self.a.catalog.database).load(self.a.asset(4)), {})
        self.b.catalog.delete_album(album.id)
        self.b.sync()
        self.a.sync()
        self.assertIsNone(self.a.album("Sync test 2"))
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.a.zone.names().get(f"a:{album.id}"), None, "the album's record is a tombstone")

    def test_a_restart_isnt_a_new_library(self):
        """btrfs numbers its devices anew at every start; what was changed before it still counts, also with what an
        earlier version kept."""
        from prairie_apps.connect_guard import file_identity, same_file
        now = file_identity(self.a.catalog.database)
        self.assertTrue(same_file([64, now[1]], now))
        self.assertFalse(same_file([64, now[1] + 1], now))
        self.assertFalse(same_file([now[0] + 1, now[1], "fs"], now))
        self.both()
        self.a.catalog.set_favorite(self.a.asset(2), True)
        self.both()
        real = os.stat

        def stat(path, *more, **how):
            found = list(real(path, *more, **how))
            found[2] += 7
            return os.stat_result(found)
        self.b.catalog.set_favorite(self.b.asset(2), False)
        with mock.patch.object(os, "stat", stat):
            self.assertNotIn("new Photos catalog", str(self.b.sync()))
        self.a.sync()
        self.assertFalse(self.a.record(2).favorite)

    def test_deletes_go_to_the_trash_restore_and_empty(self):
        self.both()
        self.a.catalog.trash_copy(self.a.copy_of(2), Path(self.a.env["XDG_DATA_HOME"]))
        self.both()
        self.assertTrue(self.b.trashed(2), "deleted on A: in B's Recently Deleted")
        self.assertFalse((self.b.pictures / "photo-2.png").exists())
        sha = connect_photos.scan(self.a.pictures, {})[0]
        self.assertTrue(self.b.state[f"{self.b.scope}|photos"]["skip"], "never downloaded again")
        # Restored on B: back on A.
        self.b.catalog.restore_copy(self.b.copy_of(2))
        self.b.sync()
        self.a.sync()
        self.assertFalse(self.a.trashed(2))
        self.assertTrue((self.a.pictures / "photo-2.png").exists())
        self.assertEqual(self.a.state[f"{self.a.scope}|photos"]["skip"], [])
        # Deleted again and the Trash emptied on A: gone from B's Trash too.
        self.a.catalog.trash_copy(self.a.copy_of(2), Path(self.a.env["XDG_DATA_HOME"]))
        self.both()
        self.assertTrue(self.b.trashed(2))
        trash = Path(self.a.env["XDG_DATA_HOME"]) / "Trash"
        shutil.rmtree(trash)
        self.a.sync()
        self.b.sync()
        with closing(sqlite3.connect(self.b.catalog.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM assets WHERE display_name='photo-2.png'").fetchone()[0], 0)
        self.assertFalse(any((Path(self.b.env["XDG_DATA_HOME"]) / "Trash/files").glob("photo-2*")))
        with closing(sqlite3.connect(self.a.catalog.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM assets WHERE display_name='photo-2.png'").fetchone()[0], 0,
                             "the device that emptied its Trash forgets the copy too")
        del sha

    def test_a_late_device_never_brings_a_deleted_photo_back(self):
        self.both()
        self.a.catalog.trash_copy(self.a.copy_of(5), Path(self.a.env["XDG_DATA_HOME"]))
        self.a.sync()
        shutil.rmtree(Path(self.a.env["XDG_DATA_HOME"]) / "Trash")
        self.a.sync()
        late = Device(self.root, "c", self.hub, range(1, 6))
        late.sync()
        self.assertTrue(late.trashed(5), "emptied elsewhere while it was away: in its Trash, still recoverable")
        late.sync()
        self.a.sync()
        self.assertFalse((self.a.pictures / "photo-5.png").exists())

    def test_files_deleted_in_the_files_app_count(self):
        self.both()
        trash = Path(self.a.env["XDG_DATA_HOME"]) / "Trash"
        (trash / "files").mkdir(parents=True)
        (trash / "info").mkdir(parents=True)
        source = (self.a.pictures / "photo-3.png").resolve()
        (trash / "info/photo-3.png.trashinfo").write_text(f"[Trash Info]\nPath={source}\nDeletionDate=2026-11-28T10:00:00\n")
        shutil.move(source, trash / "files/photo-3.png")
        self.a.sync()
        self.b.sync()
        self.assertTrue(self.b.trashed(3))
        # Emptied in Files on A: gone from B's Trash, and from both catalogs.
        shutil.rmtree(trash)
        self.a.sync()
        self.b.sync()
        self.a.sync()
        for device in (self.a, self.b):
            with closing(sqlite3.connect(device.catalog.database)) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM assets WHERE display_name='photo-3.png'").fetchone()[0], 0)

    def test_a_new_or_empty_catalog_deletes_nothing(self):
        album = self.a.catalog.create_album("Keep")
        self.a.catalog.add_to_album(album.id, [self.a.asset(1)])
        self.a.catalog.set_favorite(self.a.asset(1), True)
        self.both()
        writes = self.hub.writes
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.b.catalog.database) + suffix).unlink(missing_ok=True)
        self.b.catalog = PhotoLibrary(cpl.catalog_path(self.b.env))
        self.b.source = self.b.catalog.add_source(self.b.pictures)
        self.b.sync()
        self.assertEqual(self.hub.writes, writes, "nothing sent")
        self.assertEqual(self.b.members(self.b.album("Keep").id), ["photo-1.png"], "taken back from the account")
        self.assertTrue(self.b.record(1).favorite)
        self.a.sync()
        self.assertIsNotNone(self.a.album("Keep"))
        # An empty library (no catalog, no files) sends nothing either.
        for path in self.b.pictures.iterdir():
            path.unlink()
        self.b.sync()
        self.assertEqual(self.hub.writes, writes)

    def test_one_name_two_albums_become_one(self):
        self.both()
        first = self.a.catalog.create_album("Trip")
        self.a.catalog.add_to_album(first.id, [self.a.asset(1)])
        second = self.b.catalog.create_album("Trip")
        self.b.catalog.add_to_album(second.id, [self.b.asset(2)])
        for _ in range(3):
            self.both()
        winner = min(first.id, second.id)
        for device in (self.a, self.b):
            self.assertEqual([album.id for album in device.catalog.albums()], [winner])
            self.assertEqual(sorted(device.members(winner)), ["photo-1.png", "photo-2.png"])

    def test_mass_deletion_is_held(self):
        many = Device(self.root, "m", self.hub, range(10, 60))
        other = Device(self.root, "n", self.hub, range(10, 60))
        many.sync()
        other.sync()
        for seed in range(10, 45):
            many.catalog.trash_copy(many.copy_of(seed), Path(many.env["XDG_DATA_HOME"]))
        asked = {}
        self.assertIn("held until you say so", many.sync(result=asked))
        self.assertEqual(asked, {"trash": 35})
        self.assertEqual([v for v in many.zone.names().values() if any("t" in st for st in v.values())], [], "nothing was sent")
        self.assertNotIn("trash", many.sync(answer="delete", result=(told := {})) and told)
        other.sync(result=(asked := {}))
        self.assertEqual(asked, {}, "the person has answered: no other device asks again")
        self.assertTrue(other.trashed(10))
        self.assertEqual([len(row) for row in other.zone.value(cpl.AGREED)["r"]], [3], "one stretch of time, no names, no fingerprints")

    def test_an_answer_is_about_those_deletions_only(self):
        """Deleted a second time, or by a device nobody asked: the question again, once for all."""
        big = Device(self.root, "m", self.hub, range(10, 120))
        small, third = Device(self.root, "n", self.hub, range(10, 60)), Device(self.root, "o", self.hub, range(10, 60))
        for device in (big, small, third):
            device.sync()
        for seed in range(10, 45):
            big.catalog.trash_copy(big.copy_of(seed), Path(big.env["XDG_DATA_HOME"]))
        big.sync(result=(asked := {}))
        self.assertEqual(asked, {}, "not many of its own")
        for device in (small, third):
            device.sync(result=(asked := {}))
            self.assertEqual(asked, {"trash": 35}, "most of what this one has: held back on the receiving side too")
            self.assertFalse(device.trashed(10))
        small.sync(answer="delete")
        third.sync(result=(asked := {}))
        self.assertEqual(asked, {}, "answered on the other device")
        self.assertTrue(small.trashed(10) and third.trashed(10))
        later = cpl.agreed_times(third.zone)[-1][1] + 3_600_000
        self.assertFalse(cpl.is_agreed(later, cpl.agreed_times(third.zone)))

    def test_what_is_agreed_is_said_before_it_is_deleted_and_goes_on_without_asking(self):
        """The hourly budget cuts the deletions in two: the rest of them isn't asked about again."""
        many = Device(self.root, "m", self.hub, range(10, 60))
        many.sync()
        for seed in range(10, 45):
            many.catalog.trash_copy(many.copy_of(seed), Path(many.env["XDG_DATA_HOME"]))
        many.zone.put("write_budget", [6.0, __import__("time").time()])
        many.sync(answer="delete", result=(asked := {}))
        self.assertNotIn("trash", asked)
        gone = lambda: sum("t" in st for name, value in many.zone.names().items() if name.startswith("p:") for st in value.values())  # noqa: E731
        self.assertTrue(0 < gone() < 35, gone())
        self.assertTrue(many.zone.value(cpl.AGREED)["r"])
        many.zone.put("write_budget", [300.0, __import__("time").time()])
        many.sync(result=(asked := {}))
        self.assertEqual((asked, gone()), ({}, 35))

    def test_a_large_library_goes_in_portions(self):
        device = Device(self.root, "m", self.hub, range(10, 12))
        zone, calls = device.zone, []
        put = zone.client.put
        with mock.patch.object(zone.client, "put", side_effect=lambda label, rows: (calls.append(rows), put(label, rows))[1]), \
                mock.patch.object(cpl, "MOST_TO_A_CALL", 20_000):
            answer = zone.save_many({f"p:{n:02x}": {f"{i:064x}": {"f": 1} for i in range(50)} for n in range(16)})
        self.assertEqual(([len(rows) for rows in calls], sum(saved for saved, _now in answer.values())), ([4, 4, 4, 4], 16))

    def test_stretches_of_time(self):
        zone = Device(self.root, "m", self.hub, range(10, 12)).zone
        cpl.agree(zone, {5_000, 9_000, 40_000, 900_000})
        self.assertEqual([row[:2] for row in cpl.agreed_times(zone)], [[5_000, 40_000], [900_000, 900_000]])
        self.assertEqual([cpl.is_agreed(at, cpl.agreed_times(zone)) for at in (4_999, 20_000, 40_001, 900_000, None)], [False, True, False, True, False])
        for bad in ({"r": [[1, 2]]}, {"r": "x"}, {"r": [["a", 2, 3]]}, [], None):
            zone.save(cpl.AGREED, bad)
            self.assertEqual(cpl.agreed_times(zone), [])

    def test_many_at_once_kept(self):
        many = Device(self.root, "m", self.hub, range(10, 60))
        other = Device(self.root, "n", self.hub, range(10, 60))
        many.sync(), other.sync()
        for seed in range(10, 45):
            many.catalog.trash_copy(many.copy_of(seed), Path(many.env["XDG_DATA_HOME"]))
        many.sync(answer="keep")
        self.assertTrue((many.pictures / "photo-10.png").exists(), "back from Recently Deleted here")
        many.sync()
        for seed in range(10, 45):      # on a device with many more, where that isn't much: the smaller one asks
            many.catalog.trash_copy(many.copy_of(seed), Path(many.env["XDG_DATA_HOME"]))
        with mock.patch.object(cpl, "mass_drop", return_value=False):
            many.sync()
        other.sync(result=(asked := {}))
        self.assertEqual(asked, {"trash": 35})
        other.sync(answer="keep")       # asked on the other device: back everywhere
        many.sync(answer="keep")
        self.assertTrue((many.pictures / "photo-44.png").exists())
        self.assertTrue((other.pictures / "photo-44.png").exists())
        self.assertEqual(many.state[f"{many.scope}|photos"]["skip"], [])

    def sha(self, seed):
        import hashlib
        return hashlib.sha256(png(seed)).hexdigest()

    def test_thirty_days_in_recently_deleted_then_gone_everywhere(self):
        self.both()
        now = int(__import__("time").time() * 1000)
        self.a.catalog.trash_copy(self.a.copy_of(2), Path(self.a.env["XDG_DATA_HOME"]))
        self.both()
        for days, clock in ((29, True), (31, False)):       # not yet; and never by a clock that is wrong
            self.a.sync(now=now + days * cpl.DAY_MS if clock else 0)
            self.assertTrue(self.a.trashed(2))
        self.a.sync(now=now + 31 * cpl.DAY_MS)
        self.assertFalse(any((Path(self.a.env["XDG_DATA_HOME"]) / "Trash/files").glob("photo-2*")), "gone here")
        self.assertIn(self.sha(2), self.a.state[f"{self.a.scope}|photos"]["emptied"])
        self.b.sync(stored={self.sha(2)})
        self.assertTrue(self.b.trashed(2), "its file is still in the account: not from here yet")
        self.b.sync(stored=set())
        self.assertFalse(any((Path(self.b.env["XDG_DATA_HOME"]) / "Trash/files").glob("photo-2*")), "gone there")
        self.assertTrue((self.b.pictures / "photo-3.png").exists())

    def test_added_again_after_it_was_deleted_for_good(self):
        self.both()
        self.a.catalog.trash_copy(self.a.copy_of(2), Path(self.a.env["XDG_DATA_HOME"]))
        self.both()
        self.a.catalog.empty_trash()
        self.both()
        for _ in range(2):
            self.both()
        (self.a.pictures / "again.png").write_bytes(png(2))
        for _ in range(3):
            self.both()
        self.assertTrue((self.a.pictures / "again.png").exists(), "it stays: the person added it again")
        for device in (self.a, self.b):
            self.assertEqual(device.state[f"{device.scope}|photos"]["skip"], [], "and it comes to the other device again")

    def test_restored_where_it_was_still_here(self):
        """Deleted for good on A while C was away; C finds it in its Trash and takes it back."""
        late = Device(self.root, "c", self.hub, range(1, 6))
        late.sync(), self.both()
        self.a.catalog.trash_copy(self.a.copy_of(5), Path(self.a.env["XDG_DATA_HOME"]))
        self.both()
        self.a.catalog.empty_trash()
        self.both()
        late.sync()
        self.assertTrue(late.trashed(5))
        late.sync()
        late.catalog.restore_copy(late.copy_of(5))
        for _ in range(2):
            late.sync(), self.both()
        self.assertTrue((late.pictures / "photo-5.png").exists())
        self.assertEqual(self.a.state[f"{self.a.scope}|photos"]["skip"], [])

    def test_an_idle_pass_leaves_the_catalog_alone(self):
        # A library photo deleted in Files long ago: in the Trash, in no catalog.
        trash = Path(self.a.env["XDG_DATA_HOME"]) / "Trash"
        (trash / "files").mkdir(parents=True)
        (trash / "info").mkdir(parents=True)
        (trash / "files/ghost.png").write_bytes(png(99))
        (trash / "info/ghost.png.trashinfo").write_text(f"[Trash Info]\nPath={self.a.pictures.resolve()}/ghost.png\n")
        self.a.sync()
        self.a.sync()

        # Opening the catalog writes it, a local change that would start the next pass.
        with mock.patch.object(PhotoLibrary, "_initialize", side_effect=AssertionError("catalog opened")):
            cpl.sync_photo_library(environment=self.a.env, state=self.a.state, scope=self.a.scope, zone=self.a.zone)

    def test_photos_own_empty_reaches_every_device(self):
        self.both()
        AdjustmentStore(self.a.catalog.database).update(self.a.asset(2), {"e": 30})
        self.a.catalog.set_favorite(self.a.asset(2), True)
        self.both()
        asset = self.a.asset(2)
        self.a.catalog.trash_copy(self.a.copy_of(2), Path(self.a.env["XDG_DATA_HOME"]))
        self.both()
        self.assertTrue(self.b.trashed(2))
        # Empty Recently Deleted in Photos: its own permanent delete, not a Trash folder emptied.
        result = self.a.catalog.empty_trash()
        self.assertEqual(len(result.completed), 1)
        with closing(sqlite3.connect(self.a.catalog.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM metadata WHERE key=?",
                                                (f"photos.adjustments.{asset}",)).fetchone()[0], 0, "its edits went with it")
        self.a.sync()
        self.b.sync()
        with closing(sqlite3.connect(self.b.catalog.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM assets WHERE display_name='photo-2.png'").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM metadata WHERE key LIKE 'photos.adjustments.%'").fetchone()[0], 0)
        self.assertFalse(any((Path(self.b.env["XDG_DATA_HOME"]) / "Trash/files").glob("photo-2*")))
        states = [st for value in self.a.zone.names().values() if isinstance(value, dict)
                  for sha, st in value.items() if len(sha) == 64 and st.get("x")]
        self.assertEqual(len(states), 1)
        self.assertEqual(set(states[0]), {"t", "x"}, "only the tombstone stays: no favourite, no edit")
        self.assertEqual([copy for copy in self.a.zone.get("library")["known"] if not copy.startswith("path:")], [],
                         "the destroyed copy is forgotten once agreed")

    def test_a_catalog_made_again_empties_nothing(self):
        self.both()
        self.a.catalog.trash_copy(self.a.copy_of(4), Path(self.a.env["XDG_DATA_HOME"]))
        self.both()
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.a.catalog.database) + suffix).unlink(missing_ok=True)
        self.a.catalog = PhotoLibrary(cpl.catalog_path(self.a.env))
        self.a.source = self.a.catalog.add_source(self.a.pictures)
        self.a.sync()
        self.b.sync()
        self.assertTrue(self.b.trashed(4), "rows missing from a new catalog are no permanent delete")

    def test_sync_off_or_no_records_interface(self):
        self.a.service.state = "off"
        with mock.patch.object(cpl, "RecordsClient", self.a.service.client):
            line = cpl.sync_photo_library(environment=self.a.env, state=self.a.state, scope=self.a.scope)
        self.assertIn("not synced (Sync is turned off on this device)", line)

        class NoService:
            def changed(self):
                return False

            def status(self, zone):
                raise cpl.ZoneUnavailable("this Luma Connect Sync has no records interface yet")
        with self.assertRaises(cpl.ZoneUnavailable):
            cpl.Zone(self.a.env, client=NoService())

    def test_merge_rules(self):
        base = {"f": 1, "al": {"x": 1}}
        self.assertEqual(cpl.merge_state({"f": 1, "al": {"x": 1, "y": 2}}, base, {"al": {"x": 1}, "c": "hi"}),
                         {"c": "hi", "al": {"x": 1, "y": 2}})
        self.assertEqual(cpl.merge_state({"t": 5}, {}, {"x": 9, "t": 3}), {"t": 3, "x": 9})
        self.assertEqual(cpl.merge_state(None, base, {"c": "z"}), {"c": "z"})


if __name__ == "__main__":
    unittest.main(verbosity=1)
