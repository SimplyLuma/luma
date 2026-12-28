#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A new account's first sync: nothing goes out unasked, an account that syncs already keeps what it has."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from prairie_apps import connect_start as start, connect_sync as sync  # noqa: E402
from prairie_apps.connect_services import enabled_services  # noqa: E402

HUB = "https://hub.example"


class Http:
    def __init__(self, devices):
        self.devices, self.posted, self.asked = devices, [], 0

    def get_json(self, url, *, token="", timeout=None):
        if url.endswith("/api/hub/sync/account"):
            self.asked += 1
            if self.devices is None:
                raise sync.ConnectError("offline")
            return {"overview": {"devices": self.devices}}
        return {}

    def post_json(self, url, payload, *, token=""):
        self.posted.append((url.rsplit("/", 1)[1], payload["enabled"]))
        return {}


def device(**services):
    return {"id": "x", "services": [{"id": k.replace("_", "-"), "last_success_at": v, "item_count": 0} for k, v in services.items()]}


class Start(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.environment = {"HOME": folder.name, "XDG_DATA_HOME": folder.name + "/data", "XDG_STATE_HOME": folder.name + "/state"}
        self.folder = sync.connect_data_directory(self.environment)
        self.state, self.saves, self.told = {}, 0, []

    def settle(self, http, locked=False):
        def save():
            self.saves += 1
        start.settle(self.state, "s", self.folder, environment=self.environment, save=save, report=lambda *a: http.posted.append(a),
                            account=lambda: http.get_json("/api/hub/sync/account"), tell=lambda *a: self.told.append(a), locked=lambda: locked)
        return enabled_services(self.folder, self.environment)

    def test_new_account(self):
        http = Http([device(), device(notes=None)])
        on = self.settle(http)
        self.assertFalse(any(on[service] for service in ("photos", *start.ASKED)))
        self.assertEqual(set(http.posted), {(service, False) for service in ("photos", *start.ASKED)})
        self.assertEqual(start.question(self.state, "s"), {"services": list(start.ASKED), "photos_locked": False})
        self.settle(http)
        self.assertEqual((http.asked, len(self.told)), (1, 1), "decided and told once")

    def test_photos_stay_on_where_they_are_locked_first(self):
        http = Http([device()])
        on = self.settle(http, locked=True)
        self.assertTrue(on["photos"])
        self.assertFalse(on["notes"])
        self.assertTrue(start.question(self.state, "s")["photos_locked"])

    def test_photos_come_on_when_the_hub_can_lock_them_and_nobody_touched_the_switch(self):
        http = Http([device()])
        self.assertFalse(self.settle(http)["photos"])
        self.assertFalse(self.settle(http, locked=True)["photos"], "asked once a day")
        self.state["s|start-photos"] -= 90000
        self.assertTrue(self.settle(http, locked=True)["photos"])
        self.assertIn(("photos", True), http.posted)
        self.assertNotIn("s|start-photos", self.state)

    def test_account_that_synced(self):
        for devices in ([device(photos=5)], [device(), device(contacts=1)], [device(**{"tide_sources": 3})]):
            self.state = {}
            on = self.settle(Http(devices))
            self.assertTrue(on["photos"] and on["notes"])
            self.assertIsNone(start.question(self.state, "s"))

    def test_sign_in_from_before(self):
        self.state = {"s|revision": 4}
        http = Http(None)
        self.assertTrue(self.settle(http)["photos"])
        self.assertEqual(http.asked, 0)

    def test_hub_cannot_say(self):
        for http in (Http(None), Http("nonsense")):
            with self.assertRaises((sync.ConnectError, ValueError)):
                self.settle(http)
            self.assertEqual(self.state, {})
            self.assertFalse((self.folder / "services.json").exists())

    def sign_in(self):
        sync.save_identity(sync.DeviceIdentity("d", "t" * 43, HUB, "Laptop", "2026-12-28T00:00:00+00:00"), self.environment)
        self.scope = f"{HUB}|d"
        self.state = {f"{self.scope}|start": "ask"}
        sync._save_state(self.state, self.environment)
        from prairie_apps.connect_services import save_enabled
        save_enabled(self.folder, {service: False for service in ("photos", *start.ASKED)}, self.environment)

    def test_answers(self):
        for on in (True, False):
            self.sign_in()
            http, pushed = Http([]), []
            original, sync.push = sync.push, lambda **_: pushed.append(1) or 0
            self.addCleanup(setattr, sync, "push", original)
            sync.answer_start(on, environment=self.environment, http=http, out=open(os.devnull, "w"))
            now = enabled_services(self.folder, self.environment)
            self.assertEqual([now[s] for s in start.ASKED], [on] * len(start.ASKED))
            self.assertFalse(now["photos"], "photos aren't part of the question")
            self.assertEqual(len(pushed), int(on))
            self.assertIsNone(start.question(sync._load_state(self.environment), self.scope))
            with self.assertRaises(sync.ConnectError):
                sync.answer_start(True, environment=self.environment, http=http)
            sync.push = original

    def test_whole_pass_sends_nothing(self):
        """The real push against a Hub that has never seen the account: no request carries anything of the person."""
        self.sign_in()
        sync._save_state({}, self.environment)
        (self.folder / "services.json").unlink()
        http = Http([device()])
        try:
            sync.push(environment=self.environment, http=http, out=open(os.devnull, "w"))
        except sync.ConnectError:
            pass
        self.assertEqual({name for name, _on in http.posted}, {"photos", *start.ASKED})
        self.assertFalse(any(on for _name, on in http.posted))

    def test_whole_pass_sends_nothing_while_the_hub_cannot_say(self):
        self.sign_in()
        sync._save_state({}, self.environment)
        (self.folder / "services.json").unlink()
        http = Http(None)
        with self.assertRaises(sync.ConnectError):
            sync.push(environment=self.environment, http=http, out=open(os.devnull, "w"))
        self.assertEqual(http.posted, [])
        self.assertNotIn(f"{self.scope}|start", sync._load_state(self.environment))


if __name__ == "__main__":
    unittest.main()
