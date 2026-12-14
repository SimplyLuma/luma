# SPDX-License-Identifier: Apache-2.0
"""Luma's own native apps (Sticky Notes, Maps, Streamy) sync their data folder like a Flatpak's."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_sync import Base

from luma_connect_sync import appdata, apptargets, quiet
from luma_connect_sync.appdata import NATIVE_OWNER, Target


class ListTests(unittest.TestCase):
    def test_the_shipped_list(self) -> None:
        apps = {spec["id"]: spec for spec in appdata.native_apps()}
        self.assertEqual(set(apps), {"org.projectluma.StickyNotes", "org.projectluma.Maps", "org.projectluma.Streamy"})
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/home/p/.local/share"}):
            self.assertEqual(appdata.native_folder(apps["org.projectluma.StickyNotes"]), Path("/home/p/.local/share/luma/sticky-notes"))
        self.assertEqual(apps["org.projectluma.Streamy"]["exclude"], ["fake"])

    def test_bad_entries_are_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "native.d").mkdir()
            (Path(root) / "native.d/10.toml").write_text(
                '[[apps]]\nid = "org.example.Good"\nfolder = "data:good"\n'
                '[[apps]]\nid = "org.example.Escape"\nfolder = "data:../../etc"\n'
                '[[apps]]\nid = "org.example.Home"\nfolder = "home:x"\n'
                '[[apps]]\nid = "nodots"\nfolder = "data:x"\n')
            with unittest.mock.patch.object(apptargets, "DATA_DIRS", [Path(root)]):
                self.assertEqual([spec["id"] for spec in appdata.native_apps()], ["org.example.Good"])

    def test_targets_only_for_installed_apps(self) -> None:
        with tempfile.TemporaryDirectory() as applications:
            Path(applications, "org.projectluma.Maps.desktop").write_text("[Desktop Entry]\n")
            with unittest.mock.patch.object(apptargets, "APPLICATIONS", Path(applications)), \
                    unittest.mock.patch("luma_connect_sync.apps.installed_flatpaks", return_value={}), \
                    unittest.mock.patch("luma_connect_sync.apps.store_records", return_value=[]):
                targets = appdata.targets("dev")
        self.assertEqual(list(targets), ["org.projectluma.Maps"])
        self.assertEqual((targets["org.projectluma.Maps"].kind, targets["org.projectluma.Maps"].owner), ("native", NATIVE_OWNER))
        self.assertTrue(targets["org.projectluma.Maps"].syncs)

    def test_running_is_read_from_this_persons_processes(self) -> None:
        with tempfile.TemporaryDirectory() as proc:
            for pid, argv in (("10", [b"/usr/bin/python3", b"/usr/bin/org.projectluma.StickyNotes"]),
                              ("11", [b"/usr/bin/luma-maps"]), ("12", [b"/usr/bin/vim", b"streamy"])):
                Path(proc, pid).mkdir()
                Path(proc, pid, "cmdline").write_bytes(b"\0".join(argv) + b"\0")
            self.assertEqual(quiet.running_native(Path(proc)), {"org.projectluma.StickyNotes", "org.projectluma.Maps"})


class RoundTripTests(Base):
    def test_sticky_notes_follow_and_the_excluded_stays(self) -> None:
        a, b = self.device("Dell"), self.device("Surface")
        pending = a.account.begin_setup()
        a.account.setup(pending.entropy)
        self.joined(a, b)
        ta = Target("org.projectluma.Streamy", "native", a.root / "home/.local/share/streamy", "Streamy", NATIVE_OWNER, exclude=["fake"])
        tb = Target("org.projectluma.Streamy", "native", b.root / "home/.local/share/streamy", "Streamy", NATIVE_OWNER, exclude=["fake"])
        for device in (a, b):
            device.appdata.mark_opened("org.projectluma.Streamy")       # Luma brought it: it syncs once it was opened here
        ta.folder.mkdir(parents=True)
        (ta.folder / "project.json").write_text('{"scenes": ["Main"]}')
        (ta.folder / "fake").mkdir()
        (ta.folder / "fake/a.png").write_bytes(b"test image")
        db = sqlite3.connect(ta.folder / "notes.sqlite3")
        db.execute("CREATE TABLE notes(t TEXT)")
        db.execute("INSERT INTO notes VALUES('milk')")
        db.commit()
        db.close()
        self.assertEqual(a.appdata.sync_app(ta, quiet=True), "synced")
        self.assertEqual(b.appdata.sync_app(tb, quiet=True), "synced")
        self.assertEqual((tb.folder / "project.json").read_text(), '{"scenes": ["Main"]}')
        self.assertFalse((tb.folder / "fake").exists())
        self.assertEqual(sqlite3.connect(tb.folder / "notes.sqlite3").execute("SELECT t FROM notes").fetchall(), [("milk",)])


if __name__ == "__main__":
    unittest.main()
