# SPDX-License-Identifier: Apache-2.0
"""The notification about things that stop syncing because of whose they are (connect_notice.py)."""
import importlib.util
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from connect_library_unit import LibraryCase
from prairie_apps import connect_library as library, connect_notice as notice, connect_services as services, connect_sync as sync

OTHER = ("Notes are paused", "They belong to another Luma account, so they stay on this computer and don’t sync.", "other-account")
UNKNOWN = ("Notes are paused", "Luma can’t tell which account they belong to.", "owner-unknown")
VIEW = Path(__file__).parents[2] / "luma-continuity/luma_continuity/connect_view.py"


class NoticeTests(LibraryCase):
    ON = ("notes",)

    def setUp(self):
        super().setUp()
        self.shown, self.taken = [], True
        patch = mock.patch.object(notice, "show", lambda *said: self.shown.append(said) or self.taken)
        patch.start()
        self.addCleanup(patch.stop)

    def to_b(self):
        self.a_with_two()
        self.assertEqual(self.shown, [], "its own account: nothing to say")
        self.switch("B")

    def test_once_per_account_also_after_signing_out_and_in(self):
        self.to_b()
        self.sync(), self.sync()
        self.assertEqual(self.shown, [OTHER])
        self.switch("B")
        self.sync()
        self.switch("A")
        self.sync()
        self.switch("B")
        self.sync()
        self.assertEqual(self.shown, [OTHER])

    def test_a_service_joining_later_says_nothing_more(self):
        self.to_b()
        self.sync()
        services.save_enabled(sync.connect_data_directory(self.env), {
            s: s in ("notes", "weather-places", "photos") for s in services.SERVICE_IDS}, self.env)
        self.sync(fails=True)
        self.assertEqual(self.shown, [OTHER])

    def test_one_nobody_took_is_tried_again(self):
        self.to_b()
        self.taken = False
        self.sync(), self.sync()
        self.assertEqual(len(self.shown), 2)
        self.taken = True
        self.sync(), self.sync()
        self.assertEqual(len(self.shown), 3)

    def test_owner_not_known_is_another_reason(self):
        self.to_b()
        self.sync()
        path = sync.connect_data_directory(self.env) / "libraries.json"
        value = json.loads(path.read_text())
        value["libraries"]["notes"]["account"] = ""
        value["signed_in"]["first"] = False
        path.write_text(json.dumps(value))
        state = sync._load_state(self.env)
        for key in [key for key in state if key.endswith(("|notes", "|notes-delta"))]:
            state.pop(key)
        sync._save_state(state, self.env)
        self.sync(), self.sync()
        self.assertEqual(self.shown, [OTHER, UNKNOWN])

    def test_being_checked_shows_a_row_and_no_notification(self):
        self.to_b()
        with mock.patch.object(library.Libraries, "gate",
                               lambda libraries, enabled: enabled.update(notes=False) or {"notes": "checking"}):
            self.sync()
        self.assertEqual(self.shown, [])

    def test_no_account_known_yet_says_nothing(self):
        self.to_b()
        self.hub.nameless = True
        self.sync(fails=True)
        self.assertEqual(self.shown, [])

    @unittest.skipUnless(VIEW.exists(), "Luma Connect's source is not here")
    def test_it_names_what_the_rows_name(self):
        spec = importlib.util.spec_from_file_location("connect_view_fixture", VIEW)
        view = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(view)
        self.assertEqual({kind: view.KINDS[kind] for kind in notice.KINDS}, notice.KINDS)
        for reason, answers in (("owner-unknown", False), ("owner-unknown", True), ("other-account", False)):
            for kinds, count in ((("notes",), 1), (("notes",), 7), (("notes", "calendar", "photos"), 2), (("notes",), 0)):
                rows = [{"id": kind, "held_reason": reason, "local_count": count,
                         **({"answers": True} if answers else {})} for kind in kinds]
                said = notice.words(rows, reason, "tablet")
                shown = view.held_rows(rows, "this tablet")
                self.assertEqual(len(shown), 1 if said else 0)
                if said and reason == "owner-unknown":
                    self.assertEqual((shown[0]["title"], shown[0]["detail"]), said)
                elif said:
                    self.assertIn(shown[0]["title"].split()[1].rstrip(","), said[0].lower())


class WordsTests(unittest.TestCase):
    def said(self, *kinds, reason="other-account", count=3, device="computer"):
        return notice.words([{"id": kind, "held_reason": reason, "local_count": count} for kind in kinds], reason, device)

    def test_the_title_fits_and_the_text_says_why(self):
        other = "They belong to another Luma account, so they stay on this computer and don’t sync"
        self.assertEqual(self.said("notes", "contacts", "calendar"), ("Notes, contacts and calendars are paused", other + "."))
        self.assertEqual(self.said("notes", "contacts", "calendar", "world-clocks", "weather-places"),
                         ("Some things are paused", other + ": notes, contacts, calendars, clocks and weather places."))
        self.assertEqual(self.said("notes", "contacts", "calendar", "photos", reason="owner-unknown"),
                         ("Some things are paused", "Luma can’t tell which account they belong to: notes, contacts, calendars and photos."))
        self.assertEqual(self.said("notes", count=1, device="phone"),
                         ("One note is paused", "It belongs to another Luma account, so it stays on this phone and doesn’t sync."))
        self.assertTrue(all(len(self.said(*kinds)[0]) <= notice.TITLE for n in range(1, len(notice.KINDS) + 1)
                            for kinds in itertools.combinations(notice.KINDS, n)))


SERVERS = """<node><interface name="org.gtk.Notifications"><method name="AddNotification"><arg type="s" direction="in"/>
<arg type="s" direction="in"/><arg type="a{sv}" direction="in"/></method></interface>
<interface name="org.freedesktop.Notifications"><method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/>
<arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="in"/>
<arg type="a{sv}" direction="in"/><arg type="i" direction="in"/><arg type="u" direction="out"/></method></interface></node>"""
CONNECT = """import sys
from gi.repository import Gio
app = Gio.Application(application_id="org.projectluma.Connect")
action = Gio.SimpleAction.new("paused", None)
action.connect("activate", lambda *_: (open(sys.argv[1], "a").write("paused "), app.quit()))
app.add_action(action)
app.run(["connect", "--gapplication-service"])
"""


class ShowTests(unittest.TestCase):
    def test_nobody_there_to_show_it(self):
        with mock.patch.dict("os.environ", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/bus"}):
            self.assertFalse(notice.show("Fixture", "Fixture", "other-account"))


@unittest.skipUnless(shutil.which("dbus-daemon"), "no dbus-daemon here")
class ClickTests(unittest.TestCase):
    """Against a bus of its own, where D-Bus can start a stand-in for Luma Connect."""

    def start(self, connect=True, gtk=True, refuses=False):
        from gi.repository import Gio, GLib
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, True)
        self.opened, self.calls, self.refuses = work / "opened", [], refuses
        self.opened.touch()
        (work / "connect.py").write_text(CONNECT)
        if connect:
            (work / "connect.service").write_text(
                f"[D-BUS Service]\nName=org.projectluma.Connect\nExec={sys.executable} {work}/connect.py {self.opened}\n")
        daemon = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        daemon.add_service_dir(str(work))
        daemon.up()
        self.addCleanup(daemon.stop)
        self.env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": daemon.get_bus_address(),
                    "PYTHONPATH": str(Path(notice.__file__).parents[1])}
        self.bus = Gio.DBusConnection.new_for_address_sync(
            daemon.get_bus_address(), Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
        shell, plain = Gio.DBusNodeInfo.new_for_xml(SERVERS).interfaces

        def answer(_bus, _sender, _path, _interface, method, values, invocation):
            self.calls.append((method, values.unpack()))
            if method == "Notify":
                invocation.return_value(GLib.Variant("(u)", (7,)))
            elif self.refuses:
                invocation.return_dbus_error("org.gtk.Notifications.InvalidApp", "no such app")
            else:
                invocation.return_value(None)
        self.bus.register_object("/org/gtk/Notifications", shell, answer, None, None)
        self.bus.register_object("/org/freedesktop/Notifications", plain, answer, None, None)
        for name in ("org.freedesktop.Notifications", *(["org.gtk.Notifications"] if gtk else [])):
            self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                               GLib.Variant("(su)", (name, 0)), None, Gio.DBusCallFlags.NONE, 5000, None)

    def until(self, done):
        from gi.repository import GLib
        end = time.monotonic() + 20
        while not done() and time.monotonic() < end:
            GLib.MainContext.default().iteration(False) or time.sleep(0.01)
        return done()

    def show(self):
        process = subprocess.Popen([sys.executable, "-c", "from prairie_apps import connect_notice as n\n"
                                    "n._wait_elsewhere = lambda number: print('waits for', number)\n"
                                    "print(n.show('Title', 'Text', 'other-account'))"], env=self.env, stdout=subprocess.PIPE, text=True)
        self.until(lambda: process.poll() is not None)
        return process.communicate()[0].split("\n")[:-1]

    def test_the_desktop_starts_connect_with_the_action(self):
        self.start()
        self.assertEqual((self.show(), self.calls), (["True"], [("AddNotification", (
            "org.projectluma.Connect", "paused-other-account", {"title": "Title", "body": "Text", "default-action": "app.paused"}))]))

    def test_an_older_connect_only_comes_to_the_front(self):
        self.start(connect=False)
        self.assertEqual(self.show(), ["True"])
        (method, values), = self.calls
        self.assertEqual((method, values[5], values[6]), ("Notify", [], {"desktop-entry": "org.projectluma.Connect"}))

    def test_a_shell_that_refuses_the_app(self):
        self.start(refuses=True)
        self.assertEqual(self.show(), ["waits for 7", "True"])

    def test_on_a_phone_the_click_is_waited_for(self):
        from gi.repository import GLib
        self.start(gtk=False)
        self.assertEqual(self.show(), ["waits for 7", "True"])
        self.assertEqual(self.calls[0][1][5], ["default", "Open Luma Connect"])

        def sends(signal, *values):
            self.bus.emit_signal(None, "/org/freedesktop/Notifications", "org.freedesktop.Notifications", signal, GLib.Variant(*values))
        for first, opened in ((("ActionInvoked", "(us)", (7, "default")), "paused "), (("NotificationClosed", "(uu)", (7, 2)), "")):
            self.opened.write_text("")
            process = subprocess.Popen([sys.executable, "-m", "prairie_apps.connect_notice", "7"], env=self.env)
            time.sleep(1.5)     # it listens
            sends("ActionInvoked", "(us)", (6, "default")), sends("NotificationClosed", "(uu)", (6, 2))
            time.sleep(0.2)
            self.assertIsNone(process.poll(), "another notification")
            sends(*first), sends("NotificationClosed", "(uu)", (7, 2))
            self.assertTrue(self.until(lambda: process.poll() is not None))
            self.assertEqual((process.returncode, self.opened.read_text()), (0, opened))


if __name__ == "__main__":
    unittest.main()
