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
        self.state, self.saves = {}, 0

    def settle(self, http, locked=False):
        def save():
            self.saves += 1
        start.settle(self.state, "s", self.folder, environment=self.environment, save=save, report=lambda *a: http.posted.append(a),
                            account=lambda: http.get_json("/api/hub/sync/account"), locked=lambda: locked)
        return enabled_services(self.folder, self.environment)

    def test_new_account(self):
        http = Http([device(), device(notes=None)])
        on = self.settle(http)
        self.assertFalse(any(on[service] for service in ("photos", *start.ASKED)))
        self.assertEqual(set(http.posted), {(service, False) for service in ("photos", *start.ASKED)})
        self.assertEqual(start.question(self.state, "s"), {"services": list(start.ASKED), "photos_locked": False})
        self.settle(http)
        self.assertEqual(http.asked, 1, "decided once")

    def test_photos_are_part_of_the_question_where_they_are_locked_first(self):
        http = Http([device()])
        on = self.settle(http, locked=True)
        self.assertFalse(on["photos"] or on["notes"], "nothing before the answer")
        self.assertNotIn("s|start-photos", self.state)
        self.assertTrue(start.question(self.state, "s")["photos_locked"])

    def test_photos_come_on_when_the_hub_can_lock_them_and_nobody_touched_the_switch(self):
        http = Http([device()])
        self.assertFalse(self.settle(http)["photos"])
        self.assertFalse(self.settle(http, locked=True)["photos"], "asked once a day")
        self.state["s|start-photos"] -= 90000
        self.assertTrue(self.settle(http, locked=True)["photos"])
        self.assertIn(("photos", True), http.posted)
        self.assertNotIn("s|start-photos", self.state)

    def test_not_now_is_one_for_photos_too(self):
        self.settle(Http([device()]))
        start.answered(self.state, "s", False)
        self.assertNotIn("s|start-photos", self.state)

    def test_photos_are_locked_first_only_with_nothing_readable_left(self):
        from prairie_apps.connect_photo_files import locks_first
        for view, first in (({}, False), ({"offered": False, "state": "open", "readable": {"count": 0}}, False),
                            ({"offered": True, "state": "open", "readable": {"count": 3}}, False),
                            ({"offered": True, "state": "open", "readable": {"count": 0}}, True),
                            ({"offered": True, "state": "moving", "readable": {"count": 3}}, False),
                            ({"offered": True, "state": "moving", "readable": {"count": 0}}, True),
                            ({"offered": True, "state": "sealed", "readable": {"count": 0}}, True)):
            http = type("H", (), {"get_json": lambda self, url, token="", view=view: view})()
            self.assertEqual(locks_first(http, HUB, "t"), first, view)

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
            original, sync.sync_soon = sync.sync_soon, lambda: pushed.append(1)
            self.addCleanup(setattr, sync, "sync_soon", original)
            sync.answer_start(on, environment=self.environment, http=http, out=open(os.devnull, "w"))
            now = enabled_services(self.folder, self.environment)
            self.assertEqual([now[s] for s in start.ASKED], [on] * len(start.ASKED))
            self.assertFalse(now["photos"], "photos aren't part of the question")
            self.assertEqual(len(pushed), int(on))
            self.assertIsNone(start.question(sync._load_state(self.environment), self.scope))
            with self.assertRaises(sync.ConnectError):
                sync.answer_start(False, environment=self.environment, http=http)
            sync.answer_start(True, environment=self.environment, http=http, out=open(os.devnull, "w"))      # Turn On, after a Not Now
            self.assertTrue(all(enabled_services(self.folder, self.environment)[s] for s in start.ASKED))
            sync.sync_soon = original

    def test_a_new_registration_is_decided_before_anybody_asks(self):
        http = Http([device()])
        http.post_json = lambda url, payload, *, token="", said=http.post_json: (
            {"token": "t", "device_id": payload["device_id"]} if url.endswith("/devices/self") else said(url, payload, token=token))
        self.assertTrue(sync.register(hub=HUB, access_token="a", device_id="d", name="Study", environment=self.environment, http=http, start=lambda: None))
        state = sync._load_state(self.environment)
        self.assertTrue(start.decided(state, self.scope_of("d")))
        self.assertIsNotNone(start.question(state, self.scope_of("d")))
        self.assertFalse(start.decided(state, self.scope_of("other")))

    def test_the_first_sign_in_on_a_computer_is_asked_also_when_the_account_has_things(self):
        """Not Now means that nothing leaves this computer; and signed in again, what worked goes on (settle's rule)."""
        used = Http([device(notes="2026-01-01")])
        used.post_json = lambda url, payload, *, token="", said=used.post_json: (
            {"token": "t", "device_id": payload["device_id"]} if url.endswith("/devices/self") else said(url, payload, token=token))
        sync.register(hub=HUB, access_token="a", device_id="d", name="Study", environment=self.environment, http=used, start=lambda: None)
        self.assertIsNotNone(start.question(sync._load_state(self.environment), self.scope_of("d")))
        self.assertFalse(any(on for _name, on in used.posted))
        sync.device_file(self.environment).unlink()
        sync.register(hub=HUB, access_token="a", device_id="e", name="Study", environment=self.environment, http=used, start=lambda: None)
        self.assertIsNone(start.question(sync._load_state(self.environment), self.scope_of("e")))

    def scope_of(self, name):
        return f"{HUB}|{name}"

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
