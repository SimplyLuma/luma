# SPDX-License-Identifier: Apache-2.0
"""Calls that name the account whose data they are about (ADR-057 §1.8)."""
from __future__ import annotations

import os
import unittest

from apps_harness import Device
from luma_connect_sync.apps_api.limits import ApiError
from test_apps_accounts import Case, SignedOut
from test_apps_dbus import AnotherAccount, Gio, GLib

PROBE = "v1.-.0"        # a token of no store: what the libraries send to name the account before a call without options


class Named(AnotherAccount):
    def setUp(self):
        super().setUp()
        self.mine, self.first = self.a.dev, self.status()

    def back(self) -> None:
        self.attach(self.a, self.mine)

    def status(self) -> str:
        return self.call(self.frontend, "GetStatus", "", (), "(a{sv})")[0][0]["account"]

    @staticmethod
    def options(account) -> dict:
        return {} if account is None else {"account": GLib.Variant("s", account)}

    def put(self, name: str, account=None, base: str = "") -> dict:
        return self.call(self.frontend, "Save", "sa(says)a{sv}", ("saves", [(name, b"1", base)], self.options(account)),
                         "(aa{sv})")[0][0][0]

    def fetch(self, token: str = "", account=None):
        (records, token, more), _ = self.call(self.frontend, "FetchChanges", "ssa{sv}", ("saves", token, self.options(account)),
                                              "(aa{sv}sb)")
        return {r["name"] for r in records}, token, more

    def remove(self, name: str, base: str, account=None):
        return self.call(self.frontend, "Delete", "sa(ss)a{sv}", ("saves", [(name, base)], self.options(account)), "(aa{sv})")[0][0]

    def asset(self, account):
        fds, fd = Gio.UnixFDList.new(), os.memfd_create("f", os.MFD_ALLOW_SEALING)
        index = fds.append(fd)
        os.close(fd)
        self.call(self.frontend, "PutAsset", "ssshsa{sv}", ("saves", "of-a", "f", index, "", self.options(account)), "(a{sv})", fds)

    def unnamed(self) -> tuple:
        zone, version = "saves", "0" * 32
        return (("RemoveAsset", "ssss", (zone, "of-a", "f", "")), ("ResolveSiblings", "sss", (zone, "of-a", version)),
                ("Lease", "ssub", (zone, "of-a", 60, False)), ("Release", "ss", (zone, "of-a")),
                ("PinAsset", "sssb", (zone, "of-a", "f", True)), ("EvictAsset", "sss", (zone, "of-a", "f")),
                ("DeleteZone", "s", (zone,)), ("Get", "ss", (zone, "of-a")), ("List", "ssu", (zone, "", 0)),
                ("OpenAsset", "ssss", (zone, "of-a", "f", "")), ("RequestAsset", "sss", (zone, "of-a", "f")),
                ("GetLease", "ss", (zone, "of-a")))

    def forget_zone(self):
        self.call(self.frontend, "DeleteZone", "s", ("saves",), "()")

    def changed(self, call, *args) -> None:
        with self.assertRaises(GLib.Error) as caught:
            call(*args)
        self.assertIn(".AccountChanged", caught.exception.message)

    def here(self) -> set:
        """What the account signed in now holds for the app on this device."""
        api = self.a.api
        return {row["name"] for store in api.stores.values() if store.key.endswith("@" + api.binding.scope)
                for row in store.names("saves", "", 100)}

    def test_a_call_that_names_another_account_is_refused(self):
        self.assertEqual(self.put("named", self.first)["outcome"], "saved")
        self.switch()
        for _ in range(2):
            self.changed(self.put, "late", self.first)
            self.changed(self.remove, "named", "", self.first)
            self.changed(self.fetch, "", self.first)
            self.changed(self.fetch, PROBE, self.first)
            self.changed(self.asset, self.first)
            self.assertEqual(self.here(), set())
            second = self.status()                              # asking changes nothing about it
        self.assertEqual(self.put("theirs", second)["outcome"], "saved")        # no need to read before
        self.assertEqual(self.fetch("", second)[0], {"theirs"})
        self.back()
        self.changed(self.put, "late", second)
        self.assertEqual(self.put("late", self.first)["outcome"], "saved")
        self.assertEqual(self.here(), {"of-a", "named", "late"})

    def test_calls_without_options_wait_for_a_name(self):
        self.put("named", self.first)
        self.switch()
        second = self.status()
        for restart in (False, True):
            if restart:
                self.restart(lambda: None)
                self.assertEqual(self.status(), second)
            for method, signature, args in self.unnamed():
                with self.subTest(method, restart=restart):
                    self.changed(self.call, self.frontend, method, signature, args, "r")
        self.changed(self.fetch, PROBE, self.first)
        self.changed(self.forget_zone)
        self.assertEqual(self.fetch(PROBE, second), (set(), "", True))
        self.forget_zone()

    def test_a_restart_with_a_switch_meanwhile(self):
        self.put("named", self.first)
        self.restart(self.switch)
        self.changed(self.forget_zone)
        self.changed(self.put, "late", self.first)
        self.assertEqual(self.here(), set())

    def test_back_again_the_name_of_the_other_one_counts_no_more(self):
        self.put("named", self.first)
        self.switch()
        self.put("theirs", self.status())
        self.back()
        self.status()
        self.changed(self.forget_zone)
        self.assertEqual(self.here(), {"of-a", "named"})

    def test_one_that_never_names_goes_on_once_it_asked(self):
        self.switch()
        self.status()
        self.assertEqual(self.put("late")["outcome"], "saved")
        self.forget_zone()

    def test_the_account_is_text(self):
        with self.assertRaises(GLib.Error) as caught:
            self.call(self.frontend, "FetchChanges", "ssa{sv}", ("saves", "", {"account": GLib.Variant("x", 1)}), "(aa{sv}sb)")
        self.assertIn(".Invalid", caught.exception.message)

    def test_subscribe_is_answered_whoever_is_signed_in(self):
        self.put("named", self.first)
        self.switch()
        self.changed(self.put, "late", self.first)
        self.call(self.frontend, "Subscribe", "as", (["saves"],), "()")

    def test_an_edit_over_a_version_of_the_other_account(self):
        base = self.put("diary", self.first)["record"]["version"]
        self.switch()
        second = self.status()
        self.assertEqual(self.fetch("", second), (set(), self.fetch("", second)[1], False))
        result = self.put("diary", second, base)
        self.assertEqual((result["outcome"], self.here()), ("conflict", set()))

    def test_a_long_name_is_refused_and_not_kept(self):
        for account in ("x" * 1_000_000, "", "-", "\U0001f600", self.first + " "):
            self.changed(self.fetch, PROBE, account)
            self.assertNotIn(account or "-", [item for known in self.a.api.told.values() for item in known])
        self.assertEqual(self.put("named", self.first)["outcome"], "saved")


class Nobody(Case):
    rebuilt = SignedOut.rebuilt

    def test_nobodys_data_is_the_first_ones_and_no_other_ones(self):
        c = Device(self, "New computer")
        c.install()
        c.allow()
        c.api = self.rebuilt(c, account=None, device="", fresh=True)
        c.api.named(c.ctx(), "")
        self.save(c, "rom/first", b"before any account")
        self.enrol(c, self.other)
        c.api.delete_zone(c.ctx(), "library")                  # the same store: the app goes on
        c.api.named(c.ctx(), "")
        self.save(c, "rom/second", b"still it")
        self.enrol(c, self.account, self.b.dev)
        for _ in range(2):
            with self.assertRaises(ApiError) as caught:
                c.api.named(c.ctx(), "")
            self.assertEqual(caught.exception.kind, "account_changed")
            c.api.get_status(c.ctx())


del AnotherAccount, Case, SignedOut


if __name__ == "__main__":
    unittest.main()
