# SPDX-License-Identifier: Apache-2.0
"""Stores put back, locked, read at the wrong moment or used by another account: nothing leaks and nothing is lost."""
from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
from fakes_wifi_passwords import FakeKeyring, FakeNetworkManager  # noqa: E402
from luma_connect_sync import passwords, portal_secrets, wifi  # noqa: E402
from luma_connect_sync.passwords import NM_SCHEMA, SCHEMA  # noqa: E402
import test_store_mark as author  # noqa: E402

T = author.StoreMarkTests
del author.StoreMarkTests


class StoresPutBackTests(T):
    # ---- leaks
    def b_app(self) -> list:
        """An app first signed in to under B (A has the app and no sign-ins in it), and a backup of it from then."""
        for kind in ("passwords", "wifi"):
            self.put(kind, "one", f"value 1 {kind}")
        self.sign_in(self.account)
        self.cycles()
        self.sign_in(self.other)
        self.cycles()
        self.put("sign_ins", "b", "of B sign_ins")
        self.cycles()
        of_b = self.backup()
        self.put("sign_ins", "b", "of B later sign_ins")        # its token is renewed after the backup
        self.cycles()
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.holds("sign_ins"), {})
        return of_b

    def test_leak_app_first_used_under_b_put_back(self) -> None:
        of_b = self.b_app()
        self.put("sign_ins", "b", None)         # signed out of it: nothing left in the app
        self.cycles(2)
        self.portal, self.time = copy.deepcopy(of_b[4]), of_b[5]
        self.cycles(3)
        self.assertNotIn("of B", json.dumps(self.holds("sign_ins")))

    def test_leak_app_installed_again_under_b_put_back(self) -> None:
        self.start_with({"one": "value 1"})
        self.sign_in(self.other)
        self.cycles()
        self.portal = []
        self.mark_file.unlink()                 # uninstalled with its data, installed again, signed in to as B
        self.cycles()
        self.put("sign_ins", "b", "of B sign_ins")
        self.cycles()
        of_b = self.backup()
        self.put("sign_ins", "b", "of B later sign_ins")        # its token is renewed after the backup
        self.cycles()
        self.sign_in(self.account)
        self.cycles(3)
        self.put("sign_ins", "b", None)         # nothing of B in it any more
        self.portal = []
        self.cycles(3)
        self.assertNotIn("of B", json.dumps(self.holds("sign_ins")))
        self.restore(of_b)                      # the app's folder as it was under B
        self.cycles(3)
        self.assertNotIn("of B", json.dumps(self.holds("sign_ins")))

    def test_leak_there_and_back_twice(self) -> None:
        """No store is put back: A, B signs in to the app, A, B, A; then the app has a new sign-in of A's."""
        self.start_with({"one": "value 1"})
        self.sign_in(self.other)
        self.cycles()
        self.put("sign_ins", "b", "of B sign_ins")
        self.cycles()
        for who in (self.account, self.other, self.account):
            self.sign_in(who)
            self.cycles(3)
        self.assertNotIn("of B", json.dumps(self.holds("sign_ins")))
        self.put("sign_ins", "new", "value 2 sign_ins")
        self.cycles(3)
        self.assertNotIn("of B", json.dumps(self.holds("sign_ins")))

    def leak_before_the_first_cycle(self, kind: str) -> None:
        self.start_with({"one": "value 1", "two": "value 1"})
        self.sign_in(self.other)
        self.put(kind, "b", f"of B {kind}")
        of_b = self.backup()                    # no cycle of B's ran yet
        self.put(kind, "b", None)               # gone again before A is back: A's return never saw it
        self.cycles()
        self.sign_in(self.account)
        self.cycles(3)
        self.put(kind, "b", None)
        self.put(kind, "two", f"value 2 {kind}")
        self.cycles(3)
        self.restore(of_b)
        self.cycles(3)
        self.assertNotIn("of B", json.dumps(self.holds(kind)))

    def test_leak_passwords_before_bs_first_cycle(self) -> None:
        self.leak_before_the_first_cycle("passwords")

    def test_leak_wifi_before_bs_first_cycle(self) -> None:
        self.leak_before_the_first_cycle("wifi")

    def test_leak_sign_ins_before_bs_first_cycle(self) -> None:
        self.leak_before_the_first_cycle("sign_ins")

    # ---- loss
    def test_sign_in_renewed_here_while_another_device_adds_one(self) -> None:
        self.start_with({"one": "value 1"})
        self.put("sign_ins", "one", "value 2 sign_ins")         # the app renewed its token
        self.elsewhere("sign_ins", "two", "value 1 sign_ins")   # and another device signed in to something else
        self.cycles(3)
        self.assertEqual(self.here("sign_ins"), {"one": "value 2 sign_ins", "two": "value 1 sign_ins"})
        self.assertEqual(self.holds("sign_ins"), {"one": "value 2 sign_ins", "two": "value 1 sign_ins"})

    def test_sign_in_the_helper_could_not_read(self) -> None:
        self.start_with({"one": "value 1"})
        self.put("sign_ins", "one", "value 2 sign_ins")
        with mock.patch.object(portal_secrets, "read", mock.Mock(side_effect=RuntimeError("it timed out"))):
            self.cycles(1)
        self.cycles(2)
        self.assertEqual(self.here("sign_ins"), {"one": "value 2 sign_ins"})

    def test_sign_in_made_again_after_the_apps_data_was_cleared(self) -> None:
        self.start_with({"one": "value 1"})
        self.portal = []
        self.mark_file.unlink()
        self.cycles(2)
        self.put("sign_ins", "one", "value 2 sign_ins")         # signed in again: a new file, newer than any
        self.cycles(3)
        self.assertEqual(self.here("sign_ins"), {"one": "value 2 sign_ins"})
        self.assertEqual(self.holds("sign_ins"), {"one": "value 2 sign_ins"})

    def test_sign_in_renewed_while_signed_out_of_connect(self) -> None:
        self.start_with({"one": "value 1"})
        self.put("sign_ins", "one", "value 2 sign_ins")
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.here("sign_ins"), {"one": "value 2 sign_ins"})

    def test_renewed_while_signed_out_of_connect_reaches_the_account(self) -> None:
        """As above, what the account has: the version before added the renewed one behind, and a receiver took the last."""
        self.start_with({"one": "value 1"})
        self.put("sign_ins", "one", "value 2 sign_ins")
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.holds("sign_ins"), {"one": "value 2 sign_ins"})

    def test_app_file_put_back_while_it_is_published(self) -> None:
        self.start_with({"one": "value 1"})
        old = self.backup()
        self.put("sign_ins", "one", "value 2 sign_ins")
        self.cycles()
        self.put("sign_ins", "two", "value 2 sign_ins")
        real, done = self.sync.engine.save, []

        def save(zone, name, value):
            out = real(zone, name, value)
            if name.startswith("portal:") and not done:
                done.append(1)
                self.restore(old)
            return out
        with mock.patch.object(self.sync.engine, "save", save):
            self.cycles(1)
        self.assertTrue(done)
        self.cycles(3)
        self.put("sign_ins", "three", "value 3 sign_ins")       # the next change of anything in the app
        self.cycles(3)
        self.assertEqual(self.holds("sign_ins"), {"one": "value 2 sign_ins", "two": "value 2 sign_ins", "three": "value 3 sign_ins"})

    def test_app_renews_its_sign_in_while_it_is_read(self) -> None:
        self.start_with({"one": "value 1"})
        self.put("sign_ins", "one", "value 2 sign_ins")
        real, done = portal_secrets.read, []

        def read(app):
            out = real(app)
            if not done:
                done.append(1)
                self.put("sign_ins", "one", "value 3 sign_ins")
            return out
        with mock.patch.object(portal_secrets, "read", read):
            self.cycles(1)
        self.cycles(3)
        self.assertEqual((self.here("sign_ins"), self.holds("sign_ins")), ({"one": "value 3 sign_ins"},) * 2)

    def test_every_password_deleted_by_the_person_stays_deleted(self) -> None:
        self.start_with({"one": "value 1", "two": "value 1"})
        for name in ("one", "two"):
            self.put("passwords", name, None)       # the keyring and its mark are the ones synced last
        self.cycles(3)
        self.assertEqual(self.holds("passwords"), {})

    def test_edited_after_an_older_store_was_put_back(self) -> None:
        """The author's "found, not changed": is the edit kept anywhere?"""
        for kind in ("passwords", "wifi"):
            with self.subTest(kind):
                if kind == "passwords":
                    self.start_with({"one": "value 1", "two": "value 1"})
                old = self.backup()
                self.put(kind, "two", f"value 2 {kind}")
                self.cycles()
                self.restore(old)
                self.put(kind, "one", f"edited {kind}")
                self.cycles(3)
                self.assertIn(f"edited {kind}", json.dumps([self.here(kind), self.holds(kind)]))

    def swapped_before_the_comparison(self, kind: str) -> None:
        self.start_with({"one": "value 1", "two": "value 1", "three": "value 1"})
        old = self.backup()
        self.put(kind, "one", f"value 2 {kind}")
        self.put(kind, "added", f"value 2 {kind}")
        self.cycles()
        part = getattr(self.sync, kind)
        real, done = (part.keyring if kind == "passwords" else self.sync.engine), []
        name = "search" if kind == "passwords" else "fetch"
        call = getattr(real, name)

        def swap(*args, **kw):
            out = call(*args, **kw)
            if not done and (kind == "wifi" or args[0].get("luma:sync")):
                done.append(1)
                self.restore(old)               # between reading the items and reading the mark
            return out
        with mock.patch.object(real, name, swap):
            part.run()
        self.assertTrue(done)
        self.cycles(3)
        self.assertEqual(self.holds(kind), {n: f"{v} {kind}" for n, v in
                                            (("one", "value 2"), ("added", "value 2"), ("two", "value 1"), ("three", "value 1"))})

    def test_keyring_put_back_between_its_items_and_its_mark(self) -> None:
        self.swapped_before_the_comparison("passwords")

    def test_networks_put_back_between_the_profiles_and_the_mark(self) -> None:
        self.swapped_before_the_comparison("wifi")

    def agent(self, value: str = "agent 1") -> dict:
        path = self.nm.make("agent", psk=None)
        self.agent_path = path
        profile = self.nm.profiles[path]["settings"]
        profile[wifi.SECURITY]["psk-flags"] = wifi.AGENT_OWNED
        self.sync.wifi._keyring = self.keyring
        key = {SCHEMA: NM_SCHEMA, "connection-uuid": profile["connection"]["uuid"], "setting-name": wifi.SECURITY, "setting-key": "psk"}
        self.keyring.add("nm", key, value)
        return key

    def test_wifi_goes_on_while_the_keyring_is_locked(self) -> None:
        """One network keeps its password in the keyring, and the keyring stays locked (automatic sign-in)."""
        self.start_with({"one": "value 1"})
        self.agent()
        self.cycles()
        real = self.keyring.nm_secret

        def nm_secret(*args):
            if self.keyring.locked:
                raise RuntimeError("the keyring is locked")
            return real(*args)
        self.keyring.nm_secret = nm_secret
        self.keyring.locked = True
        member = self.members[self.account]
        self.elsewhere("sign_ins", "x", "value 1 sign_ins")
        member.nm, other = FakeNetworkManager(), FakeKeyring()
        member.ring = other
        member.parts = {"wifi": wifi.Wifi(member.engine, member.local, member.hub.device, backend=member.nm, keyring=other)}
        self.elsewhere("wifi", "two", "value 1 wifi")
        self.put("wifi", "three", "value 1 wifi")
        self.cycles(3)
        here = {v["settings"][wifi.WIRELESS]["ssid"].decode() for v in self.nm.profiles.values()}
        self.assertEqual(here, {"one", "two", "three", "agent"})
        self.assertIn("three", self.holds("wifi"))

    def test_wifi_password_moved_out_of_a_keyring_that_had_lost_it(self) -> None:
        self.start_with({"one": "value 1"})
        self.agent()
        self.cycles()
        self.keyring.items, self.keyring.said = [], {}
        self.cycles(2)                          # the account's is stored again
        self.assertEqual(self.holds("wifi")["agent"], "agent 1")
        profile = self.nm.profiles[self.agent_path]
        profile["settings"][wifi.SECURITY]["psk-flags"] = 0         # the person: for all users, with the new password
        profile["secrets"] = {wifi.SECURITY: {"psk": "new"}}
        self.cycles(2)
        self.assertEqual(profile["secrets"][wifi.SECURITY]["psk"], "new")
        self.assertEqual(self.holds("wifi")["agent"], "new")

    def test_keyring_of_the_persons_other_computer(self) -> None:
        """The same account: a keyring copied over from another computer of theirs syncs as it did before."""
        self.start_with({"one": "value 1"})
        ring = copy.deepcopy((self.keyring.items, self.keyring.said))
        ring[0].append({"label": "new", "attributes": base.secret_item("new"), "secret": "value 2 passwords", "type": "text/plain", "modified": 99})
        # a computer set up new (nothing of Connect on it), signed in to the same account, with the old keyring
        import shutil
        shutil.rmtree(self.home / ".local/state", ignore_errors=True)
        shutil.rmtree(self.home / ".local/share/luma", ignore_errors=True)
        shutil.rmtree(self.home / "keys", ignore_errors=True)
        self.keyring.items, self.keyring.said = ring
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.holds("passwords"), {"one": "value 1 passwords", "new": "value 2 passwords"})

    def test_old_store_put_back_then_signed_in_again(self) -> None:
        """History 2045: an item kept apart after B's time, an old store put back, the same account signed in again before a pass."""
        self.start_with({"one": "value 1", "two": "value 1"})
        old = self.backup()
        self.elsewhere("passwords", "one", "value 2 passwords")
        self.cycles()
        self.sign_in(self.other)
        self.cycles()
        self.put("passwords", "one", "of B passwords")
        self.cycles()
        self.sign_in(self.account)
        self.cycles(3)
        self.restore(old)
        self.sign_in(self.account)
        self.cycles(3)
        self.assertEqual(self.holds("passwords")["one"], "value 2 passwords")

    def test_deleted_then_signed_in_again_then_made_again(self) -> None:
        """Histories 2063, 2140; the author's first "found, not changed"."""
        self.start_with({"one": "value 1", "two": "value 1", "three": "value 1"})
        self.put("passwords", "one", None)
        self.cycles()
        self.sign_in(self.account)
        self.cycles()
        self.put("passwords", "one", "value 2 passwords")
        self.cycles(3)
        self.assertEqual(self.here("passwords").get("one"), "value 2 passwords")

    def test_leak_after_a_take_over_of_what_the_other_account_made_later(self) -> None:
        """B took over what was here. A signs in again: what A makes from then on isn't covered by that answer."""
        self.start_with({"one": "value 1", "two": "value 1"})
        self.sign_in(self.other)
        self.sync.owners.path.write_text("not json")
        self.sync = self.start()
        self.cycles()
        self.assertIn("passwords", self.sync.claim_device_data())
        self.cycles()
        self.sign_in(self.account)
        self.cycles()
        self.keyring.items, self.keyring.said = [], {}          # A forgot the keyring's password: a new one
        self.put("passwords", "late", "later of A")
        self.cycles()
        of_a = self.backup()
        self.put("passwords", "late", None)
        self.cycles()
        self.assertNotIn("later of A", json.dumps(self.holds("passwords", self.other)))
        self.sign_in(self.other)
        self.cycles(3)
        self.restore(of_a)
        self.cycles(3)
        self.assertNotIn("later of A", json.dumps(self.holds("passwords", self.other)))

    def test_network_manager_that_allows_no_profile(self) -> None:
        """put_mark is refused for good: what was synced stays right and nothing is written over and over."""
        self.start_with({"one": "value 1", "two": "value 1"})

        def refused(_said):
            raise wifi.BackendError("Insufficient privileges", "permission")
        self.nm.put_mark = refused
        self.put("wifi", "one", "value 2 wifi")
        self.cycles(3)
        self.put("wifi", "two", None)
        self.cycles(3)
        self.assertEqual(self.holds("wifi"), {"one": "value 2 wifi"})


for name in [n for n in dir(T) if n.startswith("test")]:
    setattr(StoresPutBackTests, name, None)
del T

if __name__ == "__main__":
    unittest.main()
