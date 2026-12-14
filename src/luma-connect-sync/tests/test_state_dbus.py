# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.ConnectSync1.AppData: the same rule as Overview for callers, apart from ConnectSync1's methods of
the same name, and the shapes the pages read."""
from __future__ import annotations

import json
import os
import time
import types
import unittest
import unittest.mock as mock
import xml.etree.ElementTree as ET
from contextlib import nullcontext
from pathlib import Path

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import GLib
    from luma_connect_sync import service as service_module
except (ImportError, ValueError):
    GLib = None

from luma_connect_sync import appdata_dbus
from luma_connect_sync.account import SyncStateError
from luma_connect_sync.appdata_fake import FakeAppData

GAME = "com.openlator.OpenLator"
SOURCE = Path(__file__).resolve().parent.parent


class Interface(unittest.TestCase):
    def test_every_method_has_a_handler_of_its_own(self):
        names = [m.get("name") for m in ET.fromstring((SOURCE / "data" / appdata_dbus.XML).read_text()).iter("method")]
        self.assertEqual(tuple(names), appdata_dbus.METHODS)
        service = appdata_dbus.AppDataMethods()
        for name in names:
            self.assertIsNotNone(appdata_dbus.handler(service, name), name)
        self.assertIsNone(appdata_dbus.handler(service, "GetState"))
        self.assertIsNone(appdata_dbus.handler(service, "backend"))


class Fake(unittest.TestCase):
    def test_using_a_version_keeps_the_present_one(self):
        fake = FakeAppData(now=1_800_000_000)
        before = fake.versions(GAME)
        self.assertEqual({r["app"]: r["versions"] for r in fake.overview()}[GAME], 2)
        fake.use_version(GAME, before[0]["id"])
        after = fake.versions(GAME)
        self.assertEqual(len(after), 2)
        self.assertNotIn(before[0]["id"], [v["id"] for v in after])
        with self.assertRaises(SyncStateError):
            fake.use_version(GAME, before[0]["id"])

    def test_seen_ends_the_notice(self):
        fake = FakeAppData(now=1_800_000_000)
        fake.seen(GAME, "another")
        self.assertIsNotNone(fake.overview()[0]["notice"])
        fake.seen(GAME, "v-games-1")
        self.assertIsNone(fake.overview()[0]["notice"])
        self.assertTrue(fake.versions(GAME)[0]["seen"])


class Reply:
    value = error = None

    def return_value(self, value):
        self.value = value.unpack() if value is not None else ()

    def return_dbus_error(self, name, message):
        self.error = name.rsplit(".", 1)[-1]


@unittest.skipIf(GLib is None, "needs GLib")
class Calls(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(service_module, "make_apps", lambda: (None, None))
        patch.start()
        self.addCleanup(patch.stop)
        self.service = service_module.Service()
        self.sync = types.SimpleNamespace(appdata=FakeAppData(now=1_800_000_000), exclusive=nullcontext, events=[], apps_binding=None)
        self.sync.emit = lambda name, *args: self.sync.events.append((name, args))
        self.service._sync = self.sync
        self.service._try_sign_in = lambda: None
        self.told = []
        self.service._signal = lambda name, args: self.told.append((name, args)) and False

    def call(self, method, *args, kind="", interface=appdata_dbus.INTERFACE, signature=None):
        reply, self.asked = Reply(), {}

        def refusal(_credentials, **options):
            self.asked = options
            return kind, "", 1
        with mock.patch.object(service_module.callers, "refusal", refusal), \
                mock.patch.object(service_module.callers, "flatpak_app", lambda _pid: "org.projectluma.Depot"):
            self.service._call(None, ":1.7", None, interface, method, GLib.Variant(signature or f"({'s' * len(args)})", args), reply)
        end = time.monotonic() + 5
        while reply.value is None and reply.error is None and time.monotonic() < end:
            GLib.MainContext.default().iteration(False)
        return reply

    def test_answers_and_errors(self):
        rows = {r["app"]: r for r in json.loads(self.call("ListApps").value[0])}
        self.assertEqual((rows[GAME]["notice"]["kind"], rows[GAME]["versions"]), ("replaced", 2))
        self.assertEqual(len(json.loads(self.call("Versions", GAME).value[0])), 2)
        self.assertEqual(self.call("Versions", "org.example.None").error, "UnknownApp")
        self.assertEqual(self.call("DeleteVersion", GAME, "gone").error, "NoVersion")
        self.assertTrue(Path(self.call("OpenVersion", GAME, "v-games-2").value[0]).is_dir())
        self.assertEqual(self.call("SeenNotice", GAME, "v-games-1").value, ())
        self.assertIn(("AppDataChanged", (GAME,)), self.told)
        self.assertEqual(self.call("GiveUpFile", GAME, "data/disc").value, ())
        self.assertEqual(json.loads(self.call("Devices").value[0])[0]["name"], "Dell")
        self.assertEqual(self.call("RemoveDevice", "d-dell").value, ())
        self.assertEqual(json.loads(self.call("Devices").value[0]), [])

    def test_a_sandboxed_caller_is_refused_every_method(self):
        for method, args in (("ListApps", ()), ("Versions", (GAME,)), ("UseVersion", (GAME, "v-games-1")), ("DeleteVersion", (GAME, "v-games-1")),
                             ("OpenVersion", (GAME, "v-games-1")), ("SeenNotice", (GAME, "v-games-1")), ("GiveUpFile", (GAME, "data/disc")), ("Devices", ()), ("RemoveDevice", ("d-dell",))):
            self.assertEqual(self.call(method, *args, kind="sandbox").error, "NotAuthorized", method)
        self.assertEqual(self.sync.appdata.calls, [])

    def test_the_names_it_shares_keep_their_own_rule(self):
        self.call("UseVersion", GAME, "v-games-1")
        self.assertFalse(self.asked["trusted_only"])
        reply = self.call("UseVersion", GAME, "v-games-1", kind="not_trusted", interface=service_module.INTERFACE)
        self.assertEqual(reply.error, "NotAuthorized")
        self.assertTrue(self.asked["trusted_only"], "ConnectSync1.UseVersion answers only the Shell and Settings")

    def test_signed_out(self):
        self.service._sync = None
        self.assertEqual(self.call("ListApps").error, "SignedOut")


if __name__ == "__main__":
    unittest.main()
