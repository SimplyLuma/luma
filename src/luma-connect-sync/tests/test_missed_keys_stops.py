# SPDX-License-Identifier: Apache-2.0
"""Missed account key changes: stops, lost answers and a Hub that withholds, between any two steps."""
from __future__ import annotations

import secrets
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import account as account_module, crypto  # noqa: E402
from luma_connect_sync.account import Account, SyncStateError  # noqa: E402
from luma_connect_sync.crypto import b64, unb64  # noqa: E402
from luma_connect_sync.hub import HubError, Offline  # noqa: E402
from luma_connect_sync.keystore import KeystoreError  # noqa: E402


class MissedKeysStops(test_sync.Base):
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
        self.zone = self.a.engine.zone_id("apps")

    def withheld(self, newest: int):
        """The Hub says generation ``newest`` is the newest of every zone."""
        get = self.away.hub.get

        def answer(path, *args, **kwargs):
            page = get(path, *args, **kwargs)
            if path == "zones":
                for row in page["zones"]:
                    row["generation"] = min(row["generation"], newest)
                    row["keys"] = [key for key in row["keys"] if key["generation"] <= newest]
            return page
        return mock.patch.object(self.away.hub, "get", answer)

    def laptop_leaves_at_epoch_3(self) -> bytes:
        """Generation 2's key as the laptop holds it; the laptop is removed at epoch 3 / generation 3."""
        self.b.account.refresh()
        self.b.engine.refresh_zones()
        key = self.b.engine.key(self.zone, 2)
        self.a.account.refresh()
        self.a.engine.refresh_zones()
        self.a.account.revoke(self.b.hub.device)
        return key

    def refuses_generation_2(self, laptop_key: bytes) -> None:
        with self.withheld(2):
            self.away.engine._zones = {}
            try:
                generation, key = self.away.engine.current(self.zone)
            except HubError as error:
                self.assertEqual(error.code, "stale_generation")
                return
            self.fail(f"new writes use generation {generation}; the removed laptop holds that key: {key == laptop_key}")

    # ---- the floor is too low
    def test_floor_when_the_listing_after_a_key_failed(self) -> None:
        self.a.account.replace_recovery()
        self.assertEqual(self.away.account.refresh(), "member")         # epoch 2; the Hub then answers "zones" with 503
        laptop = self.laptop_leaves_at_epoch_3()
        self.assertEqual(self.away.account.refresh(), "member")         # epoch 3
        self.refuses_generation_2(laptop)

    def test_floor_when_the_listing_after_a_key_hid_the_new_generation(self) -> None:
        self.a.account.replace_recovery()
        self.assertEqual(self.away.account.refresh(), "member")
        with self.withheld(1):
            self.away.engine.refresh_zones()
        laptop = self.laptop_leaves_at_epoch_3()
        self.assertEqual(self.away.account.refresh(), "member")
        self.refuses_generation_2(laptop)

    def test_floor_when_the_next_change_was_listed_before_it_was_taken(self) -> None:
        """No bad Hub while the keys change: epoch 3 is made between this device's refresh and its listing."""
        self.a.account.replace_recovery()
        self.assertEqual(self.away.account.refresh(), "member")
        laptop = self.laptop_leaves_at_epoch_3()
        self.away.engine.refresh_zones()                                # generation 3, not openable yet: not counted
        self.assertEqual(self.away.account.refresh(), "member")
        self.refuses_generation_2(laptop)

    def test_floor_after_a_stop_between_the_key_and_the_floor(self) -> None:
        self.a.account.replace_recovery()
        laptop = self.laptop_leaves_at_epoch_3()
        put = self.away.local.put

        def stop(name, value):
            if name == "zone_floor":
                raise KeyboardInterrupt
            return put(name, value)
        with mock.patch.object(self.away.local, "put", stop), self.assertRaises(KeyboardInterrupt):
            self.away.account.refresh()
        self.assertEqual(self.away.account.refresh(), "member")
        self.refuses_generation_2(laptop)

    # ---- the floor is too high
    def test_floor_with_a_listing_while_the_key_is_kept(self) -> None:
        """The long-poll's thread lists (Sync.list_zones) between the new key and the floor in Account._keep."""
        self.a.account.replace_recovery()
        put = self.away.local.put

        def other_thread(name, value):
            put(name, value)
            if name == "removed" and self.away.account.bundle().epoch == 2:
                self.away.engine.refresh_zones()
        with mock.patch.object(self.away.local, "put", other_thread):
            self.assertEqual(self.away.account.refresh(), "member")
        self.assertEqual(self.away.engine.current(self.zone)[0], 2)

    # ---- the recovery words
    def opens(self, device, made: list[str]) -> None:
        self.assertTrue(made)
        shown = crypto.recovery_keys(crypto.recovery_entropy(device.account.recovery_words()), device.account.account)
        self.assertEqual(b64(shown.auth_pub), made[-1], "the words shown here open the account")

    def test_words_when_the_hubs_answer_is_lost(self) -> None:
        post, made = self.a.hub.post, []

        def lost(path, data=None, **kwargs):
            answer = post(path, data, **kwargs)
            if path == "keys/epoch":
                made.append(data["recovery_auth_pub"])
                raise Offline("the answer was lost")
            return answer
        with mock.patch.object(self.a.hub, "post", lost), self.assertRaises(Offline):
            self.a.account.replace_recovery()
        self.assertEqual(self.a.account.refresh(), "member")
        self.assertEqual(self.a.account.bundle().epoch, 2)
        self.opens(self.a, made)

    def test_words_when_another_device_was_faster(self) -> None:
        before = self.a.account.recovery_words()
        post = self.a.hub.post

        def slower(path, data=None, **kwargs):
            if path == "keys/epoch":
                self.b.account.revoke(self.away.hub.device)
            return post(path, data, **kwargs)
        with mock.patch.object(self.a.hub, "post", slower):
            try:
                self.a.account.replace_recovery()
            except SyncStateError:
                pass                                                    # says so; nothing was replaced
        self.assertEqual(self.a.account.recovery_words(), before, "the words nobody took don't count")
        self.assertIsNone(self.a.account.keystore.get(self.a.hub.device, "recovery-next"))
        self.assertIsNone(self.a.local.get("recovery_replaced"))

    def test_words_when_the_keystore_fails_once(self) -> None:
        post, put, made = self.a.hub.post, self.a.keystore.put if hasattr(self.a, "keystore") else self.a.account.keystore.put, []

        def seen(path, data=None, **kwargs):
            if path == "keys/epoch":
                made.append(data["recovery_auth_pub"])
            return post(path, data, **kwargs)

        def fails(device, name, value):
            if name == "bundle":
                raise KeystoreError("locked")
            return put(device, name, value)
        with mock.patch.object(self.a.hub, "post", seen), mock.patch.object(self.a.account.keystore, "put", fails):
            with self.assertRaises(KeystoreError):
                self.a.account.replace_recovery()
        self.a.account._bundle = None
        self.assertEqual(self.a.account.refresh(), "member")
        self.opens(self.a, made)

    # ---- the search by chain
    def lookalike(self, bundle, device):
        """Epoch 2 with the true account key and another list, as anyone who holds that key can make it."""
        other = crypto.Bundle.from_bytes(bundle.to_bytes())
        other.holds_recovery = []
        other.sig = b"\0" * 64
        return {"name": secrets.token_hex(32), "base": 0, "generation": 1, "ciphertext": b64(crypto.wrap(other, device.hub.device, device.account.keys().box_pub))}

    def test_a_lookalike_that_fits_the_chain(self) -> None:
        with mock.patch.object(Account, "_leave_step", lambda *_a: None):
            self.a.account.replace_recovery()
            self.b.account.refresh()
        second, zone = self.b.account.bundle(), self.b.account.bundle().zone_id(account_module.STEPS)
        self.b.account._make_steps_zone(second, zone)
        self.b.hub.post(f"zones/{zone}/records", {"records": [self.lookalike(second, self.away)]})
        self.a.account.refresh()                                        # the true step, after it
        self.a.account.revoke(self.b.hub.device)
        self.assertEqual(self.away.account.refresh(), "member", "the true step is there too")

    # ---- malformed listings
    def test_listing_with_malformed_keys(self) -> None:
        self.a.account.replace_recovery()
        self.away.account.refresh()
        get = self.away.hub.get
        for keys in (None, [], [{"generation": 2, "epoch": 2}], [{"generation": 2, "epoch": 2, "envelope": "A"}],
                     [{"generation": "2", "envelope": ""}], [{"generation": 10 ** 30, "epoch": 2, "envelope": "AAAA"}]):
            def answer(path, *args, **kwargs):
                page = get(path, *args, **kwargs)
                if path == "zones":
                    for row in page["zones"]:
                        row["keys"] = keys
                return page
            with self.subTest(keys=keys), mock.patch.object(self.away.hub, "get", answer):
                self.away.engine.refresh_zones()
                self.assertEqual(self.away.local.get("zone_generations")[self.zone], 1)


if __name__ == "__main__":
    unittest.main()
