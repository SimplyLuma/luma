# SPDX-License-Identifier: Apache-2.0
"""A Flatpak that declares Luma's own folders reaches neither the permission
backups nor the records of running applications (flatpak_guard,
permission_views)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import flatpak_guard, permission_views

LINUX = sys.platform.startswith("linux")
APP = "org.projectluma.Installed.deb-player-0123456789ab"


class Session:
    """A home folder and a runtime directory of their own, as the environment."""

    def __init__(self, *folders):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name).resolve()
        self.home, self.runtime = root / "home", root / "run"
        self.home.mkdir()
        self.runtime.mkdir(mode=0o700)
        for name in folders:
            (self.home / name).mkdir()
        self.patch = mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.runtime),
                                                  "XDG_DATA_HOME": "", "XDG_CONFIG_HOME": ""})

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *_):
        self.patch.stop()
        self.directory.cleanup()


class GlobalOverride(unittest.TestCase):
    def test_every_spelling_of_every_guarded_place(self):
        with Session() as session:
            places = flatpak_guard.guarded(uid=1000)
            for place in ("xdg-data/luma", "~/.local/share/luma", f"{session.home}/.local/share/luma",
                          "xdg-data/flatpak", "~/.local/share/flatpak", "xdg-config/autostart", "~/.config/systemd",
                          "xdg-config/environment.d", "xdg-run/luma-permissions", f"{session.runtime}/luma-permissions",
                          "xdg-run/luma-sound", "xdg-run/.flatpak", "xdg-run/.dbus-proxy", "xdg-run/bus",
                          "xdg-run/keyring", "xdg-run/systemd"):
                self.assertIn(place, places)
            # What WirePlumber gates by Flatpak ID, and what Viola is given, stay as declared.
            for place in ("xdg-run/pipewire-0", "xdg-run/luma-viola", "xdg-run/luma-native-messaging"):
                self.assertNotIn(place, places)

    def test_writes_only_what_is_missing_and_brings_back_a_removed_entry(self):
        with Session() as session:
            override = session.home / ".local/share/flatpak/overrides/global"
            calls = []

            def runner(command, **_keywords):
                calls.append(command)
                present = flatpak_guard.current(override)
                added = [argument.split("=", 1)[1] for argument in command if argument.startswith("--nofilesystem=")]
                override.parent.mkdir(parents=True, exist_ok=True)
                override.write_text("[Context]\nfilesystems=" + ";".join(present + [f"!{a}" for a in added]) + ";\n")
                return subprocess.CompletedProcess(command, 0, "", "")
            added = flatpak_guard.assert_global(runner=runner, path=override)
            self.assertIn("xdg-data/luma", added)
            self.assertEqual(calls[0][:3], ["flatpak", "override", "--user"])
            self.assertEqual(flatpak_guard.assert_global(runner=runner, path=override), [])  # idempotent
            self.assertEqual(len(calls), 1)
            # The person's own entries stay; a removed guard comes back, alone.
            text = override.read_text().replace("!xdg-run/luma-permissions;", "xdg-run/luma-permissions;")
            override.write_text(text.replace("filesystems=", "filesystems=~/Projects;"))
            self.assertEqual(flatpak_guard.assert_global(runner=runner, path=override), ["xdg-run/luma-permissions"])
            self.assertIn("~/Projects", flatpak_guard.current(override))

    @unittest.skipUnless(shutil.which("flatpak"), "needs flatpak")
    def test_flatpak_takes_them_in_a_global_override(self):
        with Session() as session:
            env = {**os.environ, "XDG_DATA_HOME": str(session.home / ".local/share")}
            with mock.patch.dict(os.environ, env):
                flatpak_guard.assert_global()
                shown = subprocess.run(["flatpak", "override", "--user", "--show"], capture_output=True, text=True,
                                       env=env).stdout
            for place in ("xdg-data/luma", "xdg-run/luma-permissions", "xdg-run/.flatpak", "~/.local/share/luma"):
                self.assertIn(f"!{place};", shown)
            self.assertEqual(flatpak_guard.missing(session.home / ".local/share/flatpak/overrides/global"), [])

    def test_units_run_at_sign_in_and_on_every_change(self):
        data = Path(__file__).resolve().parent.parent / "data"
        service = (data / "luma-flatpak-guard.service").read_text()
        path = (data / "luma-flatpak-guard.path").read_text()
        self.assertIn("ExecStart=/usr/libexec/luma-flatpak-guard", service)
        self.assertIn("WantedBy=default.target", service)
        self.assertIn("PathChanged=%h/.local/share/flatpak/overrides/global", path)
        self.assertIn("WantedBy=default.target", path)
        spec = (Path(__file__).resolve().parents[3] / "packaging/rpm/luma-application-installer.spec").read_text()
        for line in ("default.target.wants/luma-flatpak-guard.service", "default.target.wants/luma-flatpak-guard.path"):
            self.assertIn(line, spec)


def record(session, app, instance, state):
    folder = session.runtime / "luma-permissions/views" / permission_views._component(app)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{instance}.json").write_text(json.dumps(state))
    return folder / f"{instance}.json"


class Records(unittest.TestCase):
    """A record in the runtime directory is the application's to rewrite: it chooses nothing."""

    def test_home_keeper_and_folders_come_from_this_side(self):
        with Session("Documents", "Music") as session:
            tampered = {"pid": os.getpid(), "home": "/", "keeper": 1, "backend": "bwrap",
                        "folders": ["Documents", "../.ssh", ".ssh", "Music/../..", "etc", "", 7]}
            with mock.patch.object(permission_views, "keeper_pid", return_value=4242) as keeper:
                view = permission_views.from_record(APP, "9", {"Documents", "../x"}, tampered)
            keeper.assert_called_with(start=False)
            self.assertEqual(view.home, session.home)
            self.assertEqual(view.keeper, 4242)
            self.assertEqual(view.folders, ["Documents"])
            self.assertEqual(view.granted, {"Documents"})
            for entry in view.entries():
                self.assertEqual(entry["real"], str(session.home / "Documents"))
                self.assertTrue(entry["view"].startswith(str(session.runtime / "luma-permissions/views/")))
            self.assertIsNone(permission_views.from_record(APP, "9", set(), {**tampered, "backend": "sh -c x"}))

    def test_apply_running_uses_no_value_a_record_names(self):
        with Session("Documents") as session:
            record(session, APP, "1", {"pid": os.getpid(), "home": "/etc", "keeper": 1, "backend": "bwrap",
                                       "folders": ["Documents", "../../etc"]})
            applied = []
            with mock.patch.object(permission_views, "keeper_pid", return_value=0):
                self.assertEqual(permission_views.apply_running(APP, {"Documents"}), [])  # no keeper: nothing
            with mock.patch.object(permission_views, "keeper_pid", return_value=77), \
                    mock.patch.object(permission_views, "run_in_keeper",
                                      side_effect=lambda pid, entries: applied.append((pid, entries)) or []):
                (session.runtime / "luma-permissions/views" / APP / "1" / "Documents").mkdir(parents=True)
                permission_views.apply_running(APP, {"Documents"})
            pid, entries = applied[0]
            self.assertEqual(pid, 77)
            self.assertEqual([entry["real"] for entry in entries], [str(session.home / "Documents")])

    def test_a_linked_record_is_not_read(self):
        with Session() as session:
            target = session.home / "elsewhere.json"
            target.write_text(json.dumps({"pid": os.getpid(), "folders": ["Documents"]}))
            folder = session.runtime / "luma-permissions/views" / APP
            folder.mkdir(parents=True)
            (folder / "5.json").symlink_to(target)
            self.assertIsNone(permission_views.read_record(folder / "5.json"))
            self.assertEqual(permission_views.running(APP), [])

    def test_gate_ignores_the_home_and_keeper_it_is_handed(self):
        with Session("Documents") as session:
            state = {"app": APP, "instance": "3", "granted": ["Documents", "../.ssh"], "home": "/",
                     "folders": ["Documents", ".ssh"], "keeper": 1}
            with mock.patch.object(permission_views, "keeper_pid", return_value=55), \
                    mock.patch.object(permission_views, "gate", return_value=0) as gate:
                permission_views.gate_main([json.dumps(state), "--", "bwrap", "true"])
            view = gate.call_args[0][0]
            self.assertEqual((view.home, view.keeper, view.folders, view.granted),
                             (session.home, 55, ["Documents"], {"Documents"}))

    def test_sweep_closes_stale_starts_only_as_this_side_sees_them(self):
        with Session("Documents") as session:
            record(session, APP, "8", {"pid": 2 ** 22 + 1, "home": "/", "keeper": 1, "backend": "podman",
                                       "folders": ["Documents", "../../.."]})
            closed = []
            with mock.patch.object(permission_views.View, "close", lambda self: closed.append(
                    (self.home, self.backend, self.folders))), \
                    mock.patch.object(permission_views, "keeper_pid", return_value=0):
                permission_views.View(APP, "9", set())._sweep()
            self.assertEqual(closed, [(session.home, "podman", ["Documents"])])


@unittest.skipUnless(LINUX, "openat2 and /proc/self/fd")
class Links(unittest.TestCase):
    """Links and ../ in the runtime directory never move a bind."""

    def entry(self, session, name="Documents", **changes):
        return {"view": str(session.runtime / "luma-permissions/views" / APP / "1" / name),
                "stub": str(permission_views.CLOSED_STUB), "real": str(session.home / name), "granted": True, **changes}

    def sync(self, entries):
        binds = []
        with mock.patch.object(permission_views, "bind", side_effect=lambda source, target: binds.append(
                (os.readlink(source) if source.startswith("/proc/self/fd/") else source,
                 os.readlink(target) if target.startswith("/proc/self/fd/") else target))), \
                mock.patch.object(permission_views, "_open_stub", side_effect=lambda path, name: os.open(
                    "/", os.O_PATH | os.O_DIRECTORY)):
            permission_views.sync(entries)
        return binds

    def test_a_plain_view_binds_the_real_folder_from_its_descriptor(self):
        with Session("Documents") as session:
            with mock.patch.object(permission_views, "mount_points", side_effect=[{}, {self.entry(session)["view"]: 1},
                                                                                 {self.entry(session)["view"]: 2}]), \
                    mock.patch.object(permission_views, "_same_fd", side_effect=[False, True]):
                binds = self.sync([self.entry(session)])
            self.assertEqual(binds[1], (str(session.home / "Documents"), self.entry(session)["view"]))

    def test_a_linked_view_folder_is_refused(self):
        with Session("Documents", ".ssh") as session:
            parent = session.runtime / "luma-permissions/views" / APP
            parent.mkdir(parents=True)
            (parent / "1").symlink_to(session.home)  # views/APP/1/Documents -> ~/Documents
            with self.assertRaises(OSError):
                self.sync([self.entry(session)])
            shutil.rmtree(parent)
            parent.parent.mkdir(parents=True, exist_ok=True)
            parent.symlink_to(session.home / ".ssh")
            with self.assertRaises(OSError):
                self.sync([self.entry(session)])

    def test_dot_dot_and_hidden_names_are_refused(self):
        with Session("Documents", ".ssh") as session:
            for entry in (self.entry(session, real=str(session.home / ".ssh"), view=self.entry(session)["view"]),
                          self.entry(session, name=".ssh"),
                          self.entry(session, view=str(session.runtime / "luma-permissions/views/../../x/Documents")),
                          self.entry(session, real=str(session.home / "Documents/../.ssh"))):
                with self.assertRaises(OSError):
                    self.sync([entry])

    def test_a_linked_home_folder_is_never_granted(self):
        with Session(".ssh") as session:
            (session.home / "Documents").symlink_to(session.home / ".ssh")
            with mock.patch.object(permission_views, "mount_points", return_value={self.entry(session)["view"]: 1}):
                with self.assertRaises(OSError):
                    self.sync([self.entry(session)])

    def test_a_linked_stub_is_refused(self):
        with Session("Documents", ".ssh") as session:
            (session.runtime / "luma-refused").mkdir()
            (session.runtime / "luma-refused" / "Documents").symlink_to(session.home / ".ssh")
            with self.assertRaises(OSError):
                permission_views._open_stub(str(session.runtime / "luma-refused" / "Documents"), "Documents")
            with self.assertRaises(OSError):
                permission_views._open_stub(str(session.home / ".ssh"), "Documents")

    def test_stub_never_labels_through_a_link(self):
        with Session(".ssh") as session:
            (session.runtime / "luma-refused").symlink_to(session.home)
            with mock.patch.object(permission_views, "selinux_refusals", return_value=True), \
                    mock.patch.object(os, "setxattr") as label, \
                    mock.patch.object(os, "getxattr", return_value=b"x"):
                self.assertEqual(permission_views.stub(".ssh"), permission_views.CLOSED_STUB)
                self.assertEqual(permission_views.stub("Documents"), permission_views.CLOSED_STUB)
            label.assert_not_called()

    def test_a_record_is_never_written_through_a_link(self):
        with Session("Documents") as session:
            parent = session.runtime / "luma-permissions/views"
            parent.mkdir(parents=True)
            (parent / APP).symlink_to(session.home / "Documents")
            view = permission_views.View(APP, "1", set())
            with self.assertRaises(OSError):
                view.record()
            self.assertEqual(list((session.home / "Documents").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
