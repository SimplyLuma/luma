# SPDX-License-Identifier: Apache-2.0
"""An earlier "no" that stops an application is said once, and one click undoes it (app_blocked)."""
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import app_blocked, app_permissions

APP = "org.projectluma.Installed.deb-call-0123456789ab"
FLATPAK = "org.example.Call"
DATA = Path(__file__).resolve().parents[1] / "data"
T0 = 1_800_000_000


class Case(unittest.TestCase):
    def setUp(self):
        self.model = app_permissions.Permissions(app_permissions.MemoryStore())
        self.sent, self.shown, self.using = [], [], {APP, FLATPAK}
        self.clock, self.offline = 1000.0, set()

    def start(self):
        self.blocked = app_blocked.Blocked(self.model, self.shell, flatpak_off=lambda app: app in self.offline,
                                           monotonic=lambda: self.clock, now=lambda: T0 + self.clock)
        return self.blocked

    def shell(self, app, kind):
        self.sent.append((app, kind))
        if app in self.using:
            self.blocked.shown(app, kind)
            self.shown.append((app, kind))

    def answer(self, app, kind, allowed):
        """The person's answer, and the store's signal for it."""
        if kind == "network":
            self.model.set_network(app, allowed)
        else:
            self.model.set_device(app, kind, allowed)
        table, entry = app_blocked.row(kind)
        self.blocked.answers_changed(table, entry, self.model.store.lookup(table, entry))


class EarlierNo(Case):
    def test_told_once_a_day_for_each_kind(self):
        for kind in ("camera", "microphone", "location"):
            self.model.set_device(APP, kind, False)
        self.start()
        for _ in range(50):
            for kind in ("camera", "microphone", "location"):
                self.blocked.refused(APP, kind)
        self.assertEqual(self.shown, [(APP, "camera"), (APP, "microphone"), (APP, "location")])
        self.clock += app_blocked.DAY - 60
        self.blocked.refused(APP, "camera")
        self.assertEqual(len(self.shown), 3)
        self.clock += 61
        self.blocked.refused(APP, "camera")
        self.assertEqual(self.shown[3:], [(APP, "camera")])

    def test_not_now_is_respected_for_a_month(self):
        self.model.set_device(APP, "camera", False)
        self.model.set_device(APP, "microphone", False)
        self.start().refused(APP, "camera")
        self.blocked.answer(APP, "camera", False)
        self.clock += 2 * app_blocked.DAY
        self.start().refused(APP, "camera")  # the service was started again in between
        self.assertEqual(self.shown, [(APP, "camera")])
        self.blocked.refused(APP, "microphone")  # another kind is its own question
        self.assertEqual(self.shown, [(APP, "camera"), (APP, "microphone")])
        self.clock += app_blocked.DECLINED_FOR
        self.blocked.refused(APP, "camera")
        self.assertEqual(self.shown[2:], [(APP, "camera")])

    def test_a_new_no_is_not_silenced_by_an_old_not_now(self):
        self.model.set_device(APP, "camera", False)
        self.start().refused(APP, "camera")
        self.blocked.answer(APP, "camera", False)
        self.answer(APP, "camera", True)
        self.answer(APP, "camera", False)
        self.clock += 2 * app_blocked.DAY
        self.blocked.refused(APP, "camera")
        self.assertEqual(len(self.shown), 2)

    def test_a_restarted_service_remembers_what_it_said(self):
        self.model.set_device(APP, "camera", False)
        self.start().refused(APP, "camera")
        self.start().refused(APP, "camera")
        self.assertEqual(len(self.shown), 1)

    def test_not_for_a_no_given_seconds_ago(self):
        self.start()
        self.answer(APP, "camera", False)
        self.blocked.refused(APP, "camera")
        self.clock += 30
        self.blocked.refused(APP, "camera")
        self.assertEqual(self.shown, [])
        self.clock += 31  # and the day's one message was not used up
        self.blocked.refused(APP, "camera")
        self.assertEqual(self.shown, [(APP, "camera")])

    def test_a_no_whose_signal_has_not_arrived_is_new(self):
        self.start()
        self.model.set_device(APP, "microphone", False)
        self.blocked.refused(APP, "microphone")
        self.assertEqual(self.shown, [])

    def test_the_portal_writing_the_same_no_again_is_not_a_new_answer(self):
        self.model.set_device(APP, "location", False)  # location.c stores the row at every request
        self.start()
        self.blocked.answers_changed("location", "location", {APP: ["NONE", "0"]})
        self.blocked.refused(APP, "location")
        self.assertEqual(self.shown, [(APP, "location")])

    def test_what_the_shell_drops_is_not_counted_as_said(self):
        self.model.set_device(APP, "microphone", False)
        self.start()
        self.using = set()  # it asks in the background
        self.blocked.refused(APP, "microphone")
        self.assertEqual((self.sent, self.shown), ([(APP, "microphone")], []))
        self.using = {APP}
        self.blocked.refused(APP, "microphone")
        self.assertEqual(self.shown, [(APP, "microphone")])

    def test_only_a_stored_no(self):
        self.start()
        self.blocked.refused(APP, "camera")  # never asked
        self.model.set_device(APP, "camera", True)
        self.blocked.refused(APP, "camera")
        self.model.store.set("devices", "camera", APP, ["ask"])
        self.blocked.refused(APP, "camera")
        self.model.store.set("location", "location", APP, ["EXACT", "0"])
        self.blocked.refused(APP, "location")
        self.blocked.refused(APP, "speakers")
        self.blocked.refused("", "camera")
        self.assertEqual(self.shown, [])

    def test_answered_and_shown_only_when_there_is_something_to_say(self):
        self.model.set_device(APP, "camera", False)
        self.start()
        for kind in ("camera", "microphone"):
            with self.assertRaises(ValueError):
                self.blocked.answer(APP, kind, True)
        self.blocked.refused(APP, "camera")
        self.start().answer(APP, "camera", True)  # the service was started again under the card
        with self.assertRaises(ValueError):
            self.blocked.answer(APP, "microphone", True)
        for kind in ("camera", "microphone"):  # said already; never refused
            with self.assertRaises(ValueError):
                self.blocked.shown(APP, kind)

    def test_goes_with_the_application(self):
        self.model.set_device(APP, "camera", False)
        self.start().refused(APP, "camera")
        self.assertTrue(self.model.store.lookup("luma", app_blocked.TOLD).get(APP))
        self.model.forget(APP)
        self.assertIsNone(self.model.store.lookup("luma", app_blocked.TOLD).get(APP))


class NetworkOff(Case):
    def test_said_once_for_each_time_it_is_turned_off(self):
        self.model.set_network(APP, False)
        self.start().opened(APP)
        self.clock += 30 * app_blocked.DAY
        self.blocked.opened(APP)
        self.assertEqual(self.shown, [(APP, "network")])
        self.answer(APP, "network", True)
        self.blocked.opened(APP)
        self.answer(APP, "network", False)
        self.clock += 3600
        self.blocked.opened(APP)
        self.assertEqual(self.shown, [(APP, "network")] * 2)

    def test_not_for_one_turned_off_a_moment_ago_or_on(self):
        self.start().opened(APP)
        self.answer(APP, "network", False)
        self.blocked.opened(APP)
        self.assertEqual(self.sent, [])

    def test_a_flatpak_by_its_override(self):
        self.model.set_network(FLATPAK, False)  # the row alone does not keep a Flatpak offline
        self.start().opened(FLATPAK)
        self.assertEqual(self.shown, [])
        self.offline.add(FLATPAK)
        self.blocked.opened(FLATPAK)
        self.assertEqual(self.shown, [(FLATPAK, "network")])

    def test_flatpak_files(self):
        with tempfile.TemporaryDirectory() as folder:
            user, system = Path(folder, "user"), Path(folder, "system")
            metadata = system / "app" / FLATPAK / "current/active/metadata"
            metadata.parent.mkdir(parents=True)
            (user / "overrides").mkdir(parents=True)
            override, roots = user / "overrides" / FLATPAK, (user, system)
            self.assertIsNone(app_blocked.flatpak_declares_network("org.example.None", roots))
            metadata.write_text("[Application]\nname=org.example.Call\n\n[Context]\nshared=network;ipc;\n")
            self.assertTrue(app_blocked.flatpak_declares_network(FLATPAK, roots))
            self.assertFalse(app_blocked.flatpak_network_off(FLATPAK, roots))
            override.write_text("[Context]\nshared=!network;\n")
            self.assertTrue(app_blocked.flatpak_network_off(FLATPAK, roots))
            metadata.write_text("[Context]\nshared=ipc;\n")  # it never had the network
            self.assertFalse(app_blocked.flatpak_network_off(FLATPAK, roots))


class Microphone(unittest.TestCase):
    @staticmethod
    def batch(value, name="luma-application-refusals", app=APP):
        return [{"id": 51, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": name},
                 "metadata": [{"subject": 0, "key": app, "type": "Spa:String:JSON", "value": value}]}]

    def test_refusals_in_a_batch(self):
        new = {"what": "microphone", "at": T0}
        self.assertEqual(app_blocked.refusals_in(self.batch(new), T0 + 1), [(APP, "microphone")])
        self.assertEqual(app_blocked.refusals_in(self.batch(new), T0 + 3600), [])  # read again at a restart
        self.assertEqual(app_blocked.refusals_in(self.batch({"what": "microphone"}), T0), [])
        self.assertEqual(app_blocked.refusals_in(self.batch(new, name="luma-application-asks"), T0), [])
        self.assertEqual(app_blocked.refusals_in(self.batch(new, app="../x"), T0), [])

    def test_each_refusal_changes_the_metadata(self):
        # PipeWire emits nothing for a value equal to the one it has (impl-metadata.c change_item).
        script = (DATA / "pipewire/application-sound.lua").read_text()
        self.assertIn('string.format ("{\\"what\\":\\"microphone\\",\\"at\\":%d}", os.time ())', script)


@unittest.skipUnless(shutil.which("dbus-daemon"), "no dbus-daemon")
class Bus(unittest.TestCase):
    """The real service on a private bus, with the Shell, the portal and an application as its peers."""

    def setUp(self):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        config = tempfile.NamedTemporaryFile("w", suffix=".conf")
        self.addCleanup(config.close)
        config.write('<busconfig><type>session</type><listen>unix:tmpdir=/tmp</listen><auth>EXTERNAL</auth>'
                     '<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/>'
                     '<allow own="*"/></policy></busconfig>')
        config.flush()
        daemon = subprocess.Popen(["dbus-daemon", f"--config-file={config.name}", "--nofork", "--print-address=1"],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(daemon.stdout.close)
        self.addCleanup(daemon.wait)
        self.addCleanup(daemon.terminate)
        self.address = daemon.stdout.readline().strip()
        self.store = self.peer("org.freedesktop.impl.portal.PermissionStore")
        self.shell, self.portal, self.app = self.peer("org.gnome.Shell"), self.peer("org.freedesktop.portal.Desktop"), self.peer()
        self.model = app_permissions.Permissions(app_permissions.MemoryStore())
        self.model.set_device(APP, "camera", False)
        self.model.set_network(FLATPAK, False)
        self.service = app_permissions.AppPermissionsService(self.model, self.peer(app_permissions.BUS_NAME))
        self.service.changed = lambda app: None
        self.service._caller_trusted = lambda sender: self.host  # /proc and the bus say who is sandboxed
        self.host = True
        self.watched = {}
        self.service.blocked = app_blocked.start(self.service, watch=lambda _asker, **given: self.watched.update(given))
        self.heard = []
        self.shell.signal_subscribe(app_permissions.BUS_NAME, app_permissions.BUS_NAME, None, None, None, 0,
                                    lambda *values: self.heard.append((values[4], *values[5].unpack())))
        self.settle()

    def peer(self, *names):
        flags = self.Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | self.Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        connection = self.Gio.DBusConnection.new_for_address_sync(self.address, flags, None, None)
        connection.set_exit_on_close(False)
        self.addCleanup(connection.close_sync, None)
        for name in names:
            connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                                 self.GLib.Variant("(su)", (name, 4)), None, 0, 5000, None)
        return connection

    def settle(self, seconds=0.15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if not self.GLib.MainContext.default().iteration(False):
                time.sleep(0.005)

    def call(self, peer, method, signature, *arguments):
        result = []
        peer.call(app_permissions.BUS_NAME, app_permissions.OBJECT_PATH, app_permissions.BUS_NAME, method,
                  self.GLib.Variant(signature, arguments), None, 0, 5000, None,
                  lambda connection, done: result.append((connection, done)))
        while not result:
            self.GLib.MainContext.default().iteration(True)
        result[0][0].call_finish(result[0][1])
        self.settle()

    def refused(self, *given):
        with self.assertRaises(self.GLib.Error):
            self.call(*given)

    def show(self, app, kind):
        """The Shell shows what it was told, as lumaAppPermissions.js does."""
        self.assertIn(("Blocked", app, kind), self.heard)
        self.call(self.shell, "BlockedShown", "(ss)", app, kind)

    def test_the_persons_click_changes_the_answer(self):
        self.call(self.portal, "ReportBlocked", "(ss)", APP, "camera")
        self.show(APP, "camera")
        self.call(self.portal, "ReportBlocked", "(ss)", APP, "camera")
        self.assertEqual(self.heard, [("Blocked", APP, "camera")])
        self.call(self.shell, "AnswerBlocked", "(ssb)", APP, "camera", True)
        self.assertEqual(self.model.store.lookup("devices", "camera")[APP], ["yes"])

    def test_not_now_changes_nothing(self):
        self.call(self.portal, "ReportBlocked", "(ss)", APP, "camera")
        self.show(APP, "camera")
        self.call(self.shell, "AnswerBlocked", "(ssb)", APP, "camera", False)
        self.assertEqual(self.model.store.lookup("devices", "camera")[APP], ["no"])

    def test_an_application_can_neither_report_nor_allow(self):
        self.refused(self.app, "ReportBlocked", "(ss)", APP, "camera")
        self.refused(self.shell, "ReportBlocked", "(ss)", APP, "camera")
        self.refused(self.portal, "ReportBlocked", "(ss)", APP, "microphone")  # not the portal's to say
        self.assertEqual(self.heard, [])
        self.call(self.portal, "ReportBlocked", "(ss)", APP, "camera")
        self.refused(self.shell, "AnswerBlocked", "(ssb)", APP, "camera", True)  # no card yet
        self.refused(self.app, "BlockedShown", "(ss)", APP, "camera")
        self.show(APP, "camera")
        self.refused(self.app, "AnswerBlocked", "(ssb)", APP, "camera", True)
        self.refused(self.portal, "AnswerBlocked", "(ssb)", APP, "camera", True)
        self.refused(self.app, "AppOpened", "(s)", FLATPAK)
        self.host = False
        self.refused(self.shell, "AnswerBlocked", "(ssb)", APP, "camera", True)
        self.assertEqual(self.model.store.lookup("devices", "camera")[APP], ["no"])

    def test_a_no_seen_on_the_bus_is_new(self):
        rows = {"org.example.Other": ["no"]}
        self.model.store.set("devices", "microphone", "org.example.Other", ["no"])
        self.store.emit_signal(None, "/org/freedesktop/impl/portal/PermissionStore", "org.freedesktop.impl.portal.PermissionStore",
                                 "Changed", self.GLib.Variant("(ssbva{sas})", ("devices", "microphone", False,
                                                                                self.GLib.Variant("s", ""), rows)))
        self.settle()
        self.assertIn(("org.example.Other", "microphone"), self.service.blocked.answered_at)

    def test_turn_on_gives_the_network_and_restarts(self):
        runs = []
        self.service.blocked.flatpak_off = lambda app: app == FLATPAK
        self.call(self.shell, "AppOpened", "(s)", FLATPAK)
        self.assertEqual(self.heard, [("Blocked", FLATPAK, "network")])
        self.show(FLATPAK, "network")
        with mock.patch("luma_installer.valet_permissions.apply_flatpak_choices",
                        side_effect=lambda record, changes: runs.append((record["flatpak_id"], changes))):
            self.call(self.shell, "AnswerBlocked", "(ssb)", FLATPAK, "network", True)
        self.assertEqual(runs, [(FLATPAK, {"network": True})])
        self.assertTrue(self.model.network(FLATPAK))
        self.assertIn(("RestartRequested", FLATPAK), self.heard)

    def test_the_internet_switch_reaches_every_flatpak_that_asks_for_it(self):
        runs = []
        with mock.patch("luma_installer.valet_permissions.apply_flatpak_choices",
                        side_effect=lambda record, changes: runs.append((record["flatpak_id"], changes))), \
                mock.patch("luma_installer.app_permissions.installed_records", return_value={}), \
                mock.patch("luma_installer.app_blocked.flatpak_declares_network", side_effect=[True, False]):
            self.service._flatpak_network(FLATPAK, False)  # not installed through Luma
            self.service._flatpak_network("org.example.Offline", True)  # never asked: nothing to give it
            self.service._flatpak_network(APP, False)  # Luma's launcher reads the row
        self.assertEqual(runs, [(FLATPAK, {"network": False})])

    def test_the_microphone_comes_from_wireplumbers_metadata(self):
        self.model.set_device(APP, "microphone", False)
        self.service.blocked.noes["microphone"].add(APP)
        self.assertEqual(self.watched["command"], ("pw-dump", "-m", "-N", "luma-application-refusals"))
        self.assertIs(self.watched["read"], app_blocked.refusals_in)
        self.watched["idle"](APP, "microphone")
        self.settle()
        self.assertEqual(self.heard, [("Blocked", APP, "microphone")])


if __name__ == "__main__":
    unittest.main()
