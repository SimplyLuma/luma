# SPDX-License-Identifier: Apache-2.0
"""A Flatpak's start through luma-flatpak-view (patches/flatpak 0001, ADR-052)."""
import configparser
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import app_identity, app_permissions, capsule_secrets, flatpak_view, permission_views, refusal_watch

APP = "org.example.Notes"


def info(text: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str
    parser.read_string(text)
    return parser


def memfd(arguments: list[str]) -> int:
    descriptor = os.memfd_create("args")
    os.write(descriptor, b"".join(argument.encode() + b"\0" for argument in arguments))
    return descriptor


class CommandLine(unittest.TestCase):
    def test_split_and_options_go_before_the_sandboxed_command(self):
        options, command = flatpak_view.split(["--app", APP, "--instance", "7", "--", "/usr/bin/bwrap", "--args", "9",
                                               "--", "notes", "--", "file"])
        self.assertEqual(options, {"app": APP, "instance": "7"})
        self.assertEqual(command[:3], ["/usr/bin/bwrap", "--args", "9"])
        final = flatpak_view.with_options(command, ["--bind", "/a", "/b", "--block-fd", "4"])
        self.assertEqual(final, ["/usr/bin/bwrap", "--args", "9", "--bind", "/a", "/b", "--block-fd", "4",
                                 "--", "notes", "--", "file"])
        with self.assertRaises(ValueError):
            flatpak_view.split(["--app", APP])

    def test_bundled_arguments_are_read_without_moving_the_offset(self):
        descriptor = memfd(["--setenv", "FLATPAK_ID", APP, "--ro-bind", "/run/user/1000/.dbus-proxy/session-bus-proxy-AB12",
                            "/run/flatpak/bus", "--ro-bind", "/run/user/1000/.flatpak/42/info", "/.flatpak-info"])
        try:
            os.lseek(descriptor, 0, os.SEEK_END)
            end = os.lseek(descriptor, 0, os.SEEK_CUR)
            arguments = flatpak_view.bundled(["/usr/bin/bwrap", "--args", str(descriptor), "--die-with-parent", "--", "x"])
            self.assertEqual(os.lseek(descriptor, 0, os.SEEK_CUR), end)
        finally:
            os.close(descriptor)
        self.assertEqual(arguments[-1], "--die-with-parent")
        self.assertEqual(flatpak_view.bus_upstream(arguments), "/run/user/1000/.dbus-proxy/session-bus-proxy-AB12")


class Fixed(unittest.TestCase):
    def test_metadata_and_the_persons_own_override_are_never_viewed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = root / "app/x86_64/stable/abc/files"
            files.mkdir(parents=True)
            (files.parent / "metadata").write_text("[Context]\nfilesystems=xdg-music;!xdg-documents;\n")
            data = root / "data"
            (data / "luma/installer/permission-backups").mkdir(parents=True)
            (data / "luma/installer/permission-backups" / f"{APP}.json").write_text(json.dumps(
                {"flatpak_id": APP, "original_override": "[Context]\nfilesystems=~/Projects;\n"}))
            # Luma's own grant in the override is not the person's: it stays viewed (and revocable).
            (data / "flatpak/overrides").mkdir(parents=True)
            (data / "flatpak/overrides" / APP).write_text("[Context]\nfilesystems=xdg-pictures;\n")
            parsed = info(f"[Instance]\napp-path={files}\n")
            with mock.patch.object(Path, "read_text", autospec=True, side_effect=_no_system(Path.read_text)):
                fixed = flatpak_view.fixed_filesystems(APP, parsed, data)
            self.assertEqual(sorted(fixed), ["xdg-music", "~/Projects"])
            # Without a backup, the current override is the person's own.
            (data / "luma/installer/permission-backups" / f"{APP}.json").unlink()
            with mock.patch.object(Path, "read_text", autospec=True, side_effect=_no_system(Path.read_text)):
                self.assertIn("xdg-pictures", flatpak_view.fixed_filesystems(APP, parsed, data))


def _no_system(original):
    def read(path, *arguments, **keywords):
        if str(path).startswith("/var/lib/flatpak"):
            raise FileNotFoundError(path)
        return original(path, *arguments, **keywords)
    return read


class Secrets(unittest.TestCase):
    def test_broker_name_is_as_long_as_the_service_and_stable(self):
        name = capsule_secrets.flatpak_bus_name(APP)
        self.assertEqual(len(name), len(capsule_secrets.SERVICE))
        self.assertTrue(name.startswith("io.luma.F"))
        self.assertEqual(name, capsule_secrets.flatpak_bus_name(APP))
        self.assertNotEqual(name, capsule_secrets.flatpak_bus_name("org.example.Other"))
        # The same digits flatpak's patch computes (luma_secrets_name in flatpak-run.c).
        self.assertEqual(capsule_secrets.flatpak_bus_name("com.rhyme.viola"), "io.luma.F" + _c_digits("com.rhyme.viola"))

    def test_patch_computes_the_same_name(self):
        patch = PATCHES / "0001-run-start-sandboxes-through-the-luma-application-view.patch"
        if not patch.is_file():
            self.skipTest("the patch is not beside this source tree (package build)")
        text = patch.read_text()
        self.assertIn('+#define LUMA_BROKER_PREFIX "io.luma.F"', text)
        self.assertIn("+#define LUMA_BROKER_DIGITS 14", text)
        self.assertIn("+    tail[i] = digits[raw[i] % 36];", text)

    def test_requested_only_when_the_patched_flatpak_gave_the_name(self):
        name = capsule_secrets.flatpak_bus_name(APP)
        self.assertEqual(flatpak_view.secrets_requested(APP, info(f"[Session Bus Policy]\n{name}=talk\n"
                                                                  "org.freedesktop.secrets=none\n")), name)
        self.assertEqual(flatpak_view.secrets_requested(APP, info("[Session Bus Policy]\norg.freedesktop.secrets=talk\n")), "")
        self.assertEqual(flatpak_view.secrets_requested(APP, info("[Instance]\ninstance-id=1\n")), "")

    def test_only_flatpaks_installed_before_the_broker_adopt_and_for_ninety_days(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            with mock.patch("luma_installer.flatpak_guard.installed", return_value={APP: ([], (), ["user"])}):
                self.assertTrue(flatpak_view.keyring_adoption(APP, data, now=1000))
            # Installed later: never; the snapshot is kept.
            self.assertFalse(flatpak_view.keyring_adoption("org.example.Later", data, now=2000))
            self.assertTrue(flatpak_view.keyring_adoption(APP, data, now=1000 + flatpak_view.ADOPTION_SECONDS - 1))
            self.assertFalse(flatpak_view.keyring_adoption(APP, data, now=1000 + flatpak_view.ADOPTION_SECONDS + 1))

    def test_only_entries_that_name_the_application_and_no_host_kind(self):
        check = flatpak_view.adoptable("md.obsidian.Obsidian")
        self.assertTrue(check({"application": "obsidian", "xdg:schema": "chrome_libsecret_os_crypt_password_v2"}))
        self.assertTrue(check({"app": "md.obsidian.Obsidian"}))
        self.assertFalse(check({"application": "chrome"}))
        self.assertFalse(check({"protocol": "https", "server": "github.com", "user": "obsidian",
                                "xdg:schema": "org.gnome.keyring.NetworkPassword"}))
        self.assertFalse(check({"unique": "ssh-store:/home/x/.ssh/id_ed25519", "application": "obsidian"}))
        self.assertFalse(check({"xdg:schema": "obsidian"}))  # the schema alone names nothing

    def test_a_broker_name_held_by_another_start_of_the_same_application(self):
        helper = flatpak_view.same_app_helper(APP)
        with mock.patch.object(app_identity, "scope_leaf", return_value=f"app-flatpak-{APP}-77.scope"), \
                mock.patch.object(Path, "read_bytes", return_value=b"/usr/bin/python3\0-I\0/usr/libexec/luma-flatpak-view\0"):
            self.assertTrue(helper(1234))
        with mock.patch.object(app_identity, "scope_leaf", return_value="app-flatpak-org.example.Evil-77.scope"), \
                mock.patch.object(Path, "read_bytes", return_value=b"/usr/libexec/luma-flatpak-view\0"):
            self.assertFalse(helper(1234))
        with mock.patch.object(app_identity, "scope_leaf", return_value=f"app-flatpak-{APP}-77.scope"), \
                mock.patch.object(Path, "read_bytes", return_value=b"/app/bin/notes\0"):
            self.assertFalse(helper(1234))

    def test_no_relay_unless_the_broker_stands(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            name = capsule_secrets.flatpak_bus_name(APP)
            (runtime / ".flatpak/5").mkdir(parents=True)
            (runtime / ".flatpak/5/info").write_text(f"[Session Bus Policy]\n{name}=talk\n")
            arguments = ["--ro-bind", f"{runtime}/.dbus-proxy/session-bus-proxy-X", flatpak_view.SANDBOX_BUS]
            start = flatpak_view.Start(APP, "5", arguments, home=runtime, runtime=runtime, data_home=runtime)
            with mock.patch.object(capsule_secrets.Broker, "start", return_value=False), \
                    mock.patch.object(flatpak_view, "keyring_adoption", return_value=False):
                start.plan_secrets()
            self.assertIsNone(start.relay)
            self.assertNotIn(flatpak_view.SANDBOX_BUS, start.extra(-1))  # flatpak's own bus, where the keyring is out of reach


def _c_digits(app: str) -> str:
    """luma_secrets_name: one base-36 digit for each of the first 14 bytes of the SHA-256."""
    import hashlib
    return "".join("0123456789abcdefghijklmnopqrstuvwxyz"[byte % 36] for byte in hashlib.sha256(app.encode()).digest()[:14])


PATCHES = Path(__file__).resolve().parents[3] / "patches/flatpak"


class StripList(unittest.TestCase):
    def test_the_patch_and_the_guard_keep_the_same_places(self):
        patch = PATCHES / "0001-run-start-sandboxes-through-the-luma-application-view.patch"
        if not patch.is_file():
            self.skipTest("the patch is not beside this source tree (package build)")
        import re
        from luma_installer import flatpak_guard
        text = patch.read_text()

        def array(name):
            body = text.split(f"luma_{name}[] = {{", 1)[1].split("};", 1)[0]
            return [item for item in re.findall(r'"([^"]+)"', body)]
        self.assertEqual(array("protected_data"), list(flatpak_guard.DATA))
        self.assertEqual(array("protected_config"), list(flatpak_guard.CONFIG))
        runtime = array("protected_runtime")
        for name in flatpak_guard.RUNTIME:
            self.assertTrue(name in runtime or (name.startswith("luma-") and "luma-" in runtime), name)
        self.assertEqual(set(runtime) - set(flatpak_guard.RUNTIME), {"luma-", "pulse"})


class Plan(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.home = self.root / "home"
        for name in ("Documents", "Music", "Pictures", ".ssh"):
            (self.home / name).mkdir(parents=True)
        self.runtime = self.root / "run"
        (self.runtime / ".flatpak/7").mkdir(parents=True)
        files = self.root / "app/files"
        files.mkdir(parents=True)
        (files.parent / "metadata").write_text("[Context]\nfilesystems=xdg-music;\n")
        (self.runtime / ".flatpak/7/info").write_text(f"[Instance]\napp-path={files}\n")

    def tearDown(self):
        self.directory.cleanup()

    def start(self, keeper=1234):
        start = flatpak_view.Start(APP, "7", [], home=self.home, runtime=self.runtime,
                                   data_home=self.root / "data")
        permissions = app_permissions.Permissions(app_permissions.MemoryStore(), home=self.home)
        permissions.set_folder(APP, "Pictures", True)

        def prepare(view):
            view.keeper = keeper
            return bool(keeper)
        with mock.patch("luma_installer.sandbox_permissions.model", return_value=permissions), \
                mock.patch.object(permission_views.View, "prepare", prepare), \
                mock.patch.object(permission_views, "stub", side_effect=lambda name: Path("/stub") / name), \
                mock.patch.object(flatpak_view, "fixed_filesystems", wraps=_wrap_no_system(flatpak_view.fixed_filesystems)):
            start.plan_view()
            start.plan_secrets()
        return start

    def test_declared_folders_are_left_to_flatpak_the_rest_is_viewed(self):
        start = self.start()
        self.assertEqual(start.view.folders, ["Documents", "Pictures"])
        self.assertEqual(start.plan()["block"], True)
        self.assertEqual(start.view.granted, {"Pictures"})
        extra = start.extra(5)
        self.assertIn(str(self.home / "Documents"), extra)
        self.assertNotIn(str(self.home / "Music"), extra)
        self.assertNotIn(str(self.home / ".ssh"), extra)
        self.assertEqual(extra[-2:], ["--block-fd", "5"])
        self.assertEqual(start.keeper(), 1234)
        self.assertEqual(start.plan()["keeper"], 1234)
        self.assertTrue(start.needs_helper())
        # Reported stubs exist only inside the keeper, never on a host path; each application its own.
        for entry in start.view.entries():
            self.assertTrue(entry["stub_in_keeper"])
            self.assertEqual(Path(entry["stub"]).parent, permission_views.stub_root() / APP)
            self.assertEqual(Path(entry["stub"]).name, Path(entry["view"]).name)
        self.assertEqual(permission_views.stub("Documents"), permission_views.CLOSED_STUB)

    def test_without_a_keeper_the_view_is_static(self):
        start = self.start(keeper=0)
        self.assertTrue(start.static)
        with mock.patch.object(permission_views, "stub", side_effect=lambda name: Path("/stub") / name):
            extra = start.extra(-1)
        binds = dict(zip(extra[2::3], extra[1::3]))
        self.assertEqual(binds[str(self.home / "Pictures")], str(self.home / "Pictures"))
        self.assertEqual(binds[str(self.home / "Documents")], "/stub/Documents")
        self.assertEqual(start.keeper(), 0)
        self.assertFalse(start.needs_helper())
        self.assertNotIn("--block-fd", extra)

    def test_home_level_gets_no_view(self):
        (self.root / "app/metadata").write_text("[Context]\nfilesystems=home;\n")
        start = self.start()
        self.assertIsNone(start.view)
        self.assertEqual(start.extra(-1), [])


def _wrap_no_system(function):
    def call(*arguments, **keywords):
        with mock.patch.object(Path, "read_text", autospec=True, side_effect=_no_system(Path.read_text)):
            return function(*arguments, **keywords)
    return call


class Sound(unittest.TestCase):
    def start(self, sockets):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        runtime = Path(directory.name)
        (runtime / ".flatpak/4").mkdir(parents=True)
        (runtime / ".flatpak/4/info").write_text(f"[Context]\nsockets={sockets}\n")
        return flatpak_view.Start(APP, "4", [], home=runtime, runtime=runtime, data_home=runtime)

    def test_own_server_in_place_of_the_sessions(self):
        start = self.start("wayland;pulseaudio;")
        with mock.patch("luma_installer.app_sound.start", return_value=Path("/run/user/1000/luma-sound/x/native")):
            start.plan_sound()
        self.assertEqual(start.extra(-1), ["--ro-bind", "/run/user/1000/luma-sound/x/native", flatpak_view.SANDBOX_PULSE])

    def test_closed_when_its_server_cannot_start(self):
        start = self.start("pulseaudio;")
        with mock.patch("luma_installer.app_sound.start", return_value=None):
            start.plan_sound()
        self.assertEqual(start.extra(-1), ["--ro-bind", "/dev/null", flatpak_view.SANDBOX_PULSE])
        start = self.start("pulseaudio;")
        with mock.patch("luma_installer.app_sound.start", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                start.plan_sound()
        self.assertEqual(start.sound, "/dev/null")

    def test_the_session_pulse_folder_asked_for_becomes_its_own_server(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        runtime = Path(directory.name)
        (runtime / ".flatpak/6").mkdir(parents=True)
        (runtime / ".flatpak/6/info").write_text("[Context]\nsockets=wayland;\nfilesystems=!xdg-run/pulse;\n")
        start = flatpak_view.Start(APP, "6", [], home=runtime, runtime=runtime, data_home=runtime)
        with mock.patch("luma_installer.app_sound.start", return_value=Path("/own/native")):
            start.plan_sound()
        self.assertEqual(start.extra(-1), ["--ro-bind", "/own/native", f"/run/user/{os.getuid()}/pulse/native"])

    def test_nothing_without_the_pulseaudio_socket(self):
        start = self.start("wayland;!pulseaudio;")
        with mock.patch("luma_installer.app_sound.start") as begin:
            start.plan_sound()
        begin.assert_not_called()
        self.assertEqual(start.extra(-1), [])


class FailOpen(unittest.TestCase):
    def test_any_failure_runs_bubblewrap_as_flatpak_asked(self):
        command = ["/usr/bin/bwrap", "--args", "99", "--", "notes"]
        with mock.patch.object(flatpak_view, "_session_environment", side_effect=OSError("no session")), \
                mock.patch.object(os, "execve") as execve:
            flatpak_view.main(["--app", APP, "--instance", "3", "--", *command])
        execve.assert_called_once()
        self.assertEqual(execve.call_args[0][1], command)

    def test_a_plan_runs_bubblewrap_in_the_keeper_after_flatpaks_options(self):
        command = ["/usr/bin/bwrap", "--args", "99", "--", "notes"]
        plan = {"keeper": 5, "extra": ["--bind", "/v/Documents", "/h/Documents"], "block": True}

        def helper(_options, _arguments, _parent, report, _block):
            os.write(report, json.dumps(plan).encode())
        with mock.patch.object(flatpak_view, "helper", side_effect=helper), \
                mock.patch.object(flatpak_view, "join_keeper") as join, mock.patch.object(os, "execve") as execve:
            flatpak_view.main(["--app", APP, "--instance", "3", "--", *command])
        join.assert_called_once_with(5)
        final = execve.call_args[0][1]
        self.assertEqual(final[:6], ["/usr/bin/bwrap", "--args", "99", "--bind", "/v/Documents", "/h/Documents"])
        self.assertEqual(final[6], "--block-fd")
        self.assertEqual(final[-2:], ["--", "notes"])
        os.close(int(final[7]))

    def test_without_a_plan_the_session_sound_is_closed(self):
        descriptor = memfd(["--ro-bind", "/run/user/1000/pulse/native", flatpak_view.SANDBOX_PULSE])
        command = ["/usr/bin/bwrap", "--args", str(descriptor), "--", "notes"]
        try:
            with mock.patch.object(flatpak_view, "_session_environment", side_effect=OSError("no session")), \
                    mock.patch.object(os, "execve") as execve:
                flatpak_view.main(["--app", APP, "--instance", "3", "--", *command])
        finally:
            os.close(descriptor)
        self.assertEqual(execve.call_args[0][1], ["/usr/bin/bwrap", "--args", str(descriptor), "--ro-bind", "/dev/null",
                                                  flatpak_view.SANDBOX_PULSE, "--", "notes"])

    def test_not_started_for_an_application_nothing_is_planned(self):
        with mock.patch.object(os, "execve", side_effect=SystemExit(0)) as execve, mock.patch.object(os, "fork") as fork:
            with self.assertRaises(SystemExit):
                flatpak_view.main(["--args", "7", "--", "sh"])
        fork.assert_not_called()
        self.assertEqual(execve.call_args[0][1], [flatpak_view.BWRAP, "--args", "7", "--", "sh"])

    def test_a_late_or_broken_plan_is_ignored(self):
        self.assertIsNone(flatpak_view._read_plan(_pipe_with(b"not json"), 1))
        self.assertIsNone(flatpak_view._read_plan(_pipe_with(b'{"keeper": "5", "extra": []}'), 1))
        self.assertIsNone(flatpak_view._read_plan(_pipe_with(b'{"keeper": 5, "extra": [1]}'), 1))
        read, write = os.pipe()
        try:
            self.assertIsNone(flatpak_view._read_plan(read, 0.05))
        finally:
            os.close(write)

    def test_the_keeper_is_joined_only_when_it_is_the_keeper(self):
        with mock.patch.object(os, "pidfd_open", return_value=os.open("/", os.O_RDONLY)), \
                mock.patch.object(Path, "read_text", return_value="0::/user.slice/app.slice/other.service\n"), \
                mock.patch.object(os, "setns") as setns:
            with self.assertRaises(OSError):
                flatpak_view.join_keeper(4321)
        setns.assert_not_called()


def _pipe_with(data: bytes) -> int:
    read, write = os.pipe()
    os.write(write, data)
    os.close(write)
    return read


class Refusal(unittest.TestCase):
    AVC = ('audit(1795314309.311:2375): avc:  denied  { read } for  pid=8768 comm="notes" name="Documents" dev="tmpfs" '
           'ino=337 scontext=unconfined_u:unconfined_r:unconfined_t:s0-s0:c0.c1023 '
           'tcontext=unconfined_u:object_r:luma_application.refused:s0 tclass=dir permissive=0')

    def test_person_domain_refusal_is_a_flatpak_one(self):
        self.assertEqual(refusal_watch.parse(self.AVC), {"pid": "8768", "folder": "Documents", "domain": "flatpak",
                                                         "permissions": "read"})
        self.assertIsNone(refusal_watch.parse(self.AVC.replace("unconfined_t", "init_t")))

    def test_named_by_scope(self):
        self.assertEqual(app_identity.flatpak_scope_id("app-flatpak-org.example.Notes-4521.scope"), APP)
        self.assertEqual(app_identity.flatpak_scope_id("app-flatpak-org.example.my-app-9.scope"), "org.example.my-app")
        for leaf in ("app-flatpak-Notes-4521.scope", "app-luma-deb-x-1.scope", "app-flatpak-org.example.Notes.scope",
                     "session-2.scope", ""):
            self.assertEqual(app_identity.flatpak_scope_id(leaf), "", leaf)
        with mock.patch.object(refusal_watch, "scope_leaf", return_value="app-flatpak-org.example.Notes-4521.scope"):
            self.assertEqual(refusal_watch.flatpak_app("8768"), APP)
        with mock.patch.object(refusal_watch, "scope_leaf", return_value="app-gnome-org.gnome.Nautilus-9.scope"):
            self.assertEqual(refusal_watch.flatpak_app("8768"), "")

    def test_session_takes_the_flatpak_id_only_when_valid(self):
        self.assertEqual(app_permissions._refused_app({"flatpak": APP, "folder": "Documents"}), APP)
        self.assertEqual(app_permissions._refused_app({"flatpak": "../x", "folder": "Documents"}), "")
        self.assertEqual(app_permissions._refused_app({"flatpak": "org.projectluma.Installed.deb-x", "folder": "D"}), "")


class HostStubRoot(unittest.TestCase):
    """$XDG_RUNTIME_DIR/luma-refused left by an earlier installer, itself labelled as a stub."""

    def test_its_avc_is_never_a_refusal(self):
        avc = Refusal.AVC.replace('name="Documents"', 'name="luma-refused"')
        self.assertIsNone(refusal_watch.parse(avc))
        event = {"flatpak": APP, "folder": "luma-refused"}
        self.assertIsNone(app_permissions._offered_refusal(event, ["Documents", "Music"]))
        self.assertEqual(app_permissions._offered_refusal({"flatpak": APP, "folder": "Documents"}, ["Documents"]),
                         (APP, "Documents"))

    def test_a_labelled_root_is_never_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "luma-refused"
            (root / "Documents").mkdir(parents=True)
            with mock.patch.object(permission_views, "runtime_dir", return_value=Path(directory)), \
                    mock.patch.object(permission_views, "_refused_label", side_effect=lambda path: path == root), \
                    mock.patch.object(permission_views.os, "scandir", side_effect=AssertionError("read")), \
                    mock.patch.object(permission_views.os, "rmdir", side_effect=AssertionError("removed")):
                permission_views.remove_host_stubs()
            self.assertTrue((root / "Documents").is_dir())

    def test_labelled_stubs_stay_and_plain_leftovers_go(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "luma-refused"
            (root / "Documents").mkdir(parents=True)
            (root / "Music").mkdir()
            labelled = root / "Documents"
            with mock.patch.object(permission_views, "runtime_dir", return_value=Path(directory)), \
                    mock.patch.object(permission_views, "_refused_label", side_effect=lambda path: path == labelled):
                permission_views.remove_host_stubs()
            self.assertEqual(sorted(entry.name for entry in root.iterdir()), ["Documents"])
            (root / "Documents").rmdir()
            with mock.patch.object(permission_views, "runtime_dir", return_value=Path(directory)):
                permission_views.remove_host_stubs()
            self.assertFalse(root.exists())

    def test_the_label_is_read_with_getattr_only(self):
        label = b"unconfined_u:object_r:luma_application.refused:s0\0"
        with mock.patch.object(permission_views.os, "getxattr", return_value=label, create=True) as getxattr:
            self.assertTrue(permission_views._refused_label(Path("/run/user/1000/luma-refused")))
        getxattr.assert_called_with(Path("/run/user/1000/luma-refused"), "security.selinux", follow_symlinks=False)
        with mock.patch.object(permission_views.os, "getxattr", side_effect=OSError(61, "no label"), create=True):
            self.assertFalse(permission_views._refused_label(Path("/x")))


class Live(unittest.TestCase):
    def test_a_change_reaches_running_starts_and_the_next_one(self):
        model = app_permissions.Permissions(app_permissions.MemoryStore())
        with mock.patch.object(app_permissions, "installed_records", return_value={}), \
                mock.patch("luma_installer.flatpak_permissions.apply") as override, \
                mock.patch.object(permission_views, "apply_running") as running:
            model.apply = app_permissions.applier(model)
            model.set_folder(APP, "Documents", True)
        override.assert_called_with(APP, "folders", ["Documents"])
        running.assert_called_with(APP, {"Documents"})


class KeeperStubs(unittest.TestCase):
    """Per-application, read-only stubs in a real keeper namespace (as luma-app-views.service makes it)."""

    def test_each_application_its_own_read_only_stub(self):
        import shutil
        import subprocess
        import sys
        import textwrap
        required = os.environ.get("LUMA_REQUIRE_FLATPAK_E2E") == "1"
        if not (sys.platform.startswith("linux") and shutil.which("unshare")):
            if required:
                self.fail("unshare is needed for the keeper test")
            self.skipTest("needs Linux and unshare")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "home/Documents").mkdir(parents=True)
            (root / "home/Documents/f").write_text("x")
            (root / "run").mkdir(mode=0o700)
            script = textwrap.dedent("""
                import errno, json, os, subprocess, time
                from luma_installer import permission_views as v
                keeper = subprocess.Popen(["unshare", "--user", "--map-current-user", "--mount", "--propagation",
                                           "shared", "sleep", "60"])
                for _ in range(100):
                    if os.readlink(f"/proc/{keeper.pid}/ns/mnt") != os.readlink("/proc/self/ns/mnt"):
                        break
                    time.sleep(0.02)
                v._is_keeper = lambda pid: True
                v._enter(keeper.pid)
                out = {}
                for app in ("org.example.A", "org.example.B"):
                    view = v.View(app, "1", set())
                    entries = view.entries()
                    v.sync(entries)
                    path = entries[0]["view"]
                    out[app] = {"stub": entries[0]["stub"], "listing": None, "chmod": None}
                    try:
                        os.chmod(path, 0o777)
                        out[app]["chmod"] = "changed"
                    except OSError as error:
                        out[app]["chmod"] = errno.errorcode.get(error.errno, str(error.errno))
                    v.sync([dict(entries[0], granted=True)])
                    out[app]["granted"] = os.listdir(path)
                    v.sync([dict(entries[0], granted=False)])
                    try:
                        out[app]["revoked"] = os.listdir(path)
                    except OSError as error:
                        out[app]["revoked"] = errno.errorcode.get(error.errno, str(error.errno))
                print(json.dumps(out))
                keeper.kill()
            """)
            env = {**os.environ, "HOME": str(root / "home"), "XDG_RUNTIME_DIR": str(root / "run"),
                   "PYTHONPATH": str(Path(permission_views.__file__).resolve().parent.parent)}
            done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=60)
            if done.returncode:
                if required:
                    self.fail(f"keeper test could not run: {done.stderr[-500:]}")
                self.skipTest(f"no user namespace here: {done.stderr[-200:]}")
            out = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertNotEqual(out["org.example.A"]["stub"], out["org.example.B"]["stub"])
            for app in ("org.example.A", "org.example.B"):
                self.assertEqual(out[app]["chmod"], "EROFS")  # nothing in a sandbox can change its stub
                self.assertEqual(out[app]["granted"], ["f"])
                self.assertIn(out[app]["revoked"], (["f"][:0], "EACCES"))


if __name__ == "__main__":
    unittest.main()
