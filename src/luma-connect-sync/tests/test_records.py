# SPDX-License-Identifier: Apache-2.0
"""Records for Luma's own host apps (ConnectSync1.Records): declared zones only, sealed in the service, versions and
conflicts as the engine's, the caller's own token."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_connect_sync import records
from luma_connect_sync.account import SyncStateError
from luma_connect_sync.hub import HubError, Offline
from luma_connect_sync.sync import Sync
from test_sync import CANARY, Base

ZONE = "photos-library"


def as_sync(device) -> Sync:
    sync = Sync.__new__(Sync)
    sync.registration = device.hub.registration
    sync.hub, sync.local, sync.account, sync.engine = device.hub, device.local, device.account, device.engine
    sync.device_class, sync.events, sync.last, sync.apps_api, sync.apps_cycle, sync._watcher = "computer", [], {}, None, None, None
    return sync


class RecordsTests(Base):
    def setUp(self) -> None:
        super().setUp()
        a, b = self.device("studio-laptop"), self.device("studio-tablet")
        pending = a.account.begin_setup()
        a.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(a, b)
        self.a, self.b = as_sync(a), as_sync(b)
        declared = lambda: {ZONE: "org.projectluma.Photos"}  # noqa: E731
        self.ra, self.rb = records.Records(self.a, declared), records.Records(self.b, declared)
        self.ra.status(":1.1", ZONE), self.rb.status(":1.2", ZONE)

    def put(self, r, *items):
        return r.put(":1.1" if r is self.ra else ":1.2", ZONE, json.dumps([{"name": n, "value": v, "base": base} for n, v, base in items]))

    def test_put_fetch_and_the_callers_token(self) -> None:
        answer = self.put(self.ra, ("p:00", {"f": 1}, 0), ("a:x", {"n": "Trip"}, 0))
        self.assertEqual(sorted(r["name"] for r in answer["saved"]), ["a:x", "p:00"])
        self.assertEqual(answer["conflicts"], [])
        page = self.rb.fetch_changes(":1.2", ZONE, 0)
        self.assertEqual({r["name"]: r["value"] for r in page["records"]}, {"p:00": {"f": 1}, "a:x": {"n": "Trip"}})
        self.assertFalse(page["more"])
        self.assertEqual(self.rb.fetch_changes(":1.2", ZONE, page["token"])["records"], [], "the token moves only when the caller says")
        self.assertEqual(len(self.rb.fetch_changes(":1.2", ZONE, 0)["records"]), 2, "the service keeps no token of its own")
        version = next(r["version"] for r in page["records"] if r["name"] == "p:00")
        self.assertEqual(self.put(self.rb, ("p:00", {"f": 0}, version))["saved"][0]["name"], "p:00")
        change = self.ra.fetch_changes(":1.1", ZONE, page["token"])["records"]
        self.assertEqual([(r["name"], r["value"], r["writer"]) for r in change], [("p:00", {"f": 0}, self.b.hub.device)])

    def test_stale_write_and_delete_are_conflicts(self) -> None:
        self.put(self.ra, ("p:01", {"c": "one"}, 0))
        stale = self.put(self.rb, ("p:01", {"c": "two"}, 0))
        self.assertEqual(stale["saved"], [])
        self.assertEqual([(c["name"], c["value"]) for c in stale["conflicts"]], [("p:01", {"c": "one"})])
        version = stale["conflicts"][0]["version"]
        self.assertEqual(self.rb.delete(":1.2", ZONE, json.dumps([{"name": "p:01", "base": version - 1}]))["conflicts"][0]["value"], {"c": "one"},
                         "a delete that missed an edit never wins")
        gone = self.rb.delete(":1.2", ZONE, json.dumps([{"name": "p:01", "base": version}]))
        self.assertEqual([r["name"] for r in gone["saved"]], ["p:01"])
        rows = self.ra.fetch_changes(":1.1", ZONE, 0)["records"]
        self.assertEqual([(r["name"], r["deleted"], r["value"]) for r in rows], [("p:01", True, None)])

    def test_hub_sees_only_sealed_padded_records(self) -> None:
        self.need_fake()
        self.put(self.ra, ("p:02", {"c": CANARY}, 0))
        self.assertNotIn(CANARY.encode(), self.fake.everything())
        self.assertNotIn(b"p:02", self.fake.everything())
        zone = self.a.engine.zone(ZONE)["zone"]
        stored = list(self.fake.accounts[self.account]["zones"][zone]["records"].values())
        self.assertTrue(all(len(row["ciphertext"]) >= 1024 * 4 // 3 for row in stored), "padded to at least 1 KiB")

    def test_only_declared_zones(self) -> None:
        for zone in ("keychain", "apps", "notes"):
            with self.assertRaises(SyncStateError) as refused:
                self.ra.put(":1.1", zone, json.dumps([{"name": "x", "value": 1, "base": 0}]))
            self.assertEqual(refused.exception.code, "unknown_zone")
        self.assertEqual(self.ra.status(":1.1", "keychain")["state"], "unknown-zone")

    def test_declarations_never_open_a_system_zone(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.json").write_text(json.dumps({"app": "org.example.Good", "zones": ["good-zone"]}))
            Path(folder, "b.json").write_text(json.dumps({"app": "org.example.Bad", "zones": ["fine-zone", "keychain"]}))
            for zone in ("settings-appearance-computer", "api-directory", "appdata:org.example.App", "device-profiles", "Upper-case"):
                Path(folder, f"c-{zone}.json").write_text(json.dumps({"app": "org.example.Bad", "zones": [zone]}))
            Path(folder, "d.json").write_text("not json")
            found = records.declarations([(Path(folder), False)])
            self.assertEqual(found, {"good-zone": "org.example.Good"}, "a file naming any system zone is skipped whole")
            if os.getuid() != 0:
                self.assertEqual(records.declarations([(Path(folder), True)]), {}, "the image's folder counts only root-owned files")

    def test_off_and_not_joined(self) -> None:
        self.b.set_setting(enabled=False)
        self.assertEqual(self.rb.status(":1.2", ZONE)["state"], "off")
        with self.assertRaises(SyncStateError) as refused:
            self.rb.fetch_changes(":1.2", ZONE, 0)
        self.assertEqual(refused.exception.code, "off")
        outsider = records.Records(as_sync(self.device("stranger")), lambda: {ZONE: "org.projectluma.Photos"})
        self.assertEqual(outsider.status(":1.3", ZONE)["state"], "not-member")
        with self.assertRaises(HubError):
            outsider.put(":1.3", ZONE, json.dumps([{"name": "x", "value": 1, "base": 0}]))

    def test_a_failed_second_request_keeps_the_first_ones_writes_mirrored(self) -> None:
        """save_many sends 200 records to a request: when a later one fails, what the Hub saved before it is in the mirror."""
        engine, post = self.a.engine, self.a.hub.post
        zone, sent = engine.zone("batch-test")["zone"], []

        def flaky(target, *args, **kwargs):
            if target == f"zones/{zone}/records":
                sent.append(target)
                if len(sent) == 2:
                    raise Offline("no network")
            return post(target, *args, **kwargs)

        with mock.patch.object(self.a.hub, "post", flaky), self.assertRaises(Offline):
            engine.save_many("batch-test", {f"r{i:03}": i for i in range(250)})
        self.assertEqual(self.a.local.mirror(zone, "r000"), (1, 0))
        self.assertEqual(self.a.local.mirror(zone, "r199"), (1, 199))
        self.assertEqual(self.a.local.mirror(zone, "r200")[0], 0, "not sent")

    def test_a_connection_asks_for_the_zone_first(self) -> None:
        for call in (lambda: self.ra.fetch_changes(":1.9", ZONE, 0), lambda: self.ra.put(":1.9", ZONE, "[]"), lambda: self.ra.delete(":1.9", ZONE, "[]")):
            with self.assertRaises(SyncStateError) as refused:
                call()
            self.assertEqual(refused.exception.code, "account_changed")
        self.assertEqual(self.ra.status(":1.9", ZONE)["account"], self.rb.status(":1.9", ZONE)["account"])
        self.assertEqual(self.ra.put(":1.9", ZONE, "[]"), {"saved": [], "conflicts": []})
        with mock.patch.object(records, "MAX_TOLD", 2):
            for number in range(3):
                self.ra.status(f":3.{number}", ZONE)
        self.assertEqual([sender for sender, _zone in self.ra.told], [":3.1", ":3.2"])

    def test_bad_calls(self) -> None:
        for text in ("{}", "nope", json.dumps([{"name": "x", "value": 1}] * 201), json.dumps([{"name": "", "value": 1}]),
                     json.dumps([{"name": "x" * 256, "value": 1}]), json.dumps([{"name": "x", "value": "y" * (256 * 1024)}]),
                     json.dumps([{"name": "x", "value": 1, "base": -1}]), json.dumps([{"name": "x", "value": 1, "base": True}]),
                     json.dumps([{"name": "x", "value": 1}, {"name": "x", "value": 2}]), json.dumps([{"name": "x"}])):
            with self.assertRaises(SyncStateError, msg=text[:60]) as refused:
                self.ra.put(":1.1", ZONE, text)
            self.assertEqual(refused.exception.code, "invalid")
        self.assertEqual(self.ra.fetch_changes(":1.1", ZONE, 0)["records"], [], "nothing was written")

    def test_an_older_listing_that_arrives_last_hides_no_new_zone(self) -> None:
        engine, refresh = self.a.engine, self.a.engine.refresh_zones

        def overtaken():
            zones = refresh()
            engine._zones = {}                  # what another thread had asked for before the zone was made
            return zones
        with mock.patch.object(engine, "refresh_zones", overtaken):
            self.assertEqual(len(self.put(self.ra, ("p:00", 1, 0))["saved"]), 1)

    def test_fetch_before_the_zone_exists(self) -> None:
        self.assertEqual(self.rb.fetch_changes(":1.2", ZONE, 0), {"records": [], "token": 0, "more": False})


if __name__ == "__main__":
    unittest.main()
