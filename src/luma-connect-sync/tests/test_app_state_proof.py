# SPDX-License-Identifier: Apache-2.0
"""What the generated histories can't show with one app: one app's trouble is its own."""
from __future__ import annotations

import errno
import sqlite3
import types
import unittest
from unittest import mock

import app_state_files
from app_state_histories import World
from app_state_model import Fault, Oracle
from luma_connect_sync import appdata, sync


class OneAppsTrouble(unittest.TestCase):
    def setUp(self) -> None:
        self.files = app_state_files.Files("new")
        self.world = World({"devices": ["Desk", "Lap"], "old": [], "steps": [], "seed": 0, "profile": ""}, self.files)
        self.addCleanup(self.files.close)
        self.files.active = "Desk"
        one = self.files.target("Desk")
        self.targets = {name: appdata.Target(name, "flatpak", one.folder.with_name(name), name, owner=one.owner) for name in ("org.example.A", "org.example.B")}
        for target in self.targets.values():
            (target.folder / "data").mkdir(parents=True)
            (target.folder / "data/notes.txt").write_text(target.app)

    def pass_(self, error: Exception | None) -> dict[str, str]:
        dev = self.files.dev["Desk"]
        real = dev.appdata._sync_app

        def call(target, *args):
            if error and target.app == "org.example.A":
                raise error
            return real(target, *args)
        me = types.SimpleNamespace(hub=dev.hub, local=dev.local, appdata=dev.appdata, watcher=types.SimpleNamespace(quiet=lambda _a: True, wait_for=lambda _a: None),
                                   emit=lambda *_a: None, _ask_for_update=lambda *_a: None)
        with mock.patch.object(appdata, "targets", lambda _d="": self.targets), mock.patch.object(sync, "_held", lambda *_a: False), \
                mock.patch.object(sync.apps, "flatpak_build", lambda _a: ("", 0)), mock.patch.object(dev.appdata, "_sync_app", call):
            try:
                sync.Sync.sync_appdata(me)
            except type(error) if error else ():
                pass
            return {row["app"][-1]: row["status"] for row in dev.appdata.overview()}

    def test_the_other_apps_sync_and_this_one_never_says_synced(self) -> None:
        for error in (OSError(errno.ENOSPC, "full"), OSError(errno.EIO, "broken"), PermissionError(errno.EACCES, "no"), appdata.SnapshotAborted("changed"),
                      sqlite3.OperationalError("database or disk is full")):
            with self.subTest(error=error):
                self.assertEqual(self.pass_(None), {"A": "synced", "B": "synced"})
                (self.targets["org.example.B"].folder / "data/notes.txt").write_text(repr(error))
                said = self.pass_(error)
                self.assertEqual(said["B"], "synced")
                self.assertNotEqual(said["A"], "synced")
                head = self.files.dev["Desk"].appdata
                target = self.targets["org.example.B"]
                self.assertFalse(head.local_changed(target, head.base_manifest(target)), "the other app's change wasn't sent")


class AStopWhileTaking(unittest.TestCase):
    """The judge itself: what may be in a folder after a stop, when the state before and the one taken each have a large file."""

    def found(self, taking: dict, seen: dict) -> dict:
        oracle, mine = Oracle(), {"data/a": "1", "data/disc.iso": "L3"}
        oracle.edited("Desk", taking, "Desk")
        oracle.edited("Lap", mine, "Lap")
        oracle.found("Lap", seen, "here", taking=taking, gone={"L3"} - set(seen.values()))
        return oracle.content("Lap")

    def test_whole_or_a_fault(self) -> None:
        alike, other = {"data/a": "1", "data/disc.iso": "L4"}, {"data/a": "2", "data/disc.iso": "L4"}
        self.assertEqual(self.found(alike, {"data/a": "1"}), alike)
        self.assertEqual(self.found(other, {"data/a": "2"}), other)
        self.assertEqual(self.found(other, {"data/a": "1", "data/disc.iso": "L3"})["data/disc.iso"], "L3")
        for taking, seen in ((other, {"data/a": "1"}), (other, {"data/a": "2", "data/disc.iso": "L3"}), (other, {"data/disc.iso": "L3"})):
            with self.subTest(seen=seen), self.assertRaises(Fault):
                self.found(taking, seen)


if __name__ == "__main__":
    unittest.main()
