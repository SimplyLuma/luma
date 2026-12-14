# SPDX-License-Identifier: Apache-2.0
"""What the Shell says becomes uses, and the count of two-sided changes names no file. Made-up apps only."""
import contextlib
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luma_connect_sync.appuse import UseLog
from luma_connect_sync.appuse_source import Source, app_id, controller_connected


class Store(dict):
    def put(self, key, value):
        self[key] = json.loads(json.dumps(value))


def answer(*apps, controllers=False):
    return {"controllers": controllers, "apps": [
        {"app": app, "sandbox": "", "used": used and [used, used], "front": [front, front],
         "since": since[0] if since else 0} for app, used, front, *since in apps]}


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.log, self.pad = UseLog(Store(), "a"), False
        self.source = Source(lambda: self.log, lambda: self.pad)

    def test_ids(self):
        self.assertEqual(app_id("org.example.Notes.desktop", ""), "org.example.Notes")
        self.assertEqual(app_id("org.example.Notes.window.desktop", "org.example.Notes"), "org.example.Notes")
        self.assertEqual(app_id("org.projectluma.Installed.rpm-notes.desktop", ""), "rpm-notes")

    def test_only_what_is_new_counts(self):
        said = answer(("a.desktop", 5000, 9000), ("b.desktop", None, 9_000_000))
        self.source.take(said), self.source.take(said)
        self.assertEqual((self.log.count("a"), self.log.count("b")), (1, 0))
        self.assertTrue(self.log.last("a").sure)
        self.source.take(answer(("a.desktop", 6000, 9000)))
        self.assertEqual(self.log.count("a"), 2)
        self.source.closed("a")                             # the Shell tells: closing says nothing more
        self.assertEqual(self.log.count("a"), 2)

    def test_a_shell_that_cannot_tell(self):
        self.source.closed("a")
        self.assertFalse(self.log.last("a").sure)
        self.source.take(answer())
        self.source._gone()
        self.source.closed("b")
        self.assertFalse(self.log.last("b").sure)

    def test_a_controller_the_shell_does_not_read(self):
        self.pad = True
        self.source.take(answer(("game.desktop", None, 30_000)))
        self.source.take(answer(("tv.desktop", None, 3_000_000), controllers=True))
        self.assertIsNone(self.log.last("tv"))
        self.source.take(answer(("game.desktop", None, 59_900)))        # the Shell's own minute without input
        self.assertIsNone(self.log.last("game"))
        self.source.take(answer(("game.desktop", None, 64_000)))
        self.assertFalse(self.log.last("game").sure)
        self.source.take(answer(("game.desktop", None, 64_000)))
        self.source.take(answer(("game.desktop", None, 900_000, 899_000)))      # only back in front, it was away
        self.assertEqual(self.log.count("game"), 1)

    def test_controllers_are_found_by_their_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "event3/device/capabilities/key")
            file.parent.mkdir(parents=True)
            file.write_text("402000007 ff803078f800d001 feffffdfffefffff fffffffffffffffe\n")      # a keyboard
            self.assertFalse(controller_connected(Path(folder)))
            file.write_text("7cdb000000000000 0 0 0 0\n")                                          # a pad, 64-bit
            self.assertTrue(controller_connected(Path(folder)))

    def test_nobody_signed_in(self):
        self.log = None
        self.source.take(answer(("a.desktop", 5000, 9000)))
        self.source.closed("a")


class CountTests(unittest.TestCase):
    def test_counts_without_names(self):
        path = str(Path(__file__).resolve().parents[1] / "bin/luma-sync-count")
        loader = SourceFileLoader("luma_sync_count", path)
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader("luma_sync_count", loader))
        loader.exec_module(module)
        with tempfile.TemporaryDirectory() as folder:
            state, versions = Path(folder, "state"), Path(folder, "versions")
            (state / "d1").mkdir(parents=True)
            database = sqlite3.connect(state / "d1/state.sqlite")
            database.executescript("CREATE TABLE kv(key TEXT, value TEXT); CREATE TABLE mirror(zone TEXT, name TEXT, version INTEGER,"
                                   " deleted INTEGER, value TEXT, writer TEXT, updated_at INTEGER);")
            kv = lambda key, value: database.execute("INSERT INTO kv VALUES(?,?)", (key, json.dumps(value)))
            row = lambda name, value: database.execute("INSERT INTO mirror VALUES('z',?,1,0,?,'',0)", (name, json.dumps(value)))
            kv("app:org.example.Notes", {"base": "s9"}), kv("conflicts", [{"app": "org.example.Notes", "files": ["SECRET"]}])
            row("head", {"snapshot": "s9", "device_name": "SECRET"})
            for number, current in enumerate(("s1", "s1", "s2")):
                row(f"sibling:SECRET{number}", {"path": "SECRET", "label": "SECRET", "current": current, "at": 1_797_000_000})
            database.commit(), database.close()
            (versions / "org.example.Notes/20261201-1200 SECRET").mkdir(parents=True)
            found = module.count(state, versions, ["org.example.Notes: state from SECRET applied", "SECRET"])
            self.assertEqual({k: found["org.example.Notes"][k] for k in ("conflicts", "used-both", "kept-here", "taken")},
                             {"conflicts": 2, "used-both": 1, "kept-here": 1, "taken": 1})
            self.assertNotIn("SECRET", json.dumps(found))


class BusTests(unittest.TestCase):
    """A stand-in for the Shell on the test's own session bus."""

    def test_signal_then_one_question(self):
        try:
            from gi.repository import Gio, GLib
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception as error:  # noqa: BLE001 - no GLib or no bus here (the Mac)
            self.skipTest(str(error))
        shell = Gio.DBusConnection.new_for_address_sync(
            Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        node = Gio.DBusNodeInfo.new_for_xml("<node><interface name='org.projectluma.Session1'><method name='GetAppUse'>"
                                            "<arg type='s' direction='out'/></method><signal name='AppUseChanged'/></interface></node>")
        asked, said = [], answer(("a.desktop", 5000, 9000))

        def call(_c, _s, _p, _i, _m, _a, invocation):
            asked.append(1)
            invocation.return_value(GLib.Variant("(s)", (json.dumps(said),)))
        shell.register_object("/org/projectluma/Session", node.interfaces[0], call, None, None)
        log_ = UseLog(Store(), "a")
        source, context = Source(lambda: log_, lambda: False), GLib.MainContext.default()

        def until(done):
            end = GLib.get_monotonic_time() + 10_000_000
            while not done() and GLib.get_monotonic_time() < end:
                context.iteration(False)
            self.assertTrue(done())
        source.start(bus)
        owner = Gio.bus_own_name_on_connection(shell, "org.projectluma.Session", Gio.BusNameOwnerFlags.NONE, None, None)
        until(lambda: log_.count("a") == 1)
        said["apps"][0]["used"] = [6000, 6000]
        shell.emit_signal(None, "/org/projectluma/Session", "org.projectluma.Session1", "AppUseChanged", None)
        until(lambda: log_.count("a") == 2)
        self.assertLessEqual(len(asked), 2)
        Gio.bus_unown_name(owner)
        until(lambda: not source.tells)


if __name__ == "__main__":
    unittest.main()
