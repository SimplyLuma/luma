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

from gi.repository import Gio, GLib

from luma_installer import app_media_ask, app_permissions, app_sound, package_access, session_boundary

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
        self.assertIn('before = { "linking/find-defined-target", "luma/app-audio/portal-remote-targets" }', script)
        self.assertIn('client:send_error (node ["bound-id"], -13', script)
        self.assertIn("node:request_destroy ()", script)
        self.assertIn('before = "client/find-config-access"', script)

    def test_an_application_never_asked_is_asked_not_refused(self):
        script = code("application-sound.lua")
        # Microphones stay listed until the person says no; the native socket (no ID) never sees them.
        self.assertIn("return listed (app) and Perm.RX or Perm.NONE", script)
        self.assertIn('return listed (app) and "rx" or "-"', script)
        self.assertNotIn("allowed (app) and Perm.RX", script)
        self.assertIn('if app == nil then\n    return "no"', script)
        # The first recording is held, the metadata asks, an answer rescans, silence refuses.
        self.assertIn("if app ~= nil and answer (app) == nil then\n      hold (client, node, kind, app)", script)
        self.assertIn('asks = ImplMetadata ("luma-application-asks")', script)
        self.assertIn('source:call ("schedule-rescan", "linking")', script)
        self.assertIn("Core.timeout_add (ASK_WAIT", script)
        self.assertIn('"the microphone permission could not be asked"', script)
        self.assertIn("held [node [\"bound-id\"]] == nil", script)  # a held recording is not withdrawn


@unittest.skipUnless(shutil.which("rpmlua"), "no Lua (rpmlua) in this environment")
class Connections(unittest.TestCase):
    """The stored microphone answer on every way an application reaches PipeWire, for both WirePlumbers."""

    def world(self, version, *answers):
        done = subprocess.run(["rpmlua", str(Path(__file__).with_name("application_sound_world.lua")),
                               str(DATA / "application-sound.lua"), version, *answers],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        facts = dict(line.split("\t") for line in done.stdout.splitlines())
        self.assertIn("sees.portal.microphone", facts, done.stderr)
        return facts

    def each(self, *answers):
        return [self.world(version, *answers) for version in ("0.5.18", "0.5.14")]

    def test_off_holds_on_every_connection(self):
        for facts in self.each("no"):
            for client in ("portal", "share", "unnamed", "flatpak", "manager"):
                self.assertEqual(facts[f"sees.{client}.microphone"], "-", client)
                self.assertEqual(facts[f"sees.{client}.links"], "-", client)
                self.assertEqual(facts[f"links.{client}"], "false", client)
                self.assertEqual(facts[f"open.{client}-own-link"], "false", client)
                self.assertEqual(facts[f"open.{client}-own-sound"], "true", client)
            # It cannot give itself another view.
            self.assertEqual(facts["sees.flatpak.itself"], "rx")
            self.assertEqual(facts["sees.manager.itself"], "rx")

    def test_switching_off_ends_what_is_open(self):
        for facts in self.each("yes", "no"):
            for client in ("portal", "flatpak", "manager"):
                self.assertEqual(facts[f"open.{client}"], "false", client)
                self.assertEqual(facts[f"open.{client}-own-link"], "false", client)
                self.assertEqual(facts[f"open.{client}-own-sound"], "true", client)
                self.assertEqual(facts[f"sees.{client}.microphone"], "-", client)

    def test_switching_on_again_gives_everything_back(self):
        for facts in self.each("no", "yes"):
            for client, given in (("flatpak", "rx"), ("manager", "all")):
                self.assertEqual(facts[f"sees.{client}.microphone"], given, client)
                self.assertEqual(facts[f"sees.{client}.links"], given, client)
                self.assertEqual(facts[f"links.{client}"], "true", client)

    def test_cameras_playback_and_shared_sound_stay(self):
        for answers in (("no",), ("yes",), ("yes", "no"), ("-",)):
            for facts in self.each(*answers):
                self.assertEqual(facts["sees.portal.camera"], "all")
                self.assertEqual(facts["links.video"], "true")
                self.assertEqual(facts["open.shared"], "true")
                self.assertEqual(facts["links.shared"], "true")
                self.assertEqual(facts["sees.flatpak.output"], "rx")
                self.assertEqual(facts["sees.flatpak.streams"], "rx")

    def test_outside_a_sandbox_nothing_changes(self):
        for facts in self.each("yes", "no"):
            for client in ("person", "host"):
                self.assertEqual(facts[f"open.{client}"], "true", client)
                self.assertEqual(facts[f"open.{client}-own-link"], "true", client)
                self.assertEqual(facts[f"links.{client}"], "true", client)
            self.assertEqual(facts["sees.person.microphone"], "all")


class Ask(unittest.TestCase):
    class Connection:
        def __init__(self):
            self.calls = []

        def call(self, name, path, interface, method, parameters, *rest):
            self.calls.append((name, path, interface, method, parameters.unpack(), rest[-1]))

    def setUp(self):
        self.model = app_permissions.Permissions(app_permissions.MemoryStore())
        self.withdrawn = []
        self.connection = self.Connection()
        self.asker = app_media_ask.Asker(self.model, self.connection, backends_=lambda: ["org.example.Portal"],
                                         withdraw=self.withdrawn.append, name=lambda app: "Recorder")

    def rows(self):
        return self.model.store.lookup("devices", "microphone")

    def test_metadata_batches(self):
        def batch(*entries, name="luma-application-asks"):
            return [{"id": 51, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": name},
                     "metadata": [{"subject": subject, "key": key, "type": "Spa:String:JSON", "value": value}
                                  for subject, key, value in entries]}]
        self.assertEqual(app_media_ask.asks_in(batch((0, APP, {"what": "microphone"}))), [(APP, "microphone")])
        self.assertEqual(app_media_ask.asks_in(batch((0, APP, '{"what":"microphone"}'))), [(APP, "microphone")])
        self.assertEqual(app_media_ask.asks_in(batch((0, "../x", {"what": "microphone"}), (1, APP, {"what": "microphone"}),
                                                     (0, APP, {"what": "files"}), (0, APP, "not json"))), [])
        self.assertEqual(app_media_ask.asks_in(batch((0, APP, {"what": "microphone"}), name="default")), [])
        self.assertEqual(app_media_ask.asks_in([{"id": 48, "info": None}]), [])
        self.assertEqual(app_media_ask.asks_in(None), [])

    def test_backends_follow_the_portal_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "portals").mkdir()
            for name, interfaces in (("gnome", "org.freedesktop.impl.portal.Access;"), ("gtk", "org.freedesktop.impl.portal.Access;"),
                                     ("luma", "org.freedesktop.impl.portal.Settings;")):
                (root / "portals" / f"{name}.portal").write_text(
                    f"[portal]\nDBusName=org.freedesktop.impl.portal.desktop.{name}\nInterfaces={interfaces}\n")
            (root / "gnome-portals.conf").write_text("[preferred]\ndefault=gtk;gnome;\n")
            self.assertEqual(app_media_ask.backends((root,), "GNOME"), ["org.freedesktop.impl.portal.desktop.gtk",
                                                                        "org.freedesktop.impl.portal.desktop.gnome"])

    def test_one_dialog_naming_the_application_then_the_answer_is_stored(self):
        self.asker.request(APP, "microphone")
        self.asker.request(APP, "microphone")  # a second stream while the dialog is up
        self.assertEqual(len(self.connection.calls), 1)
        name, path, interface, method, parameters, _done = self.connection.calls[0]
        self.assertEqual((name, path, interface, method), ("org.example.Portal", "/org/freedesktop/portal/desktop",
                                                            "org.freedesktop.impl.portal.Access", "AccessDialog"))
        self.assertEqual(parameters[1], APP)
        self.assertEqual(parameters[3], "Allow Recorder to use the microphone?")
        self.asker.finish(APP, "microphone", 0)
        self.assertEqual(self.rows()[APP], ["yes"])
        self.asker.finish("org.example.No", "microphone", 1)
        self.assertEqual(self.rows()["org.example.No"], ["no"])

    def test_lumas_own_apps_are_granted_without_a_dialog(self):
        with mock.patch("luma_installer.flatpak_guard.luma_origin", return_value=True):
            self.asker.request("org.projectluma.VoiceMemos", "microphone")
            # A third-party app on the same remote is still asked.
            self.asker.request(APP, "microphone")
        self.assertEqual(self.rows()["org.projectluma.VoiceMemos"], ["yes"])
        self.assertEqual(self.withdrawn, ["org.projectluma.VoiceMemos"])
        self.assertEqual([call[4][1] for call in self.connection.calls], [APP])

    def test_a_luma_name_from_elsewhere_is_asked(self):
        with mock.patch("luma_installer.flatpak_guard.luma_origin", return_value=False):
            self.asker.request("org.projectluma.VoiceMemos", "microphone")
        self.assertEqual(len(self.connection.calls), 1)
        self.assertNotIn("org.projectluma.VoiceMemos", self.rows())

    def test_a_stored_answer_is_never_asked_again(self):
        self.model.set_device(APP, "microphone", False)
        self.asker.request(APP, "microphone")
        self.assertEqual(self.connection.calls, [])
        self.assertEqual(self.rows()[APP], ["no"])

    def test_no_dialog_withdraws_the_ask(self):
        app_media_ask.Asker(self.model, self.connection, backends_=lambda: [], withdraw=self.withdrawn.append,
                            name=str).request(APP, "microphone")
        self.assertEqual(self.withdrawn, [APP])
        self.asker.request(APP, "microphone")
        self.asker.finish(APP, "microphone", None)  # the call failed
        self.assertEqual(self.withdrawn, [APP, APP])
        self.assertNotIn(APP, self.rows())
        self.asker.request(APP, "microphone")  # asked again next time
        self.assertEqual(len(self.connection.calls), 2)

    def test_withdrawing_deletes_the_key(self):
        calls = []
        app_media_ask.withdraw_ask(APP, runner=lambda argv, **_: calls.append(argv))
        self.assertEqual(calls, [["pw-metadata", "-n", "luma-application-asks", "-d", "0", APP]])

    def test_the_watcher_hands_asks_to_the_main_loop(self):
        seen = []
        dump = json.dumps([{"id": 51, "props": {"metadata.name": "luma-application-asks"},
                            "metadata": [{"subject": 0, "key": APP, "value": {"what": "microphone"}}]}], indent=2)
        script = 'printf "%s\\n" "$1"; exec sleep 30'
        app_media_ask.watch(self.asker, command=("sh", "-c", script, "sh", dump), idle=lambda *found: seen.append(found))
        for _ in range(100):
            if seen:
                break
            time.sleep(0.05)
        self.assertEqual(seen, [(APP, "microphone")])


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

    def test_calls_and_recorders_use_it_by_what_they_are(self):
        self.assertIn("microphone", app_permissions.plan(categories=["Network", "Telephony"])["uses"])
        self.assertIn("microphone", app_permissions.plan(categories=["AudioVideo", "Recorder"])["uses"])
        self.assertNotIn("microphone", app_permissions.plan(categories=["Audio", "Player", "Music"])["uses"])

    def test_install_allows_what_it_asked_for_unless_answered(self):
        model = app_permissions.Permissions(app_permissions.MemoryStore())
        model.install(APP, {"files": {"level": "chooser"}, "uses": ["microphone"]})
        self.assertEqual(model.store.lookup("devices", "microphone")[APP], ["yes"])
        model.set_device("other", "microphone", False)
        model.install("other", {"files": {"level": "chooser"}, "uses": ["microphone"]})
        self.assertEqual(model.store.lookup("devices", "microphone")["other"], ["no"])
        model.install("quiet", {"files": {"level": "chooser"}, "uses": []})
        self.assertNotIn("quiet", model.store.lookup("devices", "microphone"))


class Migration(unittest.TestCase):
    def test_once_keeps_it_for_what_records_and_never_overrides_an_answer(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"XDG_STATE_HOME": folder}):
            model = app_permissions.Permissions(app_permissions.MemoryStore())
            model.set_device("org.example.Said.No", "microphone", False)
            records = {APP: {"format": "deb"}, "org.projectluma.Installed.editor": {"format": "deb"},
                       "org.projectluma.Installed.chat": {"format": "rpm"}}
            flatpaks = {"org.example.Recorder": {"format": "flatpak"}, "org.example.Quiet": {"format": "flatpak"},
                        "org.example.Said.No": {"format": "flatpak"}}
            sockets = {"org.example.Recorder": (["pulseaudio"], []), "org.example.Quiet": (["wayland"], []),
                       "org.example.Said.No": (["pulseaudio"], [])}
            categories = {"org.projectluma.Installed.chat": ["Network", "InstantMessaging"]}
            model.store.set(app_permissions.TABLE, "uses", APP, ["microphone"])
            allowed = app_sound.migrate(model, records=records, flatpaks=flatpaks, metadata=sockets.__getitem__,
                                        categories=lambda app, _record: categories.get(app, []))
            self.assertEqual(sorted(allowed), sorted([APP, "org.projectluma.Installed.chat", "org.example.Recorder"]))
            rows = model.store.lookup("devices", "microphone")
            self.assertEqual(rows["org.example.Said.No"], ["no"])
            self.assertNotIn("org.example.Quiet", rows)
            self.assertNotIn("org.projectluma.Installed.editor", rows)
            self.assertEqual(app_sound.migrate(model, records=records, flatpaks=flatpaks, metadata=sockets.__getitem__,
                                               categories=lambda *_: []), [])

    def test_recorders_are_found_in_saved_stream_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            state, pulse = Path(folder) / "wireplumber", Path(folder) / "pulse"
            state.mkdir()
            pulse.mkdir()
            (state / "stream-properties").write_text(
                'Input/Audio:application.name:Claude={"mute":false}\n'
                'Input/Audio:application.name:Google\\sChrome\\sinput={"mute":false}\n'
                'Input/Audio:application.id:org.example.Recorder={"volume":1.0}\n'
                'Output/Audio:application.name:Player={"volume":1.0}\n')
            (pulse / "abc-stream-volumes.tdb").write_bytes(b"\x00junksource-output-by-application-name:Voice Memo\x00x")
            self.assertEqual(app_sound.recorded_names(state, pulse),
                             {"Claude", "Google Chrome input", "org.example.Recorder", "Voice Memo"})

    def test_a_second_pass_keeps_real_recorders_where_the_first_already_ran(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"XDG_STATE_HOME": folder}):
            (Path(folder) / "luma").mkdir()
            (Path(folder) / app_sound.MIGRATED).write_text("\n")
            model = app_permissions.Permissions(app_permissions.MemoryStore())
            claude = "org.projectluma.Installed.deb-claude-desktop-b251a0224a86"
            model.set_device("org.projectluma.Installed.said-no", "microphone", False)
            model.set_device("org.example.Kept", "microphone", True)
            model.record_use("org.projectluma.Installed.dictation", "microphone")
            records = {claude: {"format": "deb"}, "org.projectluma.Installed.said-no": {"format": "deb"},
                       "org.projectluma.Installed.editor": {"format": "deb"},
                       "org.projectluma.Installed.dictation": {"format": "rpm"}}
            flatpaks = {"org.example.Recorder": {"format": "flatpak"}, "org.example.Kept": {"format": "flatpak"}}
            names = {claude: ["Claude", "deb-claude-desktop-b251a0224a86"], "org.projectluma.Installed.said-no": ["Claude"],
                     "org.projectluma.Installed.editor": ["Editor"], "org.example.Recorder": ["Recorder"]}
            allowed = app_sound.migrate(model, records=records, flatpaks=flatpaks,
                                        recorded=lambda: {"Claude", "org.example.Recorder", "Chromium input"},
                                        names=lambda app, _record: names.get(app, []),
                                        metadata=lambda _app: self.fail("the first pass ran already"))
            self.assertEqual(sorted(allowed), sorted([claude, "org.example.Recorder",
                                                      "org.projectluma.Installed.dictation"]))
            rows = model.store.lookup("devices", "microphone")
            self.assertEqual(rows["org.projectluma.Installed.said-no"], ["no"])
            self.assertEqual(rows["org.example.Kept"], ["yes"])
            self.assertNotIn("org.projectluma.Installed.editor", rows)
            self.assertEqual((Path(folder) / app_sound.MIGRATED_RECORDERS).read_text().split(), sorted(allowed, key=allowed.index))
            self.assertEqual(app_sound.migrate(model, records=records, flatpaks=flatpaks, recorded=lambda: {"Editor"},
                                               names=lambda app, _record: names.get(app, [])), [])

    def test_a_store_that_does_not_answer_changes_nothing(self):
        for failing in (("devices", "microphone"), (app_permissions.TABLE, "uses"), (app_permissions.TABLE, "used")):
            for first_ran in (False, True):
                if first_ran and failing[1] == "uses":
                    continue  # only the first pass reads it
                with self.subTest(failing=failing, first_ran=first_ran), tempfile.TemporaryDirectory() as folder, \
                        patch.dict(os.environ, {"XDG_STATE_HOME": folder}):
                    (Path(folder) / "luma").mkdir()
                    if first_ran:
                        (Path(folder) / app_sound.MIGRATED).write_text("")
                    store = app_permissions.PortalStore(bus=mock.Mock())
                    saved = {("devices", "microphone"): {"org.example.Said.No": ["no"]}}
                    answers = {"fail": True}

                    def call(method, arguments, _reply):
                        key = tuple(arguments.unpack())[:2]
                        if method == "SetPermission":
                            _table, _create, entry, app, values = arguments.unpack()
                            saved.setdefault((_table, entry), {})[app] = values
                            return None
                        if answers["fail"] and key == failing:
                            raise GLib.Error.new_literal(Gio.io_error_quark(), "Timeout was reached", Gio.IOErrorEnum.TIMED_OUT)
                        if key not in saved:
                            raise Gio.DBusError.new_for_dbus_error("org.freedesktop.portal.Error.NotFound", "No entry")
                        return GLib.Variant("(a{sas}v)", (saved[key], GLib.Variant("y", 0)))

                    store._call = call
                    model = app_permissions.Permissions(store)
                    flatpaks = {"org.example.Said.No": {"format": "flatpak"}, "org.example.Recorder": {"format": "flatpak"}}
                    run = lambda: app_sound.migrate(model, records={}, flatpaks=flatpaks,  # noqa: E731
                                                    metadata=lambda _app: (["pulseaudio"], []),
                                                    recorded=lambda: set(flatpaks), names=lambda *_: [])
                    run()
                    self.assertEqual(saved[("devices", "microphone")]["org.example.Said.No"], ["no"])
                    self.assertFalse((Path(folder) / app_sound.MIGRATED_RECORDERS).exists())
                    answers["fail"] = False  # the next sign-in
                    run()
                    self.assertEqual(saved[("devices", "microphone")], {"org.example.Said.No": ["no"],
                                                                         "org.example.Recorder": ["yes"]})
                    self.assertTrue((Path(folder) / app_sound.MIGRATED_RECORDERS).exists())

    def test_names_come_from_the_launcher_not_the_capsule_launcher(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"XDG_DATA_HOME": folder}):
            applications = Path(folder) / "applications"
            applications.mkdir()
            (applications / f"{APP}.desktop").write_text(
                "[Desktop Entry]\nName=Claude\nExec=/usr/bin/luma-capsule-launch deb-x %U\n"
                "StartupWMClass=com.anthropic.Claude\n[Desktop Action x]\nName=Uninstall\n")
            names = app_sound.application_names(APP, {"name": "claude-desktop"})
            self.assertIn("Claude", names)
            self.assertIn("claude-desktop", names)
            self.assertNotIn("luma-capsule-launch", names)
            self.assertNotIn("Uninstall", names)

    def test_the_unit_runs_until_the_second_pass_is_done(self):
        self.assertIn("ConditionPathExists=!%S/luma/application-sound-2", text("luma-application-sound-migrate.service"))


@unittest.skipUnless(all(shutil.which(tool) for tool in ("pipewire", "pw-dump", "pactl")),
                     "needs pipewire, pw-dump and pactl")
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


if __name__ == "__main__":
    unittest.main()
