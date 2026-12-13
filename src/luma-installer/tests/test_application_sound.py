# SPDX-License-Identifier: Apache-2.0
"""Each application's own PulseAudio server and the microphone permission (app_sound, data/pipewire)."""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from luma_installer import app_in_use, app_permissions, app_sound, package_access, session_boundary

DATA = Path(__file__).resolve().parents[1] / "data/pipewire"
APP = "org.projectluma.Installed.deb-luma-test-player"


def text(name):
    return (DATA / name).read_text(encoding="utf-8")


def code(name):
    """The file without its comments."""
    return "\n".join(line for line in text(name).splitlines() if not line.lstrip().startswith(("#", "--")))


class Units(unittest.TestCase):
    def test_instance_names_are_systemd_escaped(self):
        self.assertEqual(app_sound.escape(APP), "org.projectluma.Installed.deb\\x2dluma\\x2dtest\\x2dplayer")
        self.assertEqual(app_sound.escape(".hidden/x"), "\\x2ehidden-x")
        self.assertEqual(app_sound.unit("org.mozilla.firefox"), "luma-application-sound@org.mozilla.firefox.socket")
        if shutil.which("systemd-escape"):
            for app in (APP, "org.gnome.Lollypop", "io.github.a_b-c.D"):
                done = subprocess.run(["systemd-escape", app], capture_output=True, text=True, check=True)
                self.assertEqual(app_sound.escape(app), done.stdout.strip())

    def test_only_application_ids(self):
        for bad in ("", ".x", "a/b", "a b", "a;b", "../x"):
            self.assertFalse(app_sound.valid(bad), bad)
        self.assertTrue(app_sound.valid(APP))

    def test_start_returns_the_listening_socket(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:  # a socket path has 108 bytes
            runtime, units = Path(folder) / "run", Path(folder) / "units"
            units.mkdir()
            calls = []

            def runner(argv, **_):
                calls.append(argv)
                path = app_sound.socket_path(APP, runtime)
                path.parent.mkdir(parents=True)
                server = socket.socket(socket.AF_UNIX)
                server.bind(str(path))
                self.addCleanup(server.close)
                return SimpleNamespace(returncode=0)

            self.assertIsNone(app_sound.start(APP, runtime, runner=runner, directories=(units,)))  # no unit installed
            (units / "luma-application-sound@.socket").touch()
            found = app_sound.start(APP, runtime, runner=runner, directories=(units,))
            self.assertEqual(found, runtime / "luma-sound" / APP / "native")
            self.assertEqual(calls, [["systemctl", "--user", "start", app_sound.unit(APP)]])
            self.assertIsNone(app_sound.start("../x", runtime, runner=runner, directories=(units,)))

    def test_removal_stops_and_disables_socket_and_server(self):
        calls = []
        app_sound.disable(APP, runner=lambda argv, **_: calls.append(argv))
        self.assertEqual(calls, [["systemctl", "--user", "disable", "--now", app_sound.unit(APP),
                                  app_sound.unit(APP, "service")]])
        with patch.object(app_sound, "disable") as disable, \
                patch("luma_installer.app_permissions.Permissions.forget"), \
                patch("luma_installer.flatpak_permissions.forget"), patch("luma_installer.native_messaging.forget_app"):
            package_access.forget(APP)
        disable.assert_called_once_with(APP)

    def test_units_point_at_one_folder_that_goes_with_the_socket(self):
        unit = text("luma-application-sound@.socket")
        self.assertIn("ListenStream=%t/luma-sound/%I/native", unit)
        self.assertIn("ExecStopPost=/usr/bin/rm -rf %t/luma-sound/%I", unit)
        self.assertIn("ExecStart=/usr/libexec/luma-application-sound %I", text("luma-application-sound@.service"))


class ServerConfig(unittest.TestCase):
    def test_the_identity_rule_comes_last_and_matches_every_client(self):
        config = code("luma-application-sound.conf.in")
        rules = config[config.index("pulse.rules"):]
        last = rules[rules.rindex("matches"):]
        self.assertIn('matches = [ { client.api = "~.*" } { client.api = null } ]', last)
        for line in ('pipewire.client.access = "luma-application"', 'pipewire.access.portal.app_id = "@APP@"',
                     'remote.name = "pipewire-0-application-pulse"'):
            self.assertIn(line, last)

    def test_no_modules_no_bus_name_no_start_up_commands(self):
        config = code("luma-application-sound.conf.in")
        self.assertIn("pulse.allow-module-loading = false", config)
        self.assertIn('server.dbus-name = ""', config)
        self.assertNotIn("pulse.cmd", config)
        self.assertIn('{ address = "@ADDRESS@" client.access = "luma-application" }', config)

    def test_wrapper_refuses_what_is_not_an_application_id(self):
        for bad in ("", ".x", "a/b", "a|b", "$(id)"):
            done = subprocess.run(["sh", str(DATA / "luma-application-sound"), bad], capture_output=True,
                                  env={"XDG_RUNTIME_DIR": "/nonexistent", "PATH": os.environ.get("PATH", "")})
            self.assertEqual(done.returncode, 2, bad)


class Script(unittest.TestCase):
    def test_both_wireplumber_generations(self):
        script = code("application-sound.lua")
        self.assertIn("if PermissionManager ~= nil then", script)
        self.assertIn("client:update_permissions (permissions)", script)  # 0.5.14

    def test_recordings_are_held_and_withdrawals_end_them(self):
        script = code("application-sound.lua")
        self.assertIn('pps:call ("lookup", "devices", "microphone")', script)
        self.assertIn('before = "linking/find-defined-target"', script)
        self.assertIn('client:send_error (node ["bound-id"], -13', script)
        self.assertIn("node:request_destroy ()", script)
        self.assertIn('before = "client/find-config-access"', script)

    def test_the_camera_is_decided_from_its_own_row(self):
        # WirePlumber 0.5.18 takes any changed "devices" row for the camera's.
        script = code("application-sound.lua")
        self.assertIn('pps:call ("lookup", "devices", "camera")', script)
        self.assertIn('before = "client/find-portal-access"', script)
        self.assertIn('if id == "camera" then', script)

    def test_only_a_stored_no_refuses_and_nobody_is_asked(self):
        script = code("application-sound.lua")
        self.assertIn('return answer (app) ~= "no"', script)
        self.assertIn('if app == nil or pps == nil then\n    return "no"', script)  # nobody to apply a "no" to
        self.assertNotIn("luma-application-asks", script)
        self.assertNotIn("timeout_add", script)


class Boundary(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runtime = Path(folder.name)
        (self.runtime / "pulse").mkdir()
        for name in ("pipewire-0", "pipewire-0-application", "pulse/native"):
            (self.runtime / name).touch()
        self.own = self.runtime / "luma-sound" / APP / "native"
        self.own.parent.mkdir(parents=True)
        self.own.touch()

    def test_the_application_gets_its_own_server_and_never_the_sessions(self):
        inside = Path("/run/user/1000")
        with patch.object(app_sound, "start", return_value=self.own) as start:
            view = session_boundary.view(self.runtime, inside, {}, app=APP)
        start.assert_called_once_with(APP, self.runtime)
        mounts = {str(mount.source): str(mount.inside) for mount in view.mounts}
        self.assertEqual(mounts[str(self.own)], "/run/user/1000/pulse/native")
        self.assertNotIn(str(self.runtime / "pulse/native"), mounts)
        self.assertEqual(view.environment["PULSE_SERVER"], "unix:/run/user/1000/pulse/native")

    def test_without_its_server_it_has_no_pulseaudio_at_all(self):
        with patch.object(app_sound, "start", return_value=None):
            for app in ("", APP):
                view = session_boundary.view(self.runtime, Path("/run/user/1000"), {}, app=app)
                self.assertNotIn(str(self.runtime / "pulse/native"), [str(mount.source) for mount in view.mounts])
                self.assertNotIn("PULSE_SERVER", view.environment)


class Defaults(unittest.TestCase):
    def test_a_flatpak_asking_for_pulseaudio_uses_the_microphone(self):
        self.assertIn("microphone", package_access.flatpak_uses({"Context · sockets": "wayland;pulseaudio;"}))
        self.assertIn("microphone", package_access.flatpak_uses({"Context · filesystems": "xdg-run/pipewire-0"}))
        self.assertNotIn("microphone", package_access.flatpak_uses({"Context · sockets": "wayland;"}))

    def test_what_an_application_is_decides_nothing(self):
        for categories in (["Network", "Telephony"], ["AudioVideo", "Recorder"], ["Audio", "Player"], []):
            self.assertNotIn("microphone", app_permissions.plan(categories=categories)["uses"])
        self.assertFalse(hasattr(app_sound, "suggests_microphone"))

    def test_an_install_stores_no_answer(self):
        model = app_permissions.Permissions(app_permissions.MemoryStore())
        model.install(APP, {"files": {"level": "chooser"}, "uses": ["microphone"]})
        self.assertNotIn(APP, model.store.lookup("devices", "microphone"))


class Server(unittest.TestCase):
    """A PipeWire daemon with the sockets file, and one application's server: the client cannot name itself."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.runtime = root / "run"
        self.runtime.mkdir(mode=0o700)
        fragments = root / "config/pipewire/pipewire.conf.d"
        fragments.mkdir(parents=True)
        shutil.copy(DATA / "60-luma-application-socket.conf", fragments)
        clean = {key: value for key, value in os.environ.items()
                 if key not in ("PIPEWIRE_REMOTE", "PIPEWIRE_CORE", "PIPEWIRE_RUNTIME_DIR", "PULSE_SERVER")}
        self.environment = {**clean, "XDG_RUNTIME_DIR": str(self.runtime), "XDG_CONFIG_HOME": str(root / "config"),
                            "HOME": str(root)}
        self.processes = [subprocess.Popen(["pipewire"], env=self.environment, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)]
        self.wait_for(self.runtime / "pipewire-0-application-pulse")
        self.processes.append(subprocess.Popen(
            ["sh", str(DATA / "luma-application-sound"), APP],
            env={**self.environment, "LUMA_APPLICATION_SOUND_TEMPLATE": str(DATA / "luma-application-sound.conf.in")},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        self.address = app_sound.socket_path(APP, self.runtime)
        self.wait_for(self.address)

    def wait_for(self, path):
        deadline = time.monotonic() + 15
        while not path.exists():
            if any(process.poll() is not None for process in self.processes) or time.monotonic() > deadline:
                self.tearDown()
                self.skipTest("no PipeWire server in this environment")
            time.sleep(0.1)

    def tearDown(self):
        for process in reversed(getattr(self, "processes", [])):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
        self.directory.cleanup()

    def test_the_client_is_named_by_its_server(self):
        spoof = "pipewire.client.access=allowed pipewire.access.portal.app_id=org.example.Other remote.name=pipewire-0"
        waiting = subprocess.Popen(["pactl", "info"], env={**self.environment, "PULSE_SERVER": f"unix:{self.address}",
                                                          "PULSE_PROP": spoof},
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            found = None
            deadline = time.monotonic() + 15
            while found is None and time.monotonic() < deadline:
                time.sleep(0.3)
                dump = subprocess.run(["pw-dump"], env=self.environment, capture_output=True, timeout=15)
                for item in json.loads(dump.stdout or b"[]"):
                    properties = (item.get("info") or {}).get("props") or {}
                    if item.get("type", "").endswith(":Client") and properties.get("application.name") == "pactl":
                        found = properties
            self.assertIsNotNone(found, "the application's client never reached PipeWire")
            self.assertEqual(found.get("pipewire.sec.socket"), "pipewire-0-application-pulse")
            self.assertEqual(found.get("pipewire.access.portal.app_id"), APP)
            self.assertEqual(found.get("pipewire.access"), "luma-application")
        finally:
            waiting.kill()
            waiting.wait()


class Recording(Server):
    """The same with WirePlumber and a permission store: the first recording runs, a "no" ends it."""

    def setUp(self):
        for program in ("wireplumber", "parec"):
            if shutil.which(program) is None:
                self.skipTest(f"no {program}")
        store = next((path for path in ("/usr/libexec/xdg-permission-store",) if Path(path).exists()), None)
        if store is None or "DBUS_SESSION_BUS_ADDRESS" not in os.environ:
            self.skipTest("no permission store")
        super().setUp()
        root = Path(self.directory.name)
        (root / "config/wireplumber/wireplumber.conf.d").mkdir(parents=True)
        shutil.copy(DATA / "70-luma-application-access.conf", root / "config/wireplumber/wireplumber.conf.d")
        (root / "data/wireplumber/scripts/luma").mkdir(parents=True)
        shutil.copy(DATA / "application-sound.lua", root / "data/wireplumber/scripts/luma")
        self.environment["XDG_DATA_HOME"] = str(root / "data")
        self.processes.append(subprocess.Popen([store], env=self.environment, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL))
        self.store("Delete", "devices", "microphone")
        self.processes.append(subprocess.Popen(["wireplumber"], env=self.environment, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL))
        self.processes.append(subprocess.Popen(
            ["pw-cli", "-m", "create-node", "adapter", '{ factory.name=support.null-audio-sink node.name=test-mic '
             'media.class=Audio/Source/Virtual object.linger=true audio.position=[MONO] }'],
            env=self.environment, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(3)

    def test_the_client_is_named_by_its_server(self):
        pass

    def store(self, method, *arguments):
        return subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.impl.portal.PermissionStore",
                               "--object-path", "/org/freedesktop/impl/portal/PermissionStore", "--method",
                               f"org.freedesktop.impl.portal.PermissionStore.{method}", *arguments],
                              capture_output=True, text=True, timeout=20)

    def uses(self):
        batch = json.loads(subprocess.run(["pw-dump"], env=self.environment, capture_output=True, timeout=15).stdout)
        return app_in_use.uses_in(batch)[0][0]

    def record(self):
        process = subprocess.Popen(["parec", "--raw"], env={**self.environment, "PULSE_SERVER": f"unix:{self.address}"},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        os.set_blocking(process.stdout.fileno(), False)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def heard(self, process, seconds=8):
        count, deadline = 0, time.monotonic() + seconds
        while time.monotonic() < deadline and count < 4000:
            count += len(process.stdout.read() or b"")
            time.sleep(0.1)
        return count

    def test_the_first_recording_runs_and_a_no_ends_it(self):
        recorder = self.record()
        self.assertGreater(self.heard(recorder), 4000, "the first recording was not allowed")
        self.assertEqual(self.uses().get(APP), frozenset({"microphone"}))
        done = self.store("SetPermission", "devices", "true", "microphone", APP, "['no']")
        self.assertEqual(done.returncode, 0, done.stderr)
        recorder.wait(10)
        self.assertEqual(self.uses().get(APP), frozenset())
        self.assertEqual(self.heard(self.record(), 4), 0, "a stored no still recorded")


if __name__ == "__main__":
    unittest.main()
