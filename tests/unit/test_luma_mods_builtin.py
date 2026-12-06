# SPDX-License-Identifier: Apache-2.0
"""Built-in Mod engine: declared layers, journal phases, rollback ordering."""

import json
import os
import pwd
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_mods import builtin_engine as engine


def make_manifest(root: Path, name: str = "android") -> dict:
    top = root / "available" / name
    (top / "usr/bin").mkdir(parents=True)
    (top / "usr/bin/tool").write_text("x")
    files = [{"path": "/usr", "type": "directory"}, {"path": "/usr/bin", "type": "directory"},
             {"path": "/usr/bin/tool", "type": "file", "mode": "0755", "size": 1}]
    return {"name": name, "title": "Android on Luma", "kind": "compatibility",
            "layers": {"sysext": {"path": str(top), "enable": str(root / "etc/extensions" / name), "files": files}},
            "data": [{"name": "images", "checkout": str(root / "images"),
                      "files": [{"name": "system.img", "size": 2000}]}],
            "units": [], "dbus_names": [], "state_directories": [], "user_data": [],
            "user_launchers": ["waydroid.*.desktop"]}


class Declared(unittest.TestCase):
    def test_layer_with_undeclared_file_is_found(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = make_manifest(Path(directory))
            self.assertEqual(engine.undeclared_files(manifest), [])
            Path(manifest["layers"]["sysext"]["path"], "usr/bin/extra").write_text("y")
            self.assertEqual(engine.undeclared_files(manifest), ["/usr/bin/extra"])

    def test_image_layer_must_match_its_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory, "android.raw")
            image.write_bytes(b"image")
            manifest = {"layers": {"sysext": {"path": str(image), "sha256": engine._sha256(image)}}}
            self.assertEqual(engine.undeclared_files(manifest), [])
            image.write_bytes(b"other")
            self.assertEqual(engine.undeclared_files(manifest), [f"{image} is not the image its manifest lists"])

    def test_names_refuse_paths(self):
        for bad in ("", "../x", "a/b", "-x", "A"):
            self.assertFalse(engine.valid_name(bad))
        self.assertTrue(engine.valid_name("android"))


class Transactions(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.manifest = make_manifest(self.root)
        self.merged = {"android"}
        Path(self.manifest["layers"]["sysext"]["enable"]).parent.mkdir(parents=True)
        os.symlink(self.manifest["layers"]["sysext"]["path"], self.manifest["layers"]["sysext"]["enable"])
        self.calls = []
        patches = [
            mock.patch.object(engine, "STATE", self.root / "state"),
            mock.patch.object(engine, "JOURNAL", self.root / "state/transaction.json"),
            mock.patch.object(engine, "load", lambda name: self.manifest),
            mock.patch.object(engine, "merged_extensions", lambda: set(self.merged)),
            mock.patch.object(engine, "refresh", self.refresh),
            mock.patch.object(engine, "reload_managers", lambda: self.calls.append("reload")),
            mock.patch.object(engine, "stop_units", lambda manifest: self.calls.append("stop")),
            mock.patch.object(engine, "start_units", lambda manifest, active=None: self.calls.append("start")),
            mock.patch.object(engine, "move_launchers", lambda manifest, name, park: self.calls.append(
                "park" if park else "unpark") or ["luma:waydroid.a.desktop"]),
            mock.patch.object(engine, "data_tool", lambda *args, **kw: self.calls.append(" ".join(args))),
            mock.patch.object(engine, "base_health", lambda: []),
            mock.patch.object(engine, "activatable", lambda user: set()),
            mock.patch.object(engine, "layer_processes", lambda manifest: []),
            mock.patch.object(engine, "user_managers", lambda: []),
            mock.patch.object(engine, "delete_user_data", lambda manifest, name: self.calls.append("delete-user")),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.directory.cleanup)

    def refresh(self):
        self.calls.append("refresh")
        self.merged = {"android"} if os.path.lexists(self.manifest["layers"]["sysext"]["enable"]) else set()

    def journal(self, action, delete_data=False):
        record = engine.new_record("android", action, delete_data)
        record["snapshot"] = {"enabled": action == "remove", "merged": sorted(self.merged),
                              "units": {}, "data_refs": {"luma-mod/android/images": "abc" if action == "remove" else ""}}
        return engine.Journal(record)

    def test_remove_commits_then_frees_data(self):
        with mock.patch.object(engine, "removal_health", lambda manifest, name: []):
            result = engine.execute(self.journal("remove"))
        self.assertEqual(result["result"], "done")
        self.assertEqual(self.calls[:5], ["stop", "park", "refresh", "reload", "drop-data android"])
        self.assertNotIn("delete-user", self.calls)
        self.assertFalse(os.path.lexists(self.manifest["layers"]["sysext"]["enable"]))

    def test_delete_data_only_after_commit(self):
        with mock.patch.object(engine, "removal_health", lambda manifest, name: []):
            engine.execute(self.journal("remove", delete_data=True))
        self.assertIn("drop-data android --delete-data", self.calls)
        self.assertEqual(self.calls[-1], "delete-user")

    def test_failed_health_rolls_back_whole_state(self):
        with mock.patch.object(engine, "removal_health", lambda manifest, name: ["shell not responding"]):
            result = engine.execute(self.journal("remove", delete_data=True))
        self.assertEqual(result["result"], "rolled-back")
        self.assertTrue(os.path.lexists(self.manifest["layers"]["sysext"]["enable"]))
        self.assertEqual(self.merged, {"android"})
        self.assertIn("unpark", self.calls)
        self.assertFalse(any("drop-data" in call for call in self.calls))
        self.assertIn("Nothing was changed", result["message"])

    def test_injected_failure_mid_remove_rolls_back(self):
        with mock.patch.dict(os.environ, {"LUMA_MOD_INJECT": "android:unmerging"}):
            result = engine.execute(self.journal("remove"))
        self.assertEqual(result["result"], "rolled-back")
        self.assertEqual(self.merged, {"android"})

    def test_reinstall_failure_drops_only_fresh_data(self):
        os.unlink(self.manifest["layers"]["sysext"]["enable"])
        self.merged = set()
        with mock.patch.object(engine, "install_health", lambda manifest, name: ["data not ready"]):
            result = engine.execute(self.journal("reinstall"))
        self.assertEqual(result["result"], "rolled-back")
        self.assertFalse(os.path.lexists(self.manifest["layers"]["sysext"]["enable"]))
        self.assertEqual(self.merged, set())
        self.assertEqual(self.calls[0], "ensure android")
        self.assertIn("drop-data android", self.calls)

    def test_recover_rolls_back_before_commit_and_finishes_after(self):
        journal = self.journal("remove")
        journal.record["phase"] = "unmerging"
        os.unlink(self.manifest["layers"]["sysext"]["enable"])
        self.merged = set()
        engine._write_json(engine.JOURNAL, journal.record) if os.getuid() == 0 else None
        with mock.patch.object(engine, "read_journal", lambda: journal.record):
            self.assertEqual(engine.recover(), "rolled-back")
        self.assertEqual(self.merged, {"android"})
        journal = self.journal("remove")
        journal.record["phase"] = "committed"
        with mock.patch.object(engine, "read_journal", lambda: journal.record):
            self.assertEqual(engine.recover(), "finished")
        self.assertEqual(journal.record["result"], "done")


class Launchers(unittest.TestCase):
    def test_park_and_restore_launchers(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            applications = home / ".local/share/applications"
            applications.mkdir(parents=True)
            (applications / "waydroid.com.example.desktop").write_text("[Desktop Entry]\n")
            (applications / "org.other.desktop").write_text("[Desktop Entry]\n")
            me = pwd.getpwuid(os.getuid())
            user = pwd.struct_passwd((me.pw_name, "x", me.pw_uid, me.pw_gid, "", str(home), "/bin/sh"))
            manifest = {"user_launchers": ["waydroid.*.desktop"]}
            with mock.patch.object(engine, "homes", lambda: [user]):
                self.assertEqual(engine.move_launchers(manifest, "android", park=True),
                                 [f"{me.pw_name}:waydroid.com.example.desktop"])
                self.assertEqual(sorted(os.listdir(applications)), ["org.other.desktop"])
                engine.move_launchers(manifest, "android", park=False)
            self.assertEqual(sorted(os.listdir(applications)),
                             ["org.other.desktop", "waydroid.com.example.desktop"])


if __name__ == "__main__":
    unittest.main()
