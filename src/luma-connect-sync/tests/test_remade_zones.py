# SPDX-License-Identifier: Apache-2.0
"""Zones deleted and made again: which key is used, how many are made, and what two devices at once do."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync.crypto import b64  # noqa: E402
from luma_connect_sync.hub import HubError  # noqa: E402

ONE = {"kind": "flatpak", "id": "org.example.One"}


class RemadeZoneTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.c = self.device("Desktop"), self.device("Laptop"), self.device("Third")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        for device in (self.b, self.c):
            self.joined(self.a, device)
        self.a.engine.save("apps", "zero", ONE)
        self.listed()
        self.zone = self.a.engine.zone_id("apps")

    def listed(self) -> None:
        for device in (self.a, self.b, self.c):
            device.account.refresh()
            device.engine.refresh_zones()

    def changes(self, count: int) -> None:
        for _ in range(count):
            self.a.account.replace_recovery()
            self.listed()

    def hub_zone(self) -> dict:
        return self.fake.accounts[self.account]["zones"][self.zone]

    # ---- a zone deleted and made again in the same epoch: the key kept in memory is the old zone's
    def remade(self, changes: int, deleter: str) -> None:
        self.changes(changes)
        self.a.engine.save("apps", "before", ONE)                # a and the others hold the zone's key in memory
        getattr(self, deleter).engine.delete_zone("apps")
        if deleter != "a":
            self.b.engine.save("apps", "again", ONE)             # made again by another device
            self.a.engine.refresh_zones()
        try:
            saved, _ = self.a.engine.save("apps", "one", ONE)
            if not saved:
                saved, _ = self.a.engine.save("apps", "one", ONE)
        except HubError as error:
            self.assertEqual(error.code, "stale_generation")     # main: refuses, and says so
            self.skipTest("refused to write: nothing lost")
        self.assertTrue(saved)
        self.c.engine.local.forget_zone(self.zone)
        self.c.engine._keys.clear()                              # as a device started fresh
        self.c.engine.refresh_zones()
        self.c.engine.fetch("apps")
        self.assertEqual(self.c.engine.get("apps", "one")[1], ONE, "saved, but no other device can open it")

    def test_remade_zone_key_by_the_deleter_itself(self) -> None:
        self.remade(2, "a")

    def test_remade_zone_key_after_another_device(self) -> None:
        self.remade(2, "b")

    def test_remade_zone_key_without_a_key_change(self) -> None:
        self.remade(0, "a")

    def test_app_data_deleted_then_synced_again(self) -> None:
        """The person's way there: Delete synced data, then the app's sync on again, without a restart."""
        app = self.a.target("org.example.Kiln")
        (app.folder / "data").mkdir(parents=True)
        (app.folder / "data/recipe.txt").write_text("Bread\n")
        self.a.appdata.set_info(app.app, enabled=True)
        self.assertEqual(self.a.appdata.sync_app(app, quiet=True), "synced")
        self.changes(2)
        (app.folder / "data/recipe.txt").write_text("Bread, better\n")
        self.assertEqual(self.a.appdata.sync_app(app, quiet=True), "synced")
        self.a.appdata.delete_synced(app)
        self.a.appdata.set_info(app.app, enabled=True)
        try:
            self.assertEqual(self.a.appdata.sync_app(app, quiet=True), "synced")
        except HubError as error:
            self.assertEqual(error.code, "stale_generation")
            self.skipTest("refused to write: nothing lost")
        there = self.c.target("org.example.Kiln")
        self.c.appdata.set_info(there.app, enabled=True)
        self.c.engine._keys.clear()                              # started fresh, or after the next account key change
        self.c.engine.refresh_zones()
        self.c.appdata.sync_app(there, quiet=True)
        self.assertTrue((there.folder / "data/recipe.txt").exists(), "shown as synced, and no other device can open it")

    # ---- tries of new words
    def test_refused_tries_dont_pile_up(self) -> None:
        self.a.hub.revoke(self.b.hub.device)
        holder = self.a
        post = holder.hub.post

        def busy(path, data=None, **kwargs):
            if path == "keys/epoch":
                raise HubError(429, "The account key was replaced too often today.", "rate_limited")
            return post(path, data, **kwargs)
        bundle = holder.account.bundle()
        bundle.holds_recovery = [self.b.hub.device]              # the removed device held the words
        with mock.patch.object(holder.hub, "post", busy):
            for _ in range(12):
                with self.assertRaises(HubError):
                    holder.account.refresh()
        lines = (holder.keystore.get(holder.hub.device, "recovery-next") or b"").decode().splitlines()
        self.assertLessEqual(len(lines), 2)

    # ---- the floor after a device made generations between two changes

    # ---- two devices at once, and a removal in the middle (both pass)
    def behind(self) -> None:
        self.changes(2)
        self.c.engine.delete_zone("apps")
        new = self.device("New")
        self.joined(self.a, new)
        new.engine.save("apps", "again", ONE)
        for device in (self.a, self.b):
            device.engine.refresh_zones()
            device.engine._keys.clear()

    def test_two_devices_at_once(self) -> None:
        self.behind()
        put, sent = self.a.hub.put, []

        def after_b(path, data=None, **kwargs):
            if not sent:
                self.b.engine.current(self.zone)
            sent.append(path)
            return put(path, data, **kwargs)
        with mock.patch.object(self.a.hub, "put", after_b):
            mine = self.a.engine.current(self.zone)
        self.assertEqual(mine, self.b.engine.current(self.zone))
        self.assertEqual(len(sent), 1)

    def test_removal_in_the_middle(self) -> None:
        self.behind()
        put, sent = self.a.hub.put, []

        def removed(path, data=None, **kwargs):
            sent.append(path)
            if len(sent) == 2:
                self.b.account.revoke(self.c.hub.device)
            return put(path, data, **kwargs)
        with mock.patch.object(self.a.hub, "put", removed), self.assertRaises(HubError) as caught:
            self.a.engine.current(self.zone)
        self.assertEqual(caught.exception.code, "stale_generation")
        self.a.account.refresh()
        self.a.engine.refresh_zones()
        self.assertEqual(self.a.engine.current(self.zone), self.b.engine.current(self.zone))

    # ---- cost with a removed member and the Hub together
    def test_absurd_generation(self) -> None:
        """A member's envelope for generation 900,000, listed once by the Hub."""
        bundle = self.b.account.bundle()
        real, sent = self.a.hub.get, []

        def lying(path, **kwargs):
            answer = real(path, **kwargs)
            if path == "zones":
                for row in answer["zones"]:
                    if row["zone"] == self.zone:
                        row["keys"].append({"generation": 900000, "epoch": bundle.epoch, "envelope": b64(bundle.wrap_zone_key(self.zone, 900000, bytes(32)))})
                        row["generation"] = 900000
            return answer
        with mock.patch.object(self.a.hub, "get", lying):
            self.a.engine.refresh_zones()
        put = self.a.hub.put

        class Enough(Exception):
            pass

        def counting(path, data=None, **kwargs):
            sent.append(path)
            if len(sent) > 200:
                raise Enough
            return put(path, data, **kwargs)
        with mock.patch.object(self.a.hub, "put", counting):
            try:
                self.a.engine.refresh_zones()
                self.a.engine.current(self.zone)
            except (Enough, HubError):
                pass
        self.assertLessEqual(len(sent), 200, "one write keeps sending requests")


if __name__ == "__main__":
    unittest.main()
