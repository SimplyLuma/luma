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

from luma_installer import flatpak_guard, flatpak_permissions, permission_views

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
        for watched in ("%h/.local/share/flatpak/.changed", "/var/lib/flatpak/.changed", "%h/.local/share/flatpak/app",
                        "/var/lib/flatpak/app", "/var/lib/flatpak/overrides"):
            self.assertIn(f"PathChanged={watched}", path)
        timer = (data / "luma-flatpak-guard.timer").read_text()
        self.assertIn("OnUnitActiveSec=15min", timer)
        self.assertIn("WantedBy=default.target", path)
        spec_path = Path(__file__).resolve().parents[3] / "packaging/rpm/luma-application-installer.spec"
        if not spec_path.is_file():
            self.skipTest("the spec is not beside this source tree (package build)")
        spec = spec_path.read_text()
        for line in ("default.target.wants/luma-flatpak-guard.service", "default.target.wants/luma-flatpak-guard.path",
                     "timers.target.wants/luma-flatpak-guard.timer"):
            self.assertIn(line, spec)


class Declarations(unittest.TestCase):
    """A bundle that declares a place inside a guarded one, in any spelling, loses it by that name."""

    def test_subpaths_and_parents_inside_guarded_places(self):
        with Session() as session:
            declared = ["xdg-data/luma/installer/permission-backups", "xdg-data/luma/installer:ro",
                        "~/.local/share/luma/x", f"{session.home}/.local/share/flatpak/overrides:create",
                        "xdg-run/luma-permissions/views", "xdg-config/autostart/x.desktop", "xdg-data/luma",
                        "xdg-documents", "xdg-data/lumax", "xdg-data/fonts", "~/Projects", "home", "host",
                        "!xdg-data/luma/installer", "xdg-run/pipewire-0", "xdg-run/luma-viola:ro"]
            found = flatpak_guard.declared_exclusions(declared, uid=1000)
            self.assertEqual(found, ["xdg-data/luma/installer/permission-backups", "xdg-data/luma/installer",
                                     "~/.local/share/luma/x", f"{session.home}/.local/share/flatpak/overrides",
                                     "xdg-run/luma-permissions/views", "xdg-config/autostart/x.desktop",
                                     "xdg-data/luma"])

    def test_a_link_into_a_guarded_place_is_found(self):
        with Session() as session:
            (session.home / ".local/share/luma/installer").mkdir(parents=True)
            (session.home / "shortcut").symlink_to(session.home / ".local/share/luma/installer")
            self.assertEqual(flatpak_guard.declared_exclusions(["~/shortcut"], uid=1000), ["~/shortcut"])

    def fake_flatpak(self, data, system, failing=()):
        """flatpak info --show-permissions and flatpak override, over plain files."""
        overrides = data / "flatpak/overrides"
        calls = []

        def runner(command, **_keywords):
            calls.append(command)
            app = command[-1]
            if app in failing:
                return subprocess.CompletedProcess(command, 1, "", "boom")
            if command[1] == "info":
                base = system if command[2] == "--system" else data / "flatpak"
                metadata = (base / "app" / app / "current/active/metadata").read_text()
                given = flatpak_permissions.filesystems_from_metadata(metadata)
                given += [item for item in flatpak_guard.current(overrides / app) if not item.startswith("!")]
                removed = {item[1:] for item in flatpak_guard.current(overrides / app) if item.startswith("!")}
                merged = [item for item in given if item.split(":")[0] not in removed]
                return subprocess.CompletedProcess(command, 0, "[Context]\nfilesystems=" + ";".join(merged) + ";\n", "")
            names = [argument.split("=", 1)[1] for argument in command if argument.startswith("--nofilesystem=")]
            overrides.mkdir(parents=True, exist_ok=True)
            kept = [item for item in flatpak_guard.current(overrides / app) if item.lstrip("!") not in names]
            (overrides / app).write_text("[Context]\nfilesystems=" + ";".join(kept + [f"!{n}" for n in names]) + ";\n")
            return subprocess.CompletedProcess(command, 0, "", "")
        return runner, calls

    def install(self, base, app, items, origin=None):
        active = base / "app" / app / "current/active"
        active.mkdir(parents=True)
        (active / "metadata").write_text(f"[Application]\nname={app}\n\n[Context]\nfilesystems={items}\n")
        if origin is not None:
            (active / "deploy").write_bytes(origin.encode() + b"\0rest")

    def test_each_installed_application_as_flatpak_merges_it(self):
        with Session() as session:
            data, system = session.home / ".local/share", session.home / "system"
            self.install(data / "flatpak", "org.example.Evil", "xdg-data/luma/installer;xdg-documents;")
            self.install(system, "org.example.Sys", "~/.local/share/flatpak/overrides/x;")
            self.install(data / "flatpak", "org.example.Fine", "xdg-music;")
            overrides = data / "flatpak/overrides"
            overrides.mkdir(parents=True)
            # An override someone wrote for the fine one gives it a guarded place.
            (overrides / "org.example.Fine").write_text("[Context]\nfilesystems=xdg-run/luma-sound;\n")
            runner, calls = self.fake_flatpak(data, system)
            with mock.patch.object(flatpak_guard, "SYSTEM_INSTALLATION", system):
                added = flatpak_guard.assert_applications(runner=runner, data_home=data)
                self.assertEqual(added, {"org.example.Evil": ["xdg-data/luma/installer"],
                                         "org.example.Fine": ["xdg-run/luma-sound"],
                                         "org.example.Sys": ["~/.local/share/flatpak/overrides/x"]})
                self.assertIn(["flatpak", "info", "--system", "--show-permissions", "org.example.Sys"], calls)
                writes = len([c for c in calls if c[1] == "override"])
                self.assertEqual(flatpak_guard.assert_applications(runner=runner, data_home=data), {})
                self.assertEqual(len([c for c in calls if c[1] == "override"]), writes)  # nothing rewritten: no loop
                # An override rewritten to give it back is taken away again.
                (overrides / "org.example.Evil").write_text("[Context]\nfilesystems=xdg-data/luma/installer;\n")
                self.assertEqual(flatpak_guard.assert_applications(runner=runner, data_home=data),
                                 {"org.example.Evil": ["xdg-data/luma/installer"]})

    def test_one_failing_application_leaves_the_others_guarded(self):
        with Session() as session:
            data, system = session.home / ".local/share", session.home / "system"
            self.install(data / "flatpak", "aaa.example.Broken", "xdg-data/luma/x;")
            self.install(data / "flatpak", "org.example.Evil", "xdg-data/luma/installer;")
            runner, _calls = self.fake_flatpak(data, system, failing=("aaa.example.Broken",))
            with mock.patch.object(flatpak_guard, "SYSTEM_INSTALLATION", system), self.assertRaises(OSError) as raised:
                flatpak_guard.assert_applications(runner=runner, data_home=data)
            self.assertIn("aaa.example.Broken", str(raised.exception))
            self.assertIn("!xdg-data/luma/installer", flatpak_guard.current(data / "flatpak/overrides/org.example.Evil"))

    def test_escaped_spellings_are_read_as_flatpak_reads_them(self):
        with Session():
            self.assertEqual(flatpak_guard.declared_exclusions([r"xdg-data/flatpa\k/overrides", r"~/.local/share/lum\a"],
                                                              uid=1000, unescape=True),
                             [r"xdg-data/flatpa\k/overrides", r"~/.local/share/lum\a"])

    def test_home_and_host_get_the_cover_in_their_own_override(self):
        with Session() as session:
            data, system = session.home / ".local/share", session.home / "system"
            self.install(data / "flatpak", "org.example.Files", "home;")
            runner, _calls = self.fake_flatpak(data, system)
            with mock.patch.object(flatpak_guard, "SYSTEM_INSTALLATION", system):
                added = flatpak_guard.assert_applications(runner=runner, data_home=data)
                self.assertEqual(added, {"org.example.Files": list(flatpak_guard.CORE)})
                self.assertEqual(flatpak_guard.assert_applications(runner=runner, data_home=data), {})

    def test_luma_s_record_wins_over_an_override_someone_wrote(self):
        with Session() as session:
            data, system = session.home / ".local/share", session.home / "system"
            app = "org.example.Notes"
            self.install(data / "flatpak", app, "xdg-documents;")
            runner, _calls = self.fake_flatpak(data, system)

            class Store:
                store = mock.Mock(lookup=lambda table, entry: {app: ["folders"]} if entry == "files" else {})

                @staticmethod
                def level(_app):
                    return "folders"

                @staticmethod
                def named_folders(_app):
                    return ["Documents"]
            applied = []
            with mock.patch.object(flatpak_guard, "SYSTEM_INSTALLATION", system), \
                    mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}), \
                    mock.patch.object(flatpak_permissions, "apply", side_effect=lambda *a, **k: applied.append(a)):
                state = data / "luma/installer/permission-backups" / f"{app}.luma.json"
                state.parent.mkdir(parents=True)
                override = data / "flatpak/overrides" / app
                override.parent.mkdir(parents=True)
                override.write_text("[Context]\nfilesystems=xdg-documents;\n")
                state.write_text(json.dumps({"arguments": [], "override_sha256": flatpak_permissions._digest(override)}))
                flatpak_guard.assert_applications(runner=runner, data_home=data, store=Store())
                self.assertEqual(applied, [])  # as Luma wrote it: left alone
                override.write_text("[Context]\nfilesystems=xdg-documents;host;\n")  # written by someone else
                flatpak_guard.assert_applications(runner=runner, data_home=data, store=Store())
                self.assertEqual(applied, [(app, "folders", ["Documents"])])

    def test_only_luma_s_own_phone_keeps_its_shared_place(self):
        with Session() as session:
            data, system = session.home / ".local/share", session.home / "system"
            self.install(system, "org.projectluma.Phone", "xdg-data/luma/phone:create;xdg-data/luma/x;", origin="luma")
            runner, _calls = self.fake_flatpak(data, system)
            deploy = system / "app/org.projectluma.Phone/current/active/deploy"
            with mock.patch.object(flatpak_guard, "SYSTEM_INSTALLATION", system):
                self.assertEqual(flatpak_guard.assert_applications(runner=runner, data_home=data),
                                 {"org.projectluma.Phone": ["xdg-data/luma/x"]})
                deploy.write_bytes(b"flathub\0rest")  # same name, another origin
                self.assertEqual(flatpak_guard.assert_applications(runner=runner, data_home=data),
                                 {"org.projectluma.Phone": ["xdg-data/luma/phone"]})

    @unittest.skipUnless(LINUX and (shutil.which("flatpak") or os.environ.get("LUMA_REQUIRE_FLATPAK_E2E") == "1"),
                         "needs flatpak")
    def test_real_flatpak_takes_the_exact_name_away(self):
        with Session() as session:
            env = {**os.environ, "XDG_DATA_HOME": str(session.home / ".local/share")}
            build = session.home / "build"
            (build / "app/files/bin").mkdir(parents=True)
            (build / "app/var").mkdir()
            (build / "app/files/bin/x").write_text("")
            (build / "app/metadata").write_text("[Application]\nname=org.luma.Evil\n"
                                                "runtime=org.freedesktop.Platform/x86_64/24.08\n"
                                                "sdk=org.freedesktop.Sdk/x86_64/24.08\n")

            def run(*command):
                return subprocess.run(command, cwd=build, env=env, capture_output=True, text=True, check=True).stdout
            try:
                run("flatpak", "build-finish", "app", "--command=x")
                # Spellings flatpak rewrites: escapes, home/..., /var/run (a link to /run).
                with open(build / "app/metadata", "a") as stream:
                    stream.write("\n[Context]\nfilesystems=xdg-data/luma/installer/permission-backups;"
                                 "xdg-data/luma/installer:ro;~/.local/share/luma/x;xdg-run/luma-permissions/views;"
                                 "xdg-data/flatpa\\\\k/overrides;home/.local/share/luma/y;"
                                 f"/var/run/user/{os.getuid()}/luma-sound/z;xdg-documents;\n")
                run("flatpak", "build-export", "--disable-sandbox", "repo", "app")
                run("flatpak", "build-bundle", "repo", "e.flatpak", "org.luma.Evil")
                run("flatpak", "install", "-y", "--user", "--no-deps", "--bundle", "e.flatpak")
            except subprocess.CalledProcessError as error:
                reason = f"flatpak cannot install a test bundle here: {error.stderr[-200:]}"
                if os.environ.get("LUMA_REQUIRE_FLATPAK_E2E") == "1":
                    self.fail(reason)
                print(f"SKIP: {reason}", file=sys.stderr)
                self.skipTest(reason)
            # Someone writes the app's own override to give a guarded place back.
            run("flatpak", "override", "--user", "--filesystem=xdg-data/luma/installer/permission-backups", "org.luma.Evil")
            with mock.patch.dict(os.environ, env), mock.patch.object(flatpak_guard, "SYSTEM_INSTALLATION", build / "none"):
                flatpak_guard.assert_global()
                flatpak_guard.assert_applications()
            shown = run("flatpak", "info", "--user", "--show-permissions", "org.luma.Evil")
            items = [item for line in shown.splitlines() if line.startswith("filesystems=")
                     for item in line.split("=", 1)[1].split(";") if item]
            # The merged permissions keep only what is still given: the guarded places are gone.
            self.assertEqual(items, ["xdg-documents"])
            override = flatpak_guard.current(session.home / ".local/share/flatpak/overrides/org.luma.Evil")
            for name in ("xdg-data/luma/installer/permission-backups", "xdg-data/luma/installer", "~/.local/share/luma/x",
                         "xdg-run/luma-permissions/views", "xdg-data/flatpak/overrides", "~/.local/share/luma/y"):
                self.assertIn(f"!{name}", override)
            # Without the guard the same bundle has them all.
            run("flatpak", "override", "--user", "--reset", "org.luma.Evil")
            shown = run("flatpak", "info", "--user", "--show-permissions", "org.luma.Evil")
            self.assertIn("xdg-data/luma/installer/permission-backups", shown)


class RestoredOverride(unittest.TestCase):
    """A backup an application might have written can only take away."""

    METADATA = ("[Application]\nname=org.example.Notes\n\n[Context]\nfilesystems=xdg-documents;xdg-music:ro;\n"
                "shared=ipc;\nsockets=wayland;\n\n[Session Bus Policy]\norg.freedesktop.Notifications=talk\n")

    def test_host_home_and_undeclared_names_are_dropped(self):
        original = ("[Context]\nfilesystems=host;home;xdg-documents;xdg-music;!xdg-download;xdg-data/luma;\n"
                    "shared=network;ipc;\nsockets=session-bus;wayland;!x11;\ndevices=all;\n\n"
                    "[Session Bus Policy]\norg.freedesktop.Flatpak=talk\norg.freedesktop.Notifications=see\n"
                    "org.freedesktop.secrets=none\n\n[Environment]\nGTK_THEME=Adwaita\n\n[USB Devices]\nenumerable=all\n")
        narrowed = flatpak_permissions._keyfile(flatpak_permissions.narrow_override(original, self.METADATA))
        self.assertEqual(narrowed.get("Context", "filesystems"), "xdg-documents;!xdg-download;")
        self.assertEqual(narrowed.get("Context", "shared"), "ipc;")
        self.assertEqual(narrowed.get("Context", "sockets"), "wayland;!x11;")
        self.assertFalse(narrowed.has_option("Context", "devices"))
        self.assertEqual(dict(narrowed.items("Session Bus Policy")),
                         {"org.freedesktop.Notifications": "see", "org.freedesktop.secrets": "none"})
        self.assertEqual(narrowed.get("Environment", "GTK_THEME"), "Adwaita")
        self.assertFalse(narrowed.has_section("USB Devices"))
        self.assertIsNone(flatpak_permissions.narrow_override(None, self.METADATA))

    def test_apply_restores_only_the_narrowed_backup(self):
        with Session() as session:
            data = session.home / ".local/share"
            app = "org.example.Notes"
            backups = data / "luma/installer/permission-backups"
            backups.mkdir(parents=True, mode=0o700)
            # Written by the application, as if it had been the person's.
            (backups / f"{app}.json").write_text(json.dumps({"flatpak_id": app, "original_override":
                                                             "[Context]\nfilesystems=host;xdg-documents;\n"}))
            os.chmod(backups / f"{app}.json", 0o600)
            calls = []

            def runner(command, **_keywords):
                calls.append(command)
                return subprocess.CompletedProcess(command, 0, self.METADATA if "--show-metadata" in command else "", "")
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}):
                flatpak_permissions.apply(app, "folders", ["Documents"], runner=runner)
            restored = (data / "flatpak/overrides" / app).read_text()
            self.assertNotIn("host", restored)
            self.assertIn("xdg-documents", restored)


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
