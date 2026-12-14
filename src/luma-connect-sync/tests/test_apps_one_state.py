# SPDX-License-Identifier: Apache-2.0
"""OtherState, Merged and SetDeviceFiles: an app reaches its own folder and its own versions, nothing else."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path

from luma_connect_sync.apps_api.limits import ApiError
from luma_connect_sync.apps_api.one_state import GIVEN, OneState, check_globs, covers

GAME, NOTES = "org.example.Game", "org.example.Notes"


class Versions:
    """CORE's side, two apps with one kept version each."""

    def __init__(self, root: Path) -> None:
        self.root, self.kept, self.done, self.asked = root, {}, [], []

    def keep(self, app: str, version: str, device: str = "Zenbook") -> Path:
        folder = self.root / app / version
        (folder / "data/saves").mkdir(parents=True)
        (folder / "data/library.txt").write_text(f"{app} on {device}")
        (folder / "data/saves/1.sav").write_bytes(b"\1" * 3_000_000)
        os.symlink("library.txt", folder / "data/link")
        self.kept[app] = {"id": version, "device": device, "time": 1_800_000_000}
        return folder

    def other_state(self, app):
        self.asked.append(app)
        return self.kept.get(app)

    def open_version(self, app, version):
        return self.root / app / version

    def merged(self, app, version):
        self.done.append((app, version))
        del self.kept[app]


class Base(unittest.TestCase):
    def setUp(self):
        hold = tempfile.TemporaryDirectory()
        self.root = Path(hold.name)
        self.addCleanup(lambda: (os.system(f"chmod -R u+w '{self.root}'"), hold.cleanup()))
        self.homes = {app: self.root / "var" / app for app in (GAME, NOTES)}
        for folder in self.homes.values():
            (folder / "data").mkdir(parents=True)
        self.versions = Versions(self.root / "versions")
        self.state = OneState(self.root / "device-files.json")
        self.state.source = lambda _binding: self.versions
        self.state.folder_of = self.homes.get
        self.told = []
        self.state.changed = self.told.append

    def ctx(self, app=GAME):
        return types.SimpleNamespace(caller=types.SimpleNamespace(app=app), binding=None)

    def refused(self, kind, call, *args):
        with self.assertRaises(ApiError) as caught:
            call(*args)
        self.assertEqual(caught.exception.kind, kind)
        return str(caught.exception)


class Other(Base):
    def test_whole_and_read_only_in_the_apps_own_folder(self):
        self.versions.keep(GAME, "v1")
        self.versions.keep(NOTES, "v7")
        version, path, device, at = self.state.other_state(self.ctx())
        self.assertEqual((version, device, at), ("v1", "Zenbook", 1_800_000_000_000))
        path = Path(path)
        self.assertEqual(path, self.homes[GAME] / "cache" / GIVEN / "v1")
        self.assertEqual((path / "data/library.txt").read_text(), f"{GAME} on Zenbook")
        self.assertEqual((path / "data/saves/1.sav").stat().st_size, 3_000_000)
        self.assertEqual(os.readlink(path / "data/link"), "library.txt")
        for entry in (path, path / "data", path / "data/library.txt"):
            self.assertFalse(entry.stat().st_mode & 0o222, entry)
        self.assertEqual(self.state.other_state(self.ctx())[1], str(path), "asked again: the same copy")
        self.assertEqual(set(self.versions.asked), {GAME}, "only ever asked for the caller")

    def test_none(self):
        self.assertEqual(self.state.other_state(self.ctx()), ("", "", "", 0))
        self.state.source = lambda _binding: None           # signed out, or another account by now
        self.versions.keep(GAME, "v1")
        self.assertEqual(self.state.other_state(self.ctx()), ("", "", "", 0))

    def test_merged_ends_it_and_the_kept_version_stays(self):
        kept = self.versions.keep(GAME, "v1")
        self.state.other_state(self.ctx())
        self.state.merged(self.ctx(), "v1")
        self.assertEqual(self.versions.done, [(GAME, "v1")])
        self.assertFalse((self.homes[GAME] / "cache" / GIVEN).exists())
        self.assertTrue((kept / "data/library.txt").is_file())
        self.refused("not_found", self.state.merged, self.ctx(), "v1")

    def test_another_apps_version_cant_be_named(self):
        self.versions.keep(GAME, "v1")
        self.versions.keep(NOTES, "v7")
        for version in ("v7", "", "../org.example.Notes/v7", f"../{NOTES}/v7"):
            self.refused("not_found", self.state.merged, self.ctx(), version)
        self.assertEqual(self.versions.done, [])

    def test_a_newer_state_takes_the_older_copys_place(self):
        self.versions.keep(GAME, "v1")
        old = Path(self.state.other_state(self.ctx())[1])
        self.versions.keep(GAME, "v2", "Surface")
        new = Path(self.state.other_state(self.ctx())[1])
        self.assertFalse(old.exists())
        self.assertEqual((new / "data/library.txt").read_text(), f"{GAME} on Surface")

    def test_a_link_in_the_cache_leads_nowhere(self):
        self.versions.keep(GAME, "v1")
        outside = self.root / "outside"
        (outside / GIVEN).mkdir(parents=True)
        (outside / GIVEN / "mine").write_text("keep")
        os.symlink(outside, self.homes[GAME] / "cache")
        self.refused("failed", self.state.other_state, self.ctx())
        os.unlink(self.homes[GAME] / "cache")
        (self.homes[GAME] / "cache").mkdir()
        os.symlink(outside / GIVEN, self.homes[GAME] / "cache" / GIVEN)
        self.refused("failed", self.state.other_state, self.ctx())
        self.state.merged(self.ctx(), "v1")
        self.assertEqual((outside / GIVEN / "mine").read_text(), "keep")

    def test_nothing_is_taken_away_while_the_account_isnt_there(self):
        self.versions.keep(GAME, "v1")
        path = Path(self.state.other_state(self.ctx())[1])
        self.state.source = lambda _binding: None
        self.assertEqual(self.state.other_state(self.ctx()), ("", "", "", 0))
        self.assertEqual(self.state.left_out(self.ctx()), [])
        self.assertTrue((path / "data/library.txt").is_file())

    def test_a_link_the_app_left_beside_it_is_unlinked_not_followed(self):
        self.versions.keep(GAME, "v1")
        given = self.homes[GAME] / "cache" / GIVEN
        given.mkdir(parents=True)
        os.symlink(self.homes[NOTES], given / "v0")
        (self.homes[NOTES] / "data/mine").write_text("keep")
        self.state.other_state(self.ctx())
        self.assertEqual(sorted(os.listdir(given)), ["v1"])
        self.assertEqual((self.homes[NOTES] / "data/mine").read_text(), "keep")


class DeviceFiles(Base):
    def test_kept_per_app(self):
        self.state.set_device_files(self.ctx(), ["data/sync-notes.json", "data/device/", "data/sync-notes.json"])
        self.assertEqual(self.state.device_files.of(GAME), ["data/sync-notes.json", "data/device"])
        self.assertEqual(self.state.device_files.of(NOTES), [])
        self.assertEqual(self.told, [GAME])
        self.state.set_device_files(self.ctx(), ["data/sync-notes.json", "data/device"])
        self.assertEqual(self.told, [GAME], "the same list again changes nothing")
        self.state.set_device_files(self.ctx(), [])
        self.assertEqual(self.state.device_files.of(GAME), [])

    def test_never_climbs_and_never_the_whole_folder(self):
        for glob in ("/etc/passwd", "../org.example.Notes/data", "data/../../x", "data//x", "./data", "", "*", "**", "?", "data", "data/",
                     "a\\b", "a\0b", "x" * 201, 7):
            self.refused("invalid", self.state.set_device_files, self.ctx(), [glob])
        self.refused("invalid", self.state.set_device_files, self.ctx(), "data/x")
        self.refused("invalid", self.state.set_device_files, self.ctx(), ["data/x"] * 65)
        self.assertEqual(self.state.device_files.of(GAME), [])

    def test_a_database_stays_in_the_state(self):
        folder = self.homes[GAME] / "data"
        (folder / "deep/er").mkdir(parents=True)
        for path in (folder / "library.db", folder / "deep/er/index"):
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE games (id)")
        (folder / "notes.json").write_text("{}")
        for glob in ("data/library.db", "data/*.db", "data/*", "data/deep", "data/*/er", "data/d??p/er/index"):
            self.assertIn("is a database", self.refused("refused", self.state.set_device_files, self.ctx(), ["data/notes.json", glob]))
        self.state.set_device_files(self.ctx(), ["data/notes.json", "data/*.txt"])
        self.state.set_device_files(self.ctx(NOTES), ["data/library.db"])       # its own folder has none

    def test_patterns(self):
        self.assertTrue(covers("data/device", "data/device/a/b"))
        self.assertTrue(covers("data/*.json", "data/a.json"))
        self.assertFalse(covers("data/*.json", "data/x/a.json"), "* stays within one name")
        self.assertFalse(covers("notes.json", "data/notes.json"), "from the top of the folder")
        self.assertEqual(check_globs(["data/a/", "data/a"]), ["data/a"])

    def test_a_broken_file_declares_nothing(self):
        (self.root / "device-files.json").write_text('{"org.example.Game": ["../x"], "org.example.Notes": 3}')
        self.assertEqual((self.state.device_files.of(GAME), self.state.device_files.of(NOTES)), ([], []))


if __name__ == "__main__":
    unittest.main()
