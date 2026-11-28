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


class FakeHub:
    def __init__(self):
        self.records: dict[str, tuple[int, object]] = {}
        self.writes = 0


class FakeZone:
    """Zone with the engine's semantics: a mirror of the last version seen, saves over it, conflicts return the current."""

    def __init__(self, hub: FakeHub):
        self.hub, self.mirror, self.kv = hub, {}, {}

    def fetch(self):
        changed = [name for name, (version, _v) in self.hub.records.items() if self.mirror.get(name, (0, None))[0] != version]
        for name in changed:
            self.mirror[name] = self.hub.records[name]
        return len(changed)

    def value(self, name):
        return self.mirror.get(name, (0, None))[1]

    def names(self):
        return {name: value for name, (_version, value) in self.mirror.items() if value is not None}

    def save(self, name, value):
        base = self.mirror.get(name, (0, None))[0]
        current = self.hub.records.get(name, (0, None))
        if current[0] != base:
            self.mirror[name] = current
            return False, current[1]
        self.hub.records[name] = self.mirror[name] = (base + 1, value)
        self.hub.writes += 1
        return True, value

    def save_many(self, values):
        return {name: self.save(name, value) for name, value in values.items()}

    def get(self, key, default=None):
        return self.kv.get(key, default)

    def put(self, key, value):
        self.kv[key] = value


class Device:
    def __init__(self, root: Path, name: str, hub: FakeHub, seeds=()):
        self.home = root / name
        self.pictures = self.home / "Photos"
        self.pictures.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "XDG_DATA_HOME": str(self.home / ".local/share"),
                    "XDG_PICTURES_DIR": str(self.pictures), "XDG_CONFIG_HOME": str(self.home / ".config")}
        for seed in seeds:
            (self.pictures / f"photo-{seed}.png").write_bytes(png(seed))
        self.zone = FakeZone(hub)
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
        self.hub = FakeHub()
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
        with self.assertRaises(cpl.PhotoLibrarySyncError):
            many.sync()
        many.sync(accept_drop=True)
        with self.assertRaises(cpl.PhotoLibrarySyncError):
            other.sync()
        self.assertFalse(other.trashed(10), "held back on the receiving side too")
        other.sync(accept_drop=True)
        self.assertTrue(other.trashed(10))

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

    def test_merge_rules(self):
        base = {"f": 1, "al": {"x": 1}}
        self.assertEqual(cpl.merge_state({"f": 1, "al": {"x": 1, "y": 2}}, base, {"al": {"x": 1}, "c": "hi"}),
                         {"c": "hi", "al": {"x": 1, "y": 2}})
        self.assertEqual(cpl.merge_state({"t": 5}, {}, {"x": 9, "t": 3}), {"t": 3, "x": 9})
        self.assertEqual(cpl.merge_state(None, base, {"c": "z"}), {"c": "z"})


if __name__ == "__main__":
    unittest.main(verbosity=1)
