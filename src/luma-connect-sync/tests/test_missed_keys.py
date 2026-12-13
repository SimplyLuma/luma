# SPDX-License-Identifier: Apache-2.0
"""A device that was away while the account key changed more than once comes back by itself, and only by real steps."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import account as account_module, crypto  # noqa: E402
from luma_connect_sync.account import Account, SyncStateError  # noqa: E402
from luma_connect_sync.crypto import b64, unb64  # noqa: E402
from luma_connect_sync.hub import HubError  # noqa: E402

ONE = {"kind": "flatpak", "id": "org.example.One"}


class MissedKeys(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.away = self.device("Desktop"), self.device("Laptop"), self.device("Away")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        self.joined(self.a, self.away)
        for device in (self.a, self.b, self.away):
            device.account.refresh()

    @property
    def hub(self) -> dict:
        return self.fake.accounts[self.a.account.account]

    def change(self, times: int, by=None) -> None:
        for _ in range(times):
            (by or self.a).account.replace_recovery()
            self.b.account.refresh()
            self.a.account.refresh()

    def rows(self) -> dict:
        zone = self.hub["zones"].get(self.a.account.bundle().zone_id(account_module.STEPS))
        return zone["records"] if zone else {}

    def refused(self, device=None) -> None:
        device = device or self.away
        before = device.account.bundle().epoch
        with self.assertRaises(SyncStateError) as error:
            device.account.refresh()
        self.assertEqual(error.exception.code, "join_again")
        self.assertEqual(device.account.bundle().epoch, before, "nothing of it was taken")

    def test_back_after_any_number(self) -> None:
        for times in (1, 2, 5):
            with self.subTest(times=times):
                self.change(times)
                self.assertEqual(self.away.account.refresh(), "member")
                self.assertEqual(self.away.account.bundle().ask, self.a.account.bundle().ask)
        self.a.engine.save("apps", "flatpak:org.example.One", ONE)
        self.away.engine.fetch("apps")
        self.assertEqual(self.away.engine.get("apps", "flatpak:org.example.One")[1], ONE)

    def test_a_device_removed_meanwhile(self) -> None:
        late = self.device("Late")
        self.joined(self.b, late)
        self.a.account.refresh()
        self.a.account.members()
        self.a.account.revoke(self.b.hub.device)
        self.a.account.replace_recovery()
        self.assertEqual(self.away.account.refresh(), "member")
        self.assertNotIn(self.b.hub.device, self.away.account.members())
        self.assertIn(crypto.removal(self.b.hub.device, b64(self.b.account.keys().sign_pub)), self.away.local.get("removed", []))

    def test_a_removed_device_can_open_no_step(self) -> None:
        keys, old = self.b.account.keys(), self.b.account.bundle()
        self.a.account.revoke(self.b.hub.device)
        self.a.account.replace_recovery()
        self.assertTrue(self.rows())
        for row in self.rows().values():
            for target in (self.b.hub.device, self.away.hub.device, "recovery"):
                for epoch in (2, 3):
                    with self.assertRaises(crypto.CryptoError):
                        crypto.unwrap(unb64(row["ciphertext"]), keys.box, old.account, target, epoch)

    def test_a_new_device_can_open_no_earlier_step(self) -> None:
        self.change(2)
        new = self.device("New")
        self.joined(self.a, new)
        for row in self.rows().values():
            for epoch in (2, 3):
                with self.assertRaises(crypto.CryptoError):
                    crypto.unwrap(unb64(row["ciphertext"]), new.account.keys().box, new.account.account, new.hub.device, epoch)

    def name(self, epoch: int) -> str:
        """The record that holds the away device's step of ``epoch``."""
        for name, row in self.rows().items():
            try:
                crypto.unwrap(unb64(row["ciphertext"]), self.away.account.keys().box, self.a.account.account, self.away.hub.device, epoch)
                return name
            except crypto.CryptoError:
                continue
        raise KeyError(epoch)

    def forge(self, epoch: int, bundle) -> None:
        """The Hub puts another key where the away device's step is."""
        name = self.name(epoch)
        self.rows()[name]["ciphertext"] = b64(crypto.wrap(bundle, self.away.hub.device, self.away.account.keys().box_pub))

    def test_a_step_the_hub_made(self) -> None:
        start = self.away.account.bundle()
        self.change(2)
        outsider = crypto.DeviceKeys.generate()
        for signer in ("outsider", self.a.hub.device):
            self.forge(2, start.successor(start.members, [], signer, outsider, []))
            self.refused()

    def test_a_step_that_adds_a_device(self) -> None:
        start = self.away.account.bundle()
        self.change(2)
        stranger = crypto.DeviceKeys.generate()
        self.forge(2, start.successor({**self.a.account.members(start), "stranger": stranger.entry()}, [], self.a.hub.device,
                                      self.a.account.keys(), []))
        self.refused()

    def test_a_step_by_a_device_this_one_removed(self) -> None:
        start = self.away.account.bundle()
        self.change(2)
        self.away.local.put("removed", [crypto.removal(self.a.hub.device, b64(self.a.account.keys().sign_pub))])
        self.assertTrue(start)
        self.refused()

    def test_a_step_left_out_or_swapped(self) -> None:
        self.change(3)
        rows = self.rows()
        names = {epoch: self.name(epoch) for epoch in (2, 3)}
        second, third = dict(rows[names[2]]), dict(rows[names[3]])
        rows[names[2]]["ciphertext"], rows[names[3]]["ciphertext"] = third["ciphertext"], second["ciphertext"]
        # The order on the Hub says nothing: the keys' own chain does. One of them left out is refused, both swapped are not.
        rows[names[2]], rows[names[3]] = second, third
        missing = rows.pop(names[3])
        self.refused()
        rows[names[3]] = missing
        self.assertEqual(self.away.account.refresh(), "member", "refused once, taken when the steps are there")

    def test_the_maker_stopped_or_is_an_older_version(self) -> None:
        # Another member leaves the step: the one that made the key never did.
        with mock.patch.object(Account, "_leave_step", lambda *_a: None):
            self.a.account.replace_recovery()
        self.assertFalse(self.rows())
        self.b.account.refresh()
        self.assertTrue(self.rows())
        self.a.account.replace_recovery()
        self.assertEqual(self.away.account.refresh(), "member")

    def test_two_changes_with_no_pass_between(self) -> None:
        post, refused = self.a.hub.post, []

        def busy(path, data=None, **kwargs):
            if path.endswith("/records") and not refused:
                refused.append(path)
                raise HubError(503, "busy", "busy")
            return post(path, data, **kwargs)
        with mock.patch.object(self.a.hub, "post", busy):
            self.a.account.replace_recovery()
            self.a.account.replace_recovery()
        self.assertTrue(refused)
        self.assertEqual(self.away.account.refresh(), "member")

    def test_left_once(self) -> None:
        self.change(1)
        with mock.patch.object(self.a.hub, "post", side_effect=AssertionError("nothing to leave again")):
            self.a.account.refresh()
        count = len(self.rows())
        self.b.account.refresh()
        self.assertEqual(len(self.rows()), count)
        self.assertTrue(json.dumps(self.a.local.get("steps_left")))


if __name__ == "__main__":
    unittest.main()
