# SPDX-License-Identifier: Apache-2.0
"""Missed account key changes: what a fault in between, the Hub or a removed device gets."""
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

APP = "flatpak:org.example.One"
ONE = {"kind": "flatpak", "id": "org.example.One"}


def names(bundle, epoch: int, device: str) -> str:
    """Record names without the key in them: anyone who was ever a member would know those of every later epoch."""
    return crypto.record_name(bundle.names, bundle.zone_id(account_module.STEPS), f"{epoch}:{device}")


class MissedKeysFaults(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.away = self.device("Desktop"), self.device("Laptop"), self.device("Away")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        self.joined(self.a, self.away)
        self.a.engine.save("apps", "flatpak:org.example.Zero", {"kind": "flatpak", "id": "org.example.Zero"})
        for device in (self.a, self.b, self.away):
            device.account.refresh()
            device.engine.refresh_zones()

    def change(self, times: int) -> None:
        for _ in range(times):
            self.a.account.replace_recovery()
            for device in (self.b, self.a):
                device.account.refresh()
                device.engine.refresh_zones()

    # 1. The new recovery words are stored before anything else that can fail or take long.
    def test_new_words_survive_a_failure_while_the_step_is_left(self) -> None:
        for failure in (json.JSONDecodeError("a captive portal's page", "<html>", 0), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                post, made = self.a.hub.post, []

                def stop(path, data=None, **kwargs):
                    if path == "keys/epoch":
                        made.append(data["recovery_auth_pub"])
                    if path.endswith("/records"):
                        raise failure
                    return post(path, data, **kwargs)
                with mock.patch.object(self.a.hub, "post", stop):
                    try:
                        self.a.account.replace_recovery()
                    except type(failure):
                        pass
                self.assertTrue(made, "the Hub has the new recovery key")
                shown = crypto.recovery_entropy(self.a.account.recovery_words())
                keys = crypto.recovery_keys(shown, self.a.account.account)
                self.assertEqual(b64(keys.auth_pub), made[-1], "the words shown here open the account")

    # 2. After several missed changes, new writes use only the newest epoch's zone keys, as after one.
    def test_zone_floor_counts_every_missed_change(self) -> None:
        zone = self.a.engine.zone_id("apps")
        self.change(1)                                          # generation 2: the laptop holds its key
        self.b.engine.refresh_zones()
        laptop_key = self.b.engine.key(zone, 2)
        self.a.account.revoke(self.b.hub.device)                # generation 3: the laptop doesn't
        self.assertEqual(self.away.account.refresh(), "member")
        get = self.away.hub.get

        def withheld(path, *args, **kwargs):                    # the Hub says generation 2 is the newest
            answer = get(path, *args, **kwargs)
            if path == "zones":
                for row in answer["zones"]:
                    row["generation"] = min(row["generation"], 2)
                    row["keys"] = [key for key in row["keys"] if key["generation"] <= 2]
            return answer
        with mock.patch.object(self.away.hub, "get", withheld):
            self.away.engine._zones = {}
            with self.assertRaises(HubError) as error:
                generation, key = self.away.engine.current(zone)
                self.assertNotEqual(key, laptop_key, f"writes go out under generation {generation}, which the removed laptop holds")
            self.assertEqual(error.exception.code, "stale_generation")

    # 3. A device removed later can't keep away devices out by taking the step names while it is a member.
    def test_names_taken_by_a_device_that_is_then_removed(self) -> None:
        bundle = self.b.account.bundle()
        zone = bundle.zone_id(account_module.STEPS)
        self.b.account._make_steps_zone(bundle, zone)
        self.b.hub.post(f"zones/{zone}/records", {"records": [
            {"name": names(bundle, epoch, self.away.hub.device), "base": 0, "generation": 1, "ciphertext": b64(b"x" * 64)}
            for epoch in range(2, 60)]})
        self.a.account.revoke(self.b.hub.device)
        self.a.account.replace_recovery()
        self.a.account.refresh()
        self.assertEqual(self.away.account.refresh(), "member")

    # A listing read before the new key is taken (Sync.list_zones on the long-poll's wake) already has its generations.
    def test_an_online_device_writes_after_a_change_it_listed_first(self) -> None:
        for _ in range(2):
            self.a.account.replace_recovery()
            self.b.engine.refresh_zones()
            self.b.account.refresh()
            self.b.engine.refresh_zones()
            self.b.engine.save("apps", APP, ONE)
            self.a.account.refresh()

    def test_a_write_before_the_new_key_is_taken(self) -> None:
        zone = self.b.engine.zone_id("apps")
        for _ in range(2):
            self.a.account.replace_recovery()
            self.b.engine.refresh_zones()
            with self.assertRaises((HubError, crypto.CryptoError)):
                self.b.engine.current(zone)
            self.assertEqual(self.b.account.refresh(), "member")
            self.b.engine.refresh_zones()
            self.b.engine.save("apps", APP, ONE)

    # 4. Every missed change asks for the membership statements again.
    def test_requests_for_many_missed_changes(self) -> None:
        self.change(12)
        with mock.patch.object(self.away.hub, "get", wraps=self.away.hub.get) as get:
            self.assertEqual(self.away.account.refresh(), "member")
        asked = [call.args[0] for call in get.call_args_list]
        self.assertLessEqual(asked.count("membership"), 2, asked.count("membership"))


if __name__ == "__main__":
    unittest.main()
