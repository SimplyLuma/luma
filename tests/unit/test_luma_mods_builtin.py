# SPDX-License-Identifier: Apache-2.0
"""Built-in Mod engine: declared layers, journal phases, rollback ordering."""

import json
import os
import pwd
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_mods import builtin_engine as engine

READ_JSON = engine._read_json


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

    def test_reinstall_refused_by_the_layer_guard_changes_nothing(self):
        os.unlink(self.manifest["layers"]["sysext"]["enable"])
        self.merged = set()
        bad = "/usr/share/mime: directory is 0:0 0700 here but 0:0 0755 in Luma"
        with mock.patch.object(engine, "LOCK", self.root / "state/lock"), \
                mock.patch.object(engine, "REQUEST", self.root / "state/request.json"), \
                mock.patch.object(engine, "booted_checksum", lambda: "abc"), \
                mock.patch.object(engine, "base_problems", lambda manifest, booted: [bad]), \
                mock.patch.object(engine, "drill_ready", lambda booted: self.fail("drill before the guard")):
            result = engine.transact("android", "reinstall")
        self.assertEqual(result["result"], "failed")
        self.assertIn("/usr/share/mime: directory is 0:0 0700", result["message"])
        self.assertIn("Nothing was changed", result["message"])
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.lexists(self.manifest["layers"]["sysext"]["enable"]))

    def test_layer_guard_reads_the_layer_against_the_booted_commit(self):
        from luma_mods import layer_guard
        top = Path(self.manifest["layers"]["sysext"]["path"])
        (top / "usr/share/mime").mkdir(parents=True)
        os.chmod(top / "usr/share/mime", 0o700)
        uid, gid = os.getuid(), os.getgid()
        base = layer_guard.ListingBase([layer_guard.Entry(path, "d", 0o755, uid, gid)
                                        for path in ("/usr", "/usr/bin", "/usr/share", "/usr/share/mime")])
        seen = []
        with mock.patch.object(layer_guard, "OstreeBase", lambda repo, ref: seen.append((repo, ref)) or base):
            problems = engine.base_problems(self.manifest, "abc")
        self.assertEqual(seen, [("/sysroot/ostree/repo", "abc")])
        self.assertTrue(any(p.startswith(f"/usr/share/mime: directory is {uid}:{gid} 0700") for p in problems))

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


class InterruptedDrill(unittest.TestCase):
    """The computer went off in the middle of the undo drill: its link is there, no journal says so."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.manifest = make_manifest(root, "luma-mod-drill")
        path = root / "drill.json"
        path.write_text(json.dumps(self.manifest))
        for name, value in (("DRILL_MANIFEST", path), ("JOURNAL", root / "transaction.json"),
                            ("DRILL_RECORD", root / "record.json")):
            patch = mock.patch.object(engine, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        engine.set_link(self.manifest, True)

    def test_the_next_start_takes_it_out(self):
        self.assertEqual(engine.recover_early(), "none")
        self.assertFalse(engine.enabled(self.manifest))

    def test_the_next_drill_takes_it_out(self):
        seen = []
        with mock.patch.object(engine, "refresh", lambda: seen.append(engine.enabled(self.manifest))), \
                mock.patch.object(engine, "merged_extensions", lambda: set()), \
                mock.patch.object(engine, "execute", lambda journal: journal.record.update(
                    result="rolled-back", error="forced failure at checking")):
            record = engine.drill("commit")
        self.assertEqual(seen, [False])
        self.assertFalse(record["before"]["enabled"])


class Homes(unittest.TestCase):
    def test_root_home_is_resolved_and_included(self):
        with tempfile.TemporaryDirectory() as directory:
            real = Path(directory) / "var/roothome"
            real.mkdir(parents=True)
            link = Path(directory) / "root"
            link.symlink_to("var/roothome")
            person = pwd.struct_passwd(("luma", "x", 1000, 1000, "", directory, "/bin/sh"))
            root = pwd.struct_passwd(("root", "x", 0, 0, "", str(link), "/bin/sh"))
            with mock.patch.object(engine.pwd, "getpwall", return_value=[root, person]), \
                    mock.patch.object(engine.pwd, "getpwuid", return_value=root):
                found = engine.homes()
            self.assertEqual([(entry.pw_uid, entry.pw_dir) for entry in found], [(0, os.path.realpath(real))])


class DeleteUserData(unittest.TestCase):
    def test_no_kept_tree_without_launchers_and_none_left_after_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / ".local/share/applications").mkdir(parents=True)
            (home / ".local/share/waydroid").mkdir()
            (home / ".local/share/luma/icons").mkdir(parents=True)
            me = pwd.getpwuid(os.getuid())
            user = pwd.struct_passwd((me.pw_name, "x", me.pw_uid, me.pw_gid, "", str(home), "/bin/sh"))
            manifest = {"user_launchers": ["waydroid.*.desktop"], "user_data": [".local/share/waydroid"]}
            with mock.patch.object(engine, "homes", lambda: [user]):
                self.assertEqual(engine.move_launchers(manifest, "android", park=True), [])
                self.assertFalse((home / engine.KEPT).exists())
                (home / engine.KEPT / "android/applications").mkdir(parents=True)
                engine.delete_user_data(manifest, "android")
            self.assertEqual(sorted(p.name for p in (home / ".local/share").iterdir()), ["applications", "luma"])
            self.assertEqual(sorted(p.name for p in (home / ".local/share/luma").iterdir()), ["icons"])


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


UNITS = ["/usr/lib/systemd/system/waydroid-container.service",
         "/usr/lib/systemd/system/multi-user.target.wants/luma-android-initialize.service",
         "/usr/lib/systemd/system/luma-android-initialize.service.d/20-luma-mod-data.conf",
         "/usr/lib/systemd/user/graphical-session.target.wants/luma-android.service",
         "/usr/lib/systemd/user/luma-android.service"]


class CacheLayer:
    """system_caches with its /run paths in a temporary directory and a
    build that 'regenerates' the files named in `files`."""
    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory()
        top = Path(self.directory.name)
        self.layer, self.record, self.files = top / "run/extensions/luma-mods-caches", top / "caches.json", []
        caches = engine.system_caches
        self.patches = [mock.patch.object(caches, "LAYER", self.layer), mock.patch.object(caches, "STAGE", top / "stage"),
                        mock.patch.object(caches, "RECORD", self.record), mock.patch.object(caches, "base_root", lambda: None),
                        mock.patch.object(caches, "build", self.build),
                        mock.patch.object(engine, "shipped_set", lambda: self.shipped),
                        mock.patch.object(engine, "unmerged_default_icon_themes", set)]
        self.shipped = False
        for patch in self.patches:
            patch.start()
        return self

    def build(self, root, base=None, stale=frozenset()):
        stage = engine.system_caches.STAGE
        stage.mkdir(parents=True)
        for path in self.files:
            (stage / path.lstrip("/")).parent.mkdir(parents=True, exist_ok=True)
            (stage / path.lstrip("/")).write_text("new")
        return {"files": list(self.files), "problems": [], "changed": {}}

    def __exit__(self, *exc):
        for patch in self.patches:
            patch.stop()
        self.directory.cleanup()


MIME_PACKAGE = """<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="application/x-luma-test"><comment>Luma test</comment><glob pattern="*.lumatest"/></mime-type>
</mime-info>
"""
SCHEMA = """<schemalist><schema id="org.projectluma.Test" path="/org/projectluma/test/">
<key name="on" type="b"><default>true</default></key></schema></schemalist>
"""


class Caches(unittest.TestCase):
    """system_caches.build against a fake merged view."""
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        top = Path(self.directory.name)
        self.root, self.stage, self.work = top / "root", top / "stage", top / "work"
        (self.root / "usr/lib").mkdir(parents=True)
        (self.root / "usr/lib/os-release").write_text('NAME="Luma"\nID=luma\nVERSION_ID=1\n')
        (self.root / "usr/share/mime").mkdir(parents=True)
        (self.root / "usr/share/mime/mime.cache").write_text("base")
        (self.root / "usr/share/mime/aliases").write_text("same")
        os.utime(self.root / "usr/share/mime", (0, 0))

    def fake(self, outputs):
        def family(root, work, base=None):
            found = {}
            for path, text in outputs.items():
                generated = work / path.lstrip("/").replace("/", "_")
                generated.write_text(text)
                found[path] = generated
            return found, []
        return mock.patch.object(engine.system_caches, "FAMILIES", (("mime", family),))

    def test_only_caches_that_differ_go_into_the_layer(self):
        with self.fake({"/usr/share/mime/mime.cache": "with kde5", "/usr/share/mime/aliases": "same",
                        "/usr/share/mime/application/x-kde.xml": "new type"}):
            record = engine.system_caches.build(self.root, self.stage, self.work)
        self.assertEqual(record["files"], ["/usr/share/mime/application/x-kde.xml", "/usr/share/mime/mime.cache"])
        self.assertEqual((self.stage / "usr/share/mime/mime.cache").read_text(), "with kde5")
        self.assertFalse((self.stage / "usr/share/mime/aliases").exists())
        # Directories keep the merged view's mode and time (GTK and fontconfig compare them).
        self.assertEqual((self.stage / "usr/share/mime").stat().st_mtime, 0)
        self.assertEqual((self.stage / "usr/share/mime").stat().st_mode & 0o7777, 0o755)
        self.assertEqual((self.stage / "usr/lib/extension-release.d/extension-release.luma-mods-caches").read_text(),
                         "ID=luma\nVERSION_ID=1\n")
        self.assertFalse(self.work.exists())

    def test_base_caches_mean_no_layer(self):
        with self.fake({"/usr/share/mime/mime.cache": "base"}):
            record = engine.system_caches.build(self.root, self.stage, self.work)
        self.assertEqual(record["files"], [])
        self.assertEqual(os.listdir(self.stage), [])

    def test_a_failing_generator_is_a_problem(self):
        failed = mock.Mock(returncode=1, stderr="bad schema", stdout="")
        (self.root / "usr/share/glib-2.0/schemas").mkdir(parents=True)
        with mock.patch.object(engine.system_caches, "_tool", lambda *args, **kwargs: failed):
            record = engine.system_caches.build(self.root, self.stage, self.work)
        self.assertIn("the GSettings schemas could not be rebuilt: bad schema", record["problems"])

    def test_icon_theme_with_the_base_names_is_left_alone(self):
        theme = self.root / "usr/share/icons/hicolor"
        (theme / "48x48/apps").mkdir(parents=True)
        (theme / "icon-theme.cache").write_text("base")
        base = Path(self.directory.name, "base")
        (base / "usr/share/icons/hicolor/48x48/apps").mkdir(parents=True)
        (base / "usr/share/icons/hicolor/icon-theme.cache").write_text("base")
        calls = []
        with mock.patch.object(engine.system_caches, "_tool", lambda *args, **kwargs: calls.append(args)):
            self.assertEqual(engine.system_caches.icons(self.root, self.work, base), ({}, []))
        self.assertEqual(calls, [])
        # A removed default Mod's icons are still listed in the base's cache: rebuilt.
        with mock.patch.object(engine.system_caches, "_tool", lambda *args, **kwargs: calls.append(args) or
                               mock.Mock(returncode=0)):
            found, _ = engine.system_caches.icons(self.root, self.work, base, frozenset({"hicolor"}))
        self.assertEqual(list(found), ["/usr/share/icons/hicolor/icon-theme.cache"])

    def test_icon_themes_of_unmerged_default_mods(self):
        manifest = {"name": "android", "default_enabled": True, "layers": {"sysext": {"files": [
            {"path": "/usr/share/icons/hicolor", "type": "directory"},
            {"path": "/usr/share/icons/hicolor/512x512/apps/waydroid.png", "type": "file"},
            {"path": "/usr/share/mime/packages/waydroid.xml", "type": "file"}]}}}
        kde = dict(manifest, name="kde", default_enabled=False)
        with mock.patch.object(engine, "names", lambda: ["android", "kde"]), \
                mock.patch.object(engine, "load", {"android": manifest, "kde": kde}.get):
            with mock.patch.object(engine, "merged_extensions", set):
                self.assertEqual(engine.unmerged_default_icon_themes(), {"hicolor"})
            with mock.patch.object(engine, "merged_extensions", lambda: {"android"}):
                self.assertEqual(engine.unmerged_default_icon_themes(), set())

    @unittest.skipUnless(shutil.which("update-mime-database") and shutil.which("glib-compile-schemas"),
                         "needs shared-mime-info and glib2")
    def test_real_generators(self):
        (self.root / "usr/share/mime/mime.cache").unlink()
        (self.root / "usr/share/mime/packages").mkdir()
        (self.root / "usr/share/mime/packages/luma-test.xml").write_text(MIME_PACKAGE)
        (self.root / "usr/share/glib-2.0/schemas").mkdir(parents=True)
        (self.root / "usr/share/glib-2.0/schemas/org.projectluma.Test.gschema.xml").write_text(SCHEMA)
        record = engine.system_caches.build(self.root, self.stage, self.work)
        self.assertEqual(record["problems"], [])
        for path in ("/usr/share/mime/mime.cache", "/usr/share/mime/application/x-luma-test.xml",
                     "/usr/share/glib-2.0/schemas/gschemas.compiled"):
            self.assertIn(path, record["files"])
            self.assertTrue((self.stage / path.lstrip("/")).is_file())
        self.assertFalse([path for path in record["files"] if "/packages/" in path])


class Commands:
    """A fake `run` that answers systemctl the way a live session would."""
    def __init__(self, active=(), loaded=(), users=("1000 luma no active",), stoppable=False, jobs=(), runtime=()):
        self.active, self.loaded, self.users, self.calls = set(active), set(loaded), list(users), []
        self.stoppable, self.jobs, self.runtime = stoppable, set(jobs), set(runtime)

    def __call__(self, *args, check=True, timeout=600):
        import subprocess
        self.calls.append(args)
        out, code = "", 0
        words = [arg for arg in args if not arg.startswith("--machine=") and arg != "--user"]
        # systemd 259 on a bare template: show and is-active stop there, rc 1, nothing about the units after it.
        template = next((place for place, word in enumerate(words) if "@." in word and "*" not in word), None)
        if template is not None and words[1:2] in (["is-active"], ["show"]):
            code, words = 1, words[:template]
        if words[1:2] == ["list-units"]:
            import fnmatch
            out = "\n".join(f"{unit} loaded active running {unit}" for unit in sorted(self.loaded | self.active)
                            if any(fnmatch.fnmatch(unit, pattern) for pattern in words[2:] if "*" in pattern))
        elif words[1:3] == ["is-active", "--quiet"]:
            code = 0 if set(words[3:]) & self.active else 3
        elif args[:2] == ("loginctl", "list-users"):
            out = "\n".join(self.users)
        elif words[1:2] == ["is-active"]:
            out = "\n".join("active" if unit in self.active else "inactive" for unit in words[2:])
        elif words[1:4] == ["show", "-P", "LoadState"]:
            out = "\n".join("loaded" if unit in self.loaded else "not-found" for unit in words[4:])
        elif words[1:4] == ["show", "-P", "FragmentPath"]:
            out = "\n".join(f"/run/user/1000/systemd/user/{unit}" if unit in self.runtime
                            else f"/usr/lib/systemd/user/{unit}" for unit in words[4:])
        elif words[1:2] == ["list-jobs"]:
            out = "\n".join(f"{number} {unit} start waiting" for number, unit in enumerate(sorted(self.jobs)))
        elif words[1:2] == ["stop"] and self.stoppable:
            self.active -= set(words[2:])
        return subprocess.CompletedProcess(args, code, out, "")

    def starts(self):
        return [args for args in self.calls if "start" in args]


class Merging(unittest.TestCase):
    """systemd-sysext merges nothing when one image does not open."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        (self.folder / "android.raw").write_text("good")
        (self.folder / "broken.raw").write_text("bad")
        self.merged = []
        patches = [mock.patch.object(engine, "EXTENSION_DIRS", (self.folder, self.folder / "missing")),
                   mock.patch.object(engine, "run", self.run_)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_(self, *args, check=True, timeout=600):
        images = sorted(self.folder.glob("*.raw"))
        if args[0] == "systemd-dissect":
            failed = Path(args[-1]).read_text() == "bad"
        else:
            failed = any(image.read_text() == "bad" for image in images)
            if not failed:
                self.merged = [image.stem for image in images]
        if failed and check:
            raise engine.EngineError("does not open")
        return mock.Mock(returncode=int(failed), stdout="[]")

    def names(self):
        return sorted(path.name for path in self.folder.iterdir())

    def test_a_bad_image_is_left_out_and_stays_enabled(self):
        engine._merge()
        self.assertEqual(self.merged, ["android"])
        self.assertEqual(self.names(), ["android.raw", "broken.raw"])

    def test_a_failure_that_is_no_image_s_fault_is_raised(self):
        (self.folder / "broken.raw").unlink()
        with mock.patch.object(engine, "run", lambda *args, check=True, timeout=600: mock.Mock(returncode=0)
                               if args[0] == "systemd-dissect" else self.fail_merge(check)), \
                self.assertRaises(engine.EngineError):
            engine._merge()
        self.assertEqual(self.names(), ["android.raw"])

    @staticmethod
    def fail_merge(check):
        if check:
            raise engine.EngineError("merge failed")
        return mock.Mock(returncode=1)

    def test_a_merge_cut_off_puts_the_image_back(self):
        os.rename(self.folder / "android.raw", self.folder / f"android.raw{engine.ASIDE}")
        engine._put_back()
        self.assertEqual(self.names(), ["android.raw", "broken.raw"])

    def test_boot_merges_again_only_when_nothing_was(self):
        with mock.patch.object(engine, "merged_extensions", lambda: set()):
            self.assertTrue(engine.nothing_merged())
        with mock.patch.object(engine, "merged_extensions", lambda: {"android"}):
            self.assertFalse(engine.nothing_merged())

    def test_images_are_never_read_past_the_page_cache(self):
        self.assertEqual(engine.ENV["SYSTEMD_LOOP_DIRECT_IO"], "0")


class Units(unittest.TestCase):
    def test_wanted_units_come_from_the_layer_wants(self):
        self.assertEqual(engine.wanted_units({"units": UNITS}),
                         {"system": [("multi-user.target", "luma-android-initialize.service")],
                          "user": [("graphical-session.target", "luma-android.service")]})

    def test_start_never_starts_a_target(self):
        fake = Commands(active={"multi-user.target", "graphical-session.target", "default.target"})
        with mock.patch.object(engine, "run", fake):
            engine.start_units({"units": UNITS})
        started = [arg for call in fake.starts() for arg in call]
        self.assertIn("luma-android-initialize.service", started)
        self.assertIn("luma-android.service", started)
        self.assertFalse([arg for arg in started if arg.endswith(".target")])

    def test_start_skips_units_of_inactive_targets(self):
        fake = Commands(active=set())
        with mock.patch.object(engine, "run", fake):
            engine.start_units({"units": UNITS})
        self.assertFalse([call for call in fake.starts() if "--no-block" in call])

    def test_user_manager_calls_hand_pid1_dev_null(self):
        with mock.patch.object(engine.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr=None)
            engine.run("systemctl", "--user", "--machine=luma@.host", "daemon-reload", check=False)
            self.assertEqual(run.call_args.kwargs["stderr"], engine.subprocess.DEVNULL)
            engine.run("systemctl", "daemon-reload", check=False)
            self.assertEqual(run.call_args.kwargs["stderr"], engine.subprocess.PIPE)

    def test_refresh_unmerges_before_merging(self):
        calls = []
        with CacheLayer() as caches, mock.patch.object(engine, "restart_polkit"), \
                mock.patch.object(engine, "run", lambda *args, **kwargs: calls.append(args)):
            caches.files = []
            engine.refresh()
            # The worker pools restart onto the new /usr (else an idle worker pins the old overlay's loop).
            self.assertEqual([call[1] for call in calls], ["unmerge", "merge", "try-restart"])
            self.assertEqual(calls[-1][2:], engine.WORKER_POOLS)
            self.assertFalse(caches.layer.exists())
            calls.clear()
            caches.files = ["/usr/share/mime/mime.cache"]
            engine.refresh()
            # The caches are built from the Mods' merge, then merged as one more layer.
            self.assertEqual([call[1] for call in calls], ["unmerge", "merge", "unmerge", "merge", "try-restart"])
            self.assertTrue((caches.layer / "usr/share/mime/mime.cache").is_file())
            self.assertEqual(engine.system_caches.problems(caches.record), [])

    def test_polkit_is_restarted_only_when_it_misses_a_mods_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            root, calls = Path(folder), []
            now, seen = root / "usr/share/polkit-1/actions", root / "proc/7/root/usr/share/polkit-1/actions"
            for actions in (now, seen):
                actions.mkdir(parents=True)
                (actions / "org.example.base.policy").touch()

            def run(*args, **_kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, "7\n" if "show" in args else "", "")

            with mock.patch.object(engine, "run", run):
                self.assertFalse(engine.restart_polkit(root, root / "proc"))
                (now / "org.kde.powerdevil.backlighthelper.policy").touch()
                self.assertTrue(engine.restart_polkit(root, root / "proc"))
            self.assertEqual([call for call in calls if "show" not in call],
                             [("systemctl", "try-restart", "polkit.service")])

    def test_the_shipped_set_keeps_the_base_caches(self):
        calls = []
        with CacheLayer() as caches, mock.patch.object(engine, "restart_polkit"), \
                mock.patch.object(engine, "run", lambda *args, **kwargs: calls.append(args)):
            caches.files = ["/usr/share/mime/mime.cache"]
            caches.layer.mkdir(parents=True)
            caches.shipped = True
            record = engine.refresh()
            # One merge, no build: the image composed its caches with exactly these Mods.
            self.assertEqual([call[1] for call in calls], ["unmerge", "merge", "try-restart"])
            self.assertFalse(caches.layer.exists())
            self.assertTrue(record["shipped"])
            calls.clear()
            self.assertEqual(engine.refresh(remerge=False)["files"], [])
            self.assertEqual(calls, [])

    def test_shipped_set_is_the_default_enabled_mods_from_their_images(self):
        with tempfile.TemporaryDirectory() as top:
            top = Path(top)
            builtin, etc = top / "builtin", top / "etc"
            builtin.mkdir(); etc.mkdir()
            image = top / "android.raw"
            image.write_bytes(b"")
            for name, default in (("android", True), ("drill", False)):
                (builtin / f"{name}.json").write_text(json.dumps({
                    "name": name, "default_enabled": default,
                    "layers": {"sysext": {"path": str(image), "enable": str(etc / f"{name}.raw")}}}))
            os.symlink(image, etc / "android.raw")
            # Every image offers desktops this computer has not downloaded: no manifest, no layer.
            merged = {"android"}
            with mock.patch.object(engine, "BUILTIN", builtin), \
                    mock.patch.object(engine.mod_refs, "offers", lambda: ["kde"]), \
                    mock.patch.object(engine, "merged_extensions", lambda: set(merged)):
                self.assertEqual(engine.names(), ["android", "drill", "kde"])
                self.assertTrue(engine.shipped_set())
                merged.clear()  # android removed: the base caches still carry it
                self.assertFalse(engine.shipped_set())
                merged.update({"android", "kde"})
                self.assertFalse(engine.shipped_set())
                merged.discard("kde")
                (etc / "android.raw").unlink()
                os.symlink(top / "other.raw", etc / "android.raw")
                self.assertFalse(engine.shipped_set())
                (etc / "android.raw").unlink()
                os.symlink(image, etc / "android.raw")
                self.assertTrue(engine.shipped_set())
                (builtin / "drill.json").write_text("{")  # an unreadable manifest of the image's own
                self.assertFalse(engine.shipped_set())

    def test_boot_merge_is_not_repeated_without_a_cache_layer(self):
        calls = []
        with CacheLayer() as caches, mock.patch.object(engine, "restart_polkit"), \
                mock.patch.object(engine, "run", lambda *args, **kwargs: calls.append(args)):
            caches.files = []
            engine.refresh(remerge=False)
            self.assertEqual(calls, [])

    def test_the_cache_layer_is_not_a_mod(self):
        status = json.dumps([{"hierarchy": "/usr", "extensions": ["android", "luma-mods-caches"]}])
        with mock.patch.object(engine, "run", lambda *args, **kwargs: mock.Mock(stdout=status)):
            self.assertEqual(engine.merged_extensions(), {"android"})
        self.assertFalse(engine.valid_name("luma-mods-caches"))

    def test_closing_users_are_not_asked(self):
        fake = Commands(users=["0 root no active", "1000 luma no closing", "1001 ada no online"])
        with mock.patch.object(engine, "run", fake):
            self.assertEqual(engine.user_managers(), ["root", "ada"])

    def test_stop_fails_while_a_user_unit_runs(self):
        fake = Commands(active={"luma-android.service"})
        with mock.patch.object(engine, "run", fake), self.assertRaises(engine.EngineError):
            engine.stop_units({"units": UNITS})

    def test_stop_unmounts_after_the_services(self):
        units = UNITS + ["/usr/lib/systemd/system/dev-binderfs.mount",
                         "/usr/lib/systemd/system/waydroid-container.service"]
        fake = Commands(active={"dev-binderfs.mount", "waydroid-container.service"}, stoppable=True)
        with mock.patch.object(engine, "run", fake):
            engine.stop_units({"units": units})
        stops = [call for call in fake.calls if "stop" in call and "--user" not in call]
        self.assertEqual(stops[-1], ("systemctl", "stop", "dev-binderfs.mount"))
        self.assertIn("waydroid-container.service", stops[0])
        self.assertNotIn("dev-binderfs.mount", stops[0])

    def test_stop_leaves_units_that_are_not_running(self):
        # hyprland-session.target: PropagatesStopTo=graphical-session.target, so a stop job on it, even
        # inactive, stops the session someone else is in.
        units = ["/usr/lib/systemd/user/hyprland-session.target", "/usr/lib/systemd/user/mako.service",
                 "/usr/lib/systemd/user/waybar.service", "/usr/lib/systemd/system/waydroid-container.service"]
        fake = Commands(active={"mako.service"}, stoppable=True, jobs={"waybar.service"})
        with mock.patch.object(engine, "run", fake):
            engine.stop_units({"units": units})
        stops = [call for call in fake.calls if "stop" in call]
        self.assertEqual(stops, [("systemctl", "--user", "--machine=luma@.host", "stop", "mako.service",
                                  "waybar.service")])

    def test_user_tmpfiles_run_in_the_user_manager(self):
        fake = Commands(active={"graphical-session.target"})
        with mock.patch.object(engine, "run", fake):
            engine.start_units({"units": UNITS})
        tmpfiles = [call for call in fake.calls if "systemd-tmpfiles" in call]
        self.assertEqual(tmpfiles[0][:3], ("systemd-run", "--user", "--machine=luma@.host"))
        self.assertFalse([call for call in fake.calls if "systemd-tmpfiles-setup.service" in call])

    def removal(self, units, **state):
        with tempfile.TemporaryDirectory() as directory:
            manifest = make_manifest(Path(directory))
            manifest["units"] = units
            with mock.patch.object(engine, "run", Commands(**state)), \
                    mock.patch.object(engine, "merged_extensions", lambda: set()), \
                    mock.patch.object(engine, "base_health", lambda: []), \
                    mock.patch.object(engine.system_caches, "problems", lambda: []), \
                    mock.patch.object(engine, "layer_processes", lambda manifest: []):
                return engine.removal_health(manifest, "android")

    def test_removal_asks_about_a_templates_instances(self):
        # The GNOME Mod ships luma-mod-gnome-shell@.service, which systemctl refuses to show.
        for scope, suffix in (("user", " (luma)"), ("system", "")):
            units = [f"/usr/lib/systemd/{scope}/luma-mod-gnome-shell@.service",
                     f"/usr/lib/systemd/{scope}/zz-after.service"]
            with self.subTest(scope=scope):
                self.assertEqual(self.removal(units), [])
                self.assertEqual(self.removal(units[:1]), [])
                self.assertEqual(self.removal(units, loaded={"luma-mod-gnome-shell@wayland.service"}),
                                 [f"units still loaded: luma-mod-gnome-shell@wayland.service{suffix}"])
                self.assertEqual(self.removal(units, loaded={"zz-after.service"}),
                                 [f"units still loaded: zz-after.service{suffix}"])

    def test_removal_leaves_luma_holds_own_unit_of_the_same_name(self):
        units = ["/usr/lib/systemd/user/hyprland-session.target", "/usr/lib/systemd/user/mako.service"]
        both = {"hyprland-session.target", "mako.service"}
        self.assertEqual(self.removal(units, loaded=both, runtime={"hyprland-session.target"}),
                         ["units still loaded: mako.service (luma)"])
        self.assertEqual(self.removal(units, loaded={"hyprland-session.target"}),
                         ["units still loaded: hyprland-session.target (luma)"])

    def silent_manager(self, there_for: int, answers_after: int = 99):
        """removal_health with luma's manager silent: listed THERE_FOR times, answering after ANSWERS_AFTER asks."""
        asked, listed = [], []

        def users():
            listed.append(1)
            return ["luma"] if len(listed) <= there_for else []

        real = Commands()

        def run(*command, **options):
            if "--user" in command and "LoadState" in command:
                asked.append(1)
                if len(asked) <= answers_after:
                    return subprocess.CompletedProcess(command, 1, "", "Unknown user")
            return real(*command, **options)

        with tempfile.TemporaryDirectory() as directory:
            manifest = make_manifest(Path(directory))
            manifest["units"] = ["/usr/lib/systemd/user/mako.service"]
            with mock.patch.object(engine, "run", run), \
                    mock.patch.object(engine, "user_managers", users), \
                    mock.patch.object(engine.time, "sleep", lambda seconds: None), \
                    mock.patch.object(engine, "merged_extensions", lambda: set()), \
                    mock.patch.object(engine, "base_health", lambda: []), \
                    mock.patch.object(engine.system_caches, "problems", lambda: []), \
                    mock.patch.object(engine, "layer_processes", lambda manifest: []):
                return engine.removal_health(manifest, "android")

    def test_removal_expects_no_answer_from_a_login_screen_that_just_left(self):
        self.assertEqual(self.silent_manager(there_for=1), [])
        self.assertEqual(self.silent_manager(there_for=3), [])
        self.assertEqual(self.silent_manager(there_for=99, answers_after=2), [])
        self.assertEqual(self.silent_manager(there_for=99),
                         ["units still loaded: the service manager of luma did not answer"])

    def test_stop_ends_a_templates_instances_and_the_units_listed_after_it(self):
        units = ["/usr/lib/systemd/user/luma-mod-gnome-shell@.service", "/usr/lib/systemd/user/zz-after.service"]
        fake = Commands(active={"luma-mod-gnome-shell@wayland.service", "zz-after.service"}, stoppable=True)
        with mock.patch.object(engine, "run", fake):
            self.assertEqual(engine.active_units({"units": units})["user"]["luma"],
                             ["zz-after.service", "luma-mod-gnome-shell@wayland.service"])
            engine.stop_units({"units": units})
        self.assertEqual(fake.active, set())
        stuck = Commands(active={"luma-mod-gnome-shell@wayland.service"})
        with mock.patch.object(engine, "run", stuck), self.assertRaises(engine.EngineError):
            engine.stop_units({"units": units})

    def test_removal_finds_a_user_unit_still_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = make_manifest(Path(directory))
            manifest["units"] = UNITS
            fake = Commands(loaded={"luma-android.service"})
            with mock.patch.object(engine, "run", fake), \
                    mock.patch.object(engine, "merged_extensions", lambda: set()), \
                    mock.patch.object(engine, "base_health", lambda: []), \
                    mock.patch.object(engine, "layer_processes", lambda manifest: []):
                problems = engine.removal_health(manifest, "android")
            self.assertEqual(problems, ["units still loaded: luma-android.service (luma)"])



def desktop_manifest(name: str = "kde-plasma") -> dict:
    return {"schema": "org.projectluma.builtin-mod-manifest/v1", "id": f"org.projectluma.mod.{name}", "name": name,
            "kind": "desktop", "title": "KDE Plasma", "summary": "KDE's desktop.",
            "layers": {"sysext": {**engine.delivered_layer(name), "sha256": "a" * 64, "size": 254_000_000,
                                  "files": [{"path": "/usr", "type": "directory", "mode": "0755"}]}},
            "units": [], "dbus_names": [], "user_data": [], "user_launchers": [], "data": [],
            "desktop": {"sessions": ["/usr/share/wayland-sessions/plasma.desktop"], "desktop_names": ["KDE"]}}


class DesktopMods(unittest.TestCase):
    """Desktop Mods delivered to /var/lib/luma/mods/available: switched on and off by the same engine."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.builtin, self.delivered = root / "builtin", root / "available"
        self.builtin.mkdir()
        self.delivered.mkdir()
        for patch in (mock.patch.object(engine, "BUILTIN", self.builtin),
                      mock.patch.object(engine, "DELIVERED", self.delivered),
                      # Records are root-owned on a system; the tests run as a person.
                      mock.patch.object(engine, "_read_json", lambda path, limit=1 << 20: json.loads(
                          Path(path).read_text()) if Path(path).is_file() else None)):
            patch.start()
            self.addCleanup(patch.stop)

    def deliver(self, manifest: dict) -> None:
        name = manifest["name"]
        (self.delivered / f"{name}.json").write_text(json.dumps(manifest))
        (self.delivered / f"{name}.raw").write_bytes(b"image")

    def test_a_delivered_desktop_is_a_mod_beside_the_shipped_ones(self):
        (self.builtin / "android.json").write_text(json.dumps(make_manifest(Path(self.directory.name))))
        self.deliver(desktop_manifest())
        (self.delivered / "stray.json").write_text("{}")  # no image beside it: not a Mod
        self.assertEqual(engine.names(), ["android", "kde-plasma"])
        manifest = engine.load("kde-plasma")
        self.assertTrue(engine.is_desktop(manifest))
        self.assertEqual(engine.code_bytes(manifest), 254_000_000)

    def test_a_delivered_record_may_point_only_at_its_own_image(self):
        for change in ({"kind": "compatibility"}, {"data": [{"name": "images"}]}, {"default_enabled": True},
                       {"layers": {"sysext": {**desktop_manifest()["layers"]["sysext"], "path": "/usr/bin/x.raw"}}},
                       {"layers": {"sysext": {**desktop_manifest()["layers"]["sysext"], "enable": "/etc/x"}}},
                       {"layers": {"sysext": {**desktop_manifest()["layers"]["sysext"], "sha256": ""}}}):
            with self.subTest(change=change):
                self.deliver({**desktop_manifest(), **change})
                with self.assertRaises(engine.EngineError):
                    engine.load("kde-plasma")

    @unittest.skipIf(os.getuid() == 0, "a record written by a person")
    def test_a_record_a_person_could_write_is_refused(self):
        path = self.delivered / "kde-plasma.json"
        path.write_text(json.dumps(desktop_manifest()))
        with self.assertRaises(engine.EngineError):
            READ_JSON(path, engine.MANIFEST_LIMIT)

    def test_desktops_and_built_in_mods_are_listed_apart(self):
        (self.builtin / "android.json").write_text(json.dumps(make_manifest(Path(self.directory.name))))
        self.deliver(desktop_manifest())
        with mock.patch.object(engine, "describe", lambda name: {"name": name}):
            self.assertEqual([mod["name"] for mod in engine.listing()["mods"]], ["android"])
            desktops = engine.listing(desktops=True)
        self.assertEqual(desktops["schema"], engine.DESKTOPS_SCHEMA)
        self.assertEqual([mod["name"] for mod in desktops["mods"]], ["kde-plasma"])

    def test_off_leaves_what_another_merged_desktop_ships_too(self):
        shared = {"path": "/usr/bin/env", "type": "file", "mode": "0755"}
        for name in ("kde-plasma", "cosmic"):
            manifest = desktop_manifest(name)
            manifest["layers"]["sysext"]["files"].append(shared)
            self.deliver(manifest)
        for merged, expected in (({"cosmic"}, []),
                                 (set(), ["/usr/bin/env is still on the system", "still running: 42:/usr/bin/env"])):
            with self.subTest(merged=merged), \
                    mock.patch.object(engine, "merged_extensions", lambda: set(merged)), \
                    mock.patch.object(engine, "user_managers", lambda: []), \
                    mock.patch.object(engine, "layer_processes", lambda manifest: ["42:/usr/bin/env"]), \
                    mock.patch.object(engine.system_caches, "problems", lambda: []), \
                    mock.patch.object(engine, "base_health", lambda: []):
                self.assertEqual(engine.removal_health(engine.load("kde-plasma"), "kde-plasma"), expected)

    def test_off_leaves_units_and_services_another_merged_desktop_ships_too(self):
        # Plasma Mobile and KDE Plasma ship the same plasma-*.service and D-Bus activation files: turning one
        # off while the other is merged leaves them loaded and activatable from the other layer.
        unit, own = "/usr/lib/systemd/user/plasma-kwin_wayland.service", "/usr/lib/systemd/user/fbd-alert-slider.service"
        service = "/usr/share/dbus-1/services/org.kde.KSplash.service"
        for name in ("kde-plasma", "plasma-mobile"):
            manifest = desktop_manifest(name)
            paths = [unit, service] + ([own] if name == "plasma-mobile" else [])
            manifest["layers"]["sysext"]["files"] += [{"path": path, "type": "file", "mode": "0644"} for path in paths]
            manifest["units"] = [path for path in paths if path.startswith("/usr/lib/systemd/")]
            manifest["dbus_names"] = ["org.kde.KSplash"]
            self.deliver(manifest)
        busctl = '[{"name": "org.kde.KSplash"}]'
        loaded = {"plasma-kwin_wayland.service", "fbd-alert-slider.service"}
        for merged, expected in (({"kde-plasma"}, ["units still loaded: fbd-alert-slider.service (luma)"]),
                                 (set(), ["units still loaded: plasma-kwin_wayland.service (luma), "
                                          "fbd-alert-slider.service (luma)",
                                          "D-Bus names still activatable: org.kde.KSplash"])):
            fake = Commands(loaded=loaded)

            def run(*args, check=True, timeout=600, fake=fake):
                if args[:1] == ("busctl",) and "--activatable" in args:
                    import subprocess
                    return subprocess.CompletedProcess(args, 0, busctl, "")
                return fake(*args, check=check, timeout=timeout)
            with self.subTest(merged=merged), mock.patch.object(engine, "run", run), \
                    mock.patch.object(engine, "merged_extensions", lambda: set(merged)), \
                    mock.patch.object(engine, "layer_processes", lambda manifest: []), \
                    mock.patch.object(engine.os.path, "lexists", lambda path: False), \
                    mock.patch.object(engine.system_caches, "problems", lambda: []), \
                    mock.patch.object(engine, "base_health", lambda: []):
                self.assertEqual(engine.removal_health(engine.load("plasma-mobile"), "plasma-mobile"), expected)

    def test_steps_name_the_desktop_and_android_keeps_its_words(self):
        self.assertEqual(engine.steps(desktop_manifest(), "reinstall")[2], "Turning KDE Plasma on")
        self.assertEqual(engine.steps(desktop_manifest(), "remove")[2], "Turning KDE Plasma off")
        android = {"title": "Android on Luma", "kind": "compatibility"}
        self.assertEqual(engine.steps(android, "remove"),
                         ["Checking that Luma can undo this", "Stopping Android", "Removing Android from the system",
                          "Checking the system", "Freeing space"])
        self.assertEqual(engine.steps(android, "reinstall")[3], "Starting Android services")
        self.assertEqual(engine._plain("remove", engine.EngineError("it is busy"), desktop_manifest()),
                         "KDE Plasma could not be turned off: it is busy.")
        self.assertEqual(engine._plain("reinstall", engine.EngineError(
            "Luma found a problem after the change: 20-luma-shell-responsive.sh: no answer"), desktop_manifest()),
            "KDE Plasma could not be turned on: Luma found a problem after the change.")
        self.assertEqual(engine._plain("remove", engine.EngineError("x")),
                         "Android on Luma could not be uninstalled: x.")

    def test_a_desktop_in_use_is_not_turned_off(self):
        self.deliver(desktop_manifest())
        Path(self.directory.name, "etc/extensions").mkdir(parents=True)
        with mock.patch.object(engine, "STATE", Path(self.directory.name) / "state"), \
                mock.patch.object(engine, "JOURNAL", Path(self.directory.name) / "state/transaction.json"), \
                mock.patch.object(engine, "LOCK", Path(self.directory.name) / "state/lock"), \
                mock.patch.object(engine, "REQUEST", Path(self.directory.name) / "state/request.json"), \
                mock.patch.object(engine, "enabled", lambda manifest: True), \
                mock.patch.object(engine, "desktop_sessions", lambda manifest: ["4"]), \
                mock.patch.object(engine, "execute") as execute:
            record = engine.transact("kde-plasma", "remove")
        execute.assert_not_called()
        self.assertEqual(record["result"], "failed")
        self.assertEqual(record["message"], "KDE Plasma could not be turned off: someone is using it right now. "
                                            "Sign out of KDE Plasma first. Nothing was changed.")
        self.assertEqual(record["steps"][1], "Stopping what KDE Plasma left running")

    @unittest.skipUnless(Path("/proc/self/environ").is_file(), "needs /proc")
    def test_a_session_is_known_by_its_processes_environment(self):
        import subprocess
        child = subprocess.Popen(["sleep", "30"], env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                                       "XDG_SESSION_DESKTOP": "plasma", "XDG_CURRENT_DESKTOP": "KDE"})
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        procs = Path(self.directory.name, "cgroup.procs")
        procs.write_text(f"{child.pid}\n")
        import time
        deadline = time.monotonic() + 5
        # Popen may return before the child's exec (posix_spawn): its environment is the new one after.
        while engine.session_desktops(procs) != ({"plasma"}, {"kde"}) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(engine.session_desktops(procs), ({"plasma"}, {"kde"}))
        self.assertEqual(engine.desktop_keys(desktop_manifest(), set()), ({"plasma"}, {"kde"}))

    def test_a_mod_session_is_known_by_its_session_file_name(self):
        def mod(name, session, names):
            manifest = desktop_manifest(name)
            manifest["desktop"] = {"sessions": [f"/usr/share/wayland-sessions/{session}.desktop"],
                                   "desktop_names": names}
            return engine.desktop_keys(manifest, {"gnome", "gnome-greeter", "gnome-initial-setup"})
        gnome, kde, mobile = mod("gnome", "luma-gnome", ["GNOME"]), mod("kde-plasma", "plasma", ["KDE"]), \
            mod("plasma-mobile", "plasma-mobile", ["KDE"])
        others = {"cosmic": mod("cosmic", "cosmic", ["COSMIC"]), "hyprland": mod("hyprland", "hyprland", ["Hyprland"]),
                  "cinnamon": mod("cinnamon", "cinnamon-wayland", ["X-Cinnamon"])}
        self.assertEqual(gnome, ({"luma-gnome"}, set()))
        prairie = ({"gnome"}, {"gnome"})
        self.assertFalse(engine.is_mod_session(*prairie, *gnome))
        self.assertFalse(engine.is_mod_session(set(), {"gnome"}, *gnome))
        self.assertTrue(engine.is_mod_session({"luma-gnome"}, {"gnome"}, *gnome))
        self.assertTrue(engine.is_mod_session({"plasma"}, {"kde"}, *kde))
        self.assertFalse(engine.is_mod_session({"plasma"}, {"kde"}, *mobile))
        self.assertTrue(engine.is_mod_session({"plasma-mobile"}, {"kde"}, *mobile))
        self.assertFalse(engine.is_mod_session({"plasma-mobile"}, {"kde"}, *kde))
        self.assertTrue(engine.is_mod_session(set(), {"kde"}, *kde))  # no XDG_SESSION_DESKTOP: DesktopNames
        for name, session, current in (("cosmic", "cosmic", "cosmic"), ("hyprland", "hyprland", "hyprland"),
                                       ("cinnamon", "cinnamon-wayland", "x-cinnamon")):
            with self.subTest(mod=name):
                self.assertTrue(engine.is_mod_session({session}, {current}, *others[name]))
                self.assertTrue(engine.is_mod_session(set(), {current}, *others[name]))
                self.assertFalse(engine.is_mod_session(*prairie, *others[name]))

    def test_the_os_session_files_name_no_mod(self):
        root = Path(self.directory.name, "sessions")
        (root / "greeter").mkdir(parents=True)
        (root / "gnome.desktop").write_text("[Desktop Entry]\nName=Prairie\nDesktopNames=GNOME\n")
        (root / "greeter/gnome-greeter.desktop").write_text("[Desktop Entry]\nDesktopNames=GNOME-Greeter:GNOME\n")
        (root / "luma-gnome.desktop").write_text("[Desktop Entry]\nDesktopNames=GNOME;Luma-GNOME;\n")
        manifest = desktop_manifest("gnome")
        manifest["desktop"] = {"sessions": [str(root / "luma-gnome.desktop")], "desktop_names": ["GNOME", "Luma-GNOME"]}
        self.deliver(manifest)
        with mock.patch.object(engine, "SESSION_DIRS", (root, root / "greeter")):
            self.assertEqual(engine.base_desktop_names(), {"gnome", "gnome-greeter"})
            self.assertEqual(engine.desktop_keys(engine.load("gnome")), ({"luma-gnome"}, {"luma-gnome"}))
            self.assertEqual(engine.distinct_desktop_names(engine.load("gnome")), ["Luma-GNOME"])

    def test_sessions_are_read_from_logind_and_their_scopes(self):
        cgroup = Path(self.directory.name, "cgroup")
        for session in ("3", "4", "5"):
            scope = cgroup / "user.slice/user-1000.slice" / f"session-{session}.scope"
            scope.mkdir(parents=True)
            (scope / "cgroup.procs").write_text(session)
        shown = "\n\n".join(
            f"Id={session}\nUser=1000\nScope=session-{session}.scope\nClass={klass}\nType={kind}\nState={state}"
            for session, klass, kind, state in (("3", "user", "wayland", "active"), ("4", "user", "tty", "active"),
                                                ("5", "user", "wayland", "closing")))

        def fake_run(*args, check=True, timeout=600):
            out = "3 1000 luma\n4 1000 luma\n5 1000 luma\n" if args[1] == "list-sessions" else shown
            return mock.Mock(stdout=out, returncode=0)

        with mock.patch.object(engine, "CGROUP", cgroup), mock.patch.object(engine, "run", fake_run), \
                mock.patch.object(engine, "base_desktop_names", lambda: {"gnome"}), \
                mock.patch.object(engine, "session_desktops",
                                  lambda procs: ({"plasma"}, {"kde"}) if procs.read_text() in {"3", "4", "5"}
                                  else (set(), set())):
            self.assertEqual(engine.desktop_sessions(desktop_manifest()), ["3"])
            self.assertEqual(engine.desktop_sessions({"kind": "compatibility"}), [])

    def test_turning_off_forgets_it_as_anyones_saved_session(self):
        calls = []

        def fake_run(*args, check=True, timeout=600):
            calls.append(args)
            if "FindUserById" in args:
                return mock.Mock(stdout='{"type":"o","data":["/org/freedesktop/Accounts/User1000"]}')
            if "get-property" in args:
                return mock.Mock(stdout='{"type":"s","data":"plasma"}' if args[-1] == "Session"
                                 else '{"type":"s","data":""}')
            return mock.Mock(stdout="")

        person = pwd.struct_passwd(("luma", "x", 1000, 1000, "", "/home/luma", "/bin/bash"))
        with mock.patch.object(engine, "run", fake_run), mock.patch.object(engine, "homes", lambda: [person]):
            self.assertEqual(engine.forget_sessions(desktop_manifest()), ["luma:plasma"])
        self.assertIn(("busctl", "call", "org.freedesktop.Accounts", "/org/freedesktop/Accounts/User1000",
                       "org.freedesktop.Accounts.User", "SetSession", "s", ""), calls)
        self.assertFalse(any("SetXSession" in call for call in calls))

    def test_stop_includes_units_the_bus_made_for_the_mods_services(self):
        manifest = {**desktop_manifest(), "dbus_names": ["org.kde.kded6", "bad name"]}
        calls = []

        def fake_run(*args, check=True, timeout=600):
            calls.append(args)
            if "list-units" in args:
                return mock.Mock(stdout="dbus-:1.5-org.kde.kded6@0.service loaded active running x\n")
            return mock.Mock(stdout="", returncode=1)

        with mock.patch.object(engine, "run", fake_run), mock.patch.object(engine, "user_managers", lambda: []):
            engine.stop_units(manifest)
        listed = next(call for call in calls if "list-units" in call)
        self.assertEqual(listed[-2:], ("dbus-*-org.kde.kded6@*.service", "dbus-*-org.kde.kded6.service"))
        self.assertIn(("systemctl", "stop", "dbus-:1.5-org.kde.kded6@0.service"), calls)


class LoopDevicesHidden(unittest.TestCase):
    """90-luma-mods-loop.rules: a Mod layer's loop device is never a volume."""

    def test_mod_stores_match_and_nothing_else(self):
        import fnmatch
        import re
        rules = Path(engine.__file__).resolve().parent.parent / "data" / "90-luma-mods-loop.rules"
        text = rules.read_text()
        match = re.search(r'^ATTRS\{loop/backing_file\}=="([^"]+)", ENV\{UDISKS_IGNORE\}="1"$', text, re.M)
        self.assertIsNotNone(match, text)
        self.assertIn('KERNEL!="loop*", GOTO="luma_mods_loop_end"', text)
        patterns = match.group(1).split("|")

        def hidden(path):
            return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)

        # As the kernel reports them: full paths, or relative to the mount
        # systemd-sysext's namespace saw (/var/lib/... as /lib/...).
        for path in ("/usr/lib/luma/mods/available/android.raw", "/var/lib/luma/mods/available/cosmic.raw",
                     "/lib/luma/mods/available/cosmic.raw", "/var/lib/luma/mods/artifacts/sha256/ab/abcdef.raw"):
            self.assertTrue(hidden(path), path)
        for path in ("/home/luma/Downloads/disk.img", "/var/lib/libvirt/images/vm.img",
                     "/run/media/luma/stick/luma.iso"):
            self.assertFalse(hidden(path), path)


class OsCommitTest(unittest.TestCase):
    def status(self, *deployments):
        return mock.patch.object(engine, "run", lambda *args, **kw: mock.Mock(stdout=json.dumps({"deployments": list(deployments)})))

    def test_a_layered_deployment_names_its_base_commit(self):
        with self.status({"booted": False, "checksum": "old"},
                         {"booted": True, "checksum": "local", "base-checksum": "published"}):
            self.assertEqual(engine.os_commit(), "published")
            self.assertEqual(engine.booted_checksum(), "local")

    def test_a_plain_deployment_is_its_own_commit(self):
        with self.status({"booted": True, "checksum": "published"}):
            self.assertEqual(engine.os_commit(), "published")


if __name__ == "__main__":
    unittest.main()

