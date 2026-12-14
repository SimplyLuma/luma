# SPDX-License-Identifier: Apache-2.0
"""A store that is empty, older or another account's for a while (store_mark.py): nothing is deleted because of it, no old
value replaces a newer one, what was deleted stays deleted, and nothing of another account is sent."""
from __future__ import annotations

import copy
import json
import os
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_device_data as base  # noqa: E402
from fakes_wifi_passwords import FakeKeyring, FakeNetworkManager  # noqa: E402
from luma_connect_sync import passwords, portal_secrets, store_mark, wifi  # noqa: E402
from luma_connect_sync.passwords import NM_SCHEMA, SCHEMA  # noqa: E402

HELD = base.DeviceDataTests
KINDS = ("passwords", "wifi", "sign_ins")


class StoreMarkTests(HELD):
    def setUp(self) -> None:
        super().setUp()
        folder = self.home / ".var/app" / base.APP / "data/keyrings"
        folder.mkdir(parents=True)
        self.ring_file, self.mark_file, self.time = folder / "default.keyring", folder / ".luma-sync", 1
        self.clock = 1
        patch = mock.patch.object(portal_secrets, "_stamp", lambda _a: [len(json.dumps(self.portal)), self.time] if self.portal else [])
        patch.start()
        self.addCleanup(patch.stop)

    def _portal_write(self, app: str, entries: list[dict]) -> None:
        super()._portal_write(app, entries)
        self.time = self.clock = self.clock + 1

    # -- one word for the three stores: what is in them, by name
    def put(self, kind: str, name: str, value: str | None) -> None:
        if kind == "passwords":
            self.keyring.items = [i for i in self.keyring.items if i["attributes"].get("account") != name]
            if value:
                self.keyring.add(name, base.secret_item(name), value)
        elif kind == "wifi":
            for found in self.nm.by_ssid(name):
                del self.nm.profiles[found["path"]]
            if value:
                self.nm.make(name, psk=value)
        else:
            self.time = self.clock = self.clock + 1
            self.ring_file.write_text("sealed")
            self.portal = [e for e in self.portal if e["attributes"]["service"] != name]
            if value:
                self.portal.append({"label": name, "attributes": {"service": name}, "content_type": "text/plain", "secret": value})

    def here(self, kind: str) -> dict:
        if kind == "passwords":
            return self.secrets()
        if kind == "wifi":
            return {v["settings"][wifi.WIRELESS]["ssid"].decode(): v["secrets"][wifi.SECURITY]["psk"] for v in self.nm.profiles.values()}
        return {e["attributes"]["service"]: e["secret"] for e in self.portal}

    def backup(self) -> list:
        mark = self.mark_file.read_text() if self.mark_file.exists() else None
        return copy.deepcopy([self.keyring.items, self.keyring.said, self.nm.profiles, self.nm.said, self.portal, self.time, mark])

    def restore(self, saved: list) -> None:
        self.keyring.items, self.keyring.said, self.nm.profiles, self.nm.said, self.portal, self.time, mark = copy.deepcopy(saved)
        self.mark_file.unlink(missing_ok=True)
        if mark is not None:
            self.mark_file.write_text(mark)

    def holds(self, kind: str, account: str | None = None) -> dict:
        held = self.held_by(account or self.account)
        if kind == "wifi":
            return {bytes.fromhex(r["ssid"]).decode(): r["secret"][f"{wifi.SECURITY}/psk"] for r in held.get("wifi", {}).values() if not r.get("gone")}
        rows = held.get("keychain", {})
        if kind == "passwords":
            return {r["attributes"]["account"]: r["secret"] for n, r in rows.items() if n.startswith("item:") and not r.get("gone")}
        return {e["attributes"]["service"]: e["secret"] for n, r in rows.items() if n.startswith("portal:") for e in r["items"]}

    def elsewhere(self, kind: str, name: str, value: str | None) -> None:
        """The account's other device, in the records the versions before this one write."""
        member = self.members[self.account]
        if kind == "sign_ins":
            key = self.target().keychain_name
            member.engine.fetch("keychain")
            record = member.engine.get("keychain", key)[1]
            entry = {"label": name, "attributes": {"service": name}, "content_type": "text/plain", "secret": value}
            member.engine.save("keychain", key, {**record, "items": [*record["items"], entry]})
            return
        if not hasattr(member, "ring"):
            member.ring, member.nm = FakeKeyring(), FakeNetworkManager()
            member.parts = {"passwords": passwords.Passwords(member.engine, member.local, member.hub.device, "computer", keyring=member.ring,
                                                             entries=[], installed=set),
                            "wifi": wifi.Wifi(member.engine, member.local, member.hub.device, backend=member.nm)}
        member.parts[kind].run()
        if kind == "passwords":
            member.ring.items = [i for i in member.ring.items if i["attributes"]["account"] != name or value]
            if value:
                member.ring.store(name, base.secret_item(name), value)
        else:
            for found in member.nm.by_ssid(name):
                if value:
                    member.nm.update(found["path"], {}, {wifi.SECURITY: {"psk": value}})
                else:
                    del member.nm.profiles[found["path"]]
            if value and not member.nm.by_ssid(name):
                member.nm.make(name, psk=value)
        member.parts[kind].run()

    def start_with(self, values: dict) -> None:
        for kind in KINDS:
            for name, value in values.items():
                self.put(kind, name, f"{value} {kind}")
        self.sign_in(self.account)
        self.cycles()

    def same(self, values: dict, kinds=KINDS, left: tuple = ()) -> None:
        for kind in kinds:
            want = {name: f"{value} {kind}" for name, value in values.items()}
            self.assertEqual(self.holds(kind), want, f"the account's {kind}")
            self.assertEqual({n: v for n, v in self.here(kind).items() if n not in left}, want, f"this device's {kind}")

    # -- 1. empty, older, locked
    def emptied(self, values: dict) -> None:
        self.start_with(values)
        self.keyring.items, self.keyring.said, self.nm.profiles, self.nm.said, self.portal = [], {}, {}, None, []
        self.cycles(2)
        if since := self.sync.local.get("wifi_empty_since"):        # five minutes later
            self.sync.local.put("wifi_empty_since", since - 301)
        self.cycles(2)
        self.same(values, ("passwords", "wifi"))
        self.assertEqual(self.holds("sign_ins"), {n: f"{v} sign_ins" for n, v in values.items()})

    def test_an_empty_store_deletes_nothing(self) -> None:
        self.emptied({"one": "value one", "two": "value two", "three": "value three"})

    def test_an_empty_store_deletes_nothing_with_one_item(self) -> None:
        self.emptied({"one": "only value"})

    def test_an_older_store_brings_no_old_value_and_no_deleted_item_back(self) -> None:
        self.start_with({"here": "value 1", "there": "value 1", "gone here": "value 1", "gone there": "value 1", "kept": "value 1"})
        old = self.backup()
        for kind in KINDS:
            self.put(kind, "here", f"value 2 {kind}")
            self.put(kind, "added", f"value 2 {kind}")
            if kind != "sign_ins":                  # nothing deletes an app's sign-in elsewhere
                self.put(kind, "gone here", None)
        self.cycles()
        for kind in KINDS:
            self.elsewhere(kind, "there", f"value 2 {kind}")
        for kind in ("passwords", "wifi"):
            self.elsewhere(kind, "gone there", None)
        self.cycles()
        now = {"here": "value 2", "there": "value 2", "added": "value 2", "kept": "value 1"}
        left = ("gone there",)      # here before Sync: kept and not sent, as ever
        self.same(now, ("passwords", "wifi"), left)
        both = {"gone here": "value 1", "gone there": "value 1"}
        self.same({**now, **both}, ("sign_ins",))
        for again in range(2):
            self.restore(old)
            self.cycles(3)
            self.same(now, ("passwords", "wifi"), left)
            self.same({**now, **both}, ("sign_ins",))
        # and the next real changes count
        for kind in KINDS:
            self.put(kind, "kept", f"value 3 {kind}")
            self.put(kind, "here", None)
        self.cycles()
        now = {"there": "value 2", "added": "value 2", "kept": "value 3"}
        self.same(now, ("passwords", "wifi"), left)

    def killed_at_the_mark(self, written: bool) -> None:
        """The mark is in the store or in the state only: what is deleted then is deleted."""
        self.start_with({"one": "value 1", "two": "value 1", "three": "value 1"})
        for kind in ("passwords", "wifi"):
            self.put(kind, "two", f"value 2 {kind}")
            real = store_mark.Mark.renew

            def killed(mark, always=False):
                write = mark.write

                def end(said):
                    if written:
                        write(said)
                    raise KeyboardInterrupt
                mark.write = end
                real(mark, always)
            with mock.patch.object(store_mark.Mark, "renew", killed):
                with self.assertRaises(KeyboardInterrupt):
                    getattr(self.sync, kind).run()
            self.sync = self.start()
            self.put(kind, "one", None)
            self.cycles(3)
            self.same({"two": "value 2", "three": "value 1"}, (kind,))

    def test_a_deletion_stays_one_when_the_process_ended_before_the_mark(self) -> None:
        self.killed_at_the_mark(False)

    def test_a_deletion_stays_one_when_the_process_ended_after_the_mark(self) -> None:
        self.killed_at_the_mark(True)

    def test_the_last_item_deleted_here_is_deleted(self) -> None:
        self.start_with({"one": "only value"})
        for kind in ("passwords", "wifi"):
            self.put(kind, "one", None)
        self.cycles()
        self.same({}, ("passwords", "wifi"))

    def test_an_item_that_cant_be_read_is_not_deleted(self) -> None:
        self.start_with({"one": "value 1", "two": "value 1"})
        next(i for i in self.keyring.items if i["attributes"]["account"] == "one")["secret"] = None
        self.put("passwords", "two", "value 2 passwords")
        self.cycles()
        self.assertEqual(self.holds("passwords"), {"one": "value 1 passwords", "two": "value 2 passwords"})

    def test_a_keyring_without_or_with_an_older_wifi_password(self) -> None:
        self.start_with({"one": "value 1"})
        path = self.nm.make("agent", psk=None)
        profile = self.nm.profiles[path]["settings"]
        profile[wifi.SECURITY]["psk-flags"] = wifi.AGENT_OWNED
        self.sync.wifi._keyring = self.keyring
        key = {SCHEMA: NM_SCHEMA, "connection-uuid": profile["connection"]["uuid"], "setting-name": wifi.SECURITY, "setting-key": "psk"}
        self.keyring.add("nm", key, "agent 1")
        self.cycles()
        old = copy.deepcopy((self.keyring.items, self.keyring.said))
        self.keyring.store("nm", key, "agent 2")
        self.cycles()
        self.assertEqual(self.holds("wifi")["agent"], "agent 2")
        for items, said in (old, ([], {})):
            self.keyring.items, self.keyring.said = copy.deepcopy(items), copy.deepcopy(said)
            self.cycles(3)
            self.assertEqual(self.holds("wifi")["agent"], "agent 2")
            self.assertEqual(self.keyring.find(key)[0]["secret"], "agent 2")

    def test_a_renewed_app_sign_in_stays_renewed(self) -> None:
        self.start_with({"one": "value 1"})
        for n in range(2, 70):
            self.put("sign_ins", "one", f"value {n} sign_ins")
            if n < 5 or n > 66:
                self.cycles()
                self.same({"one": f"value {n}"}, ("sign_ins",))

    # -- 2. another account's
    def put_back_from_the_other(self, join: bool) -> None:
        self.start_with({"one": "value 1", "two": "value 1"})
        a = {kind: self.holds(kind) for kind in KINDS}
        self.sign_in(self.other, join=join)
        self.sync.cycle()
        for kind in KINDS:
            self.put(kind, "one", f"of B {kind}")
            self.put(kind, "b", f"of B {kind}")
        self.sync.cycle()
        of_b = self.backup()
        self.sign_in(self.account)
        self.cycles(3)
        for kind in KINDS:          # tidied up here, then worked on as A
            self.put(kind, "b", None)
            self.put(kind, "one", f"value 2 {kind}")
        self.cycles(3)
        for sign_in_again in (False, True):
            self.restore(of_b)
            if sign_in_again:
                self.sign_in(self.account)
            self.cycles(3)
            for kind in KINDS:
                self.assertNotIn("of B", json.dumps(self.holds(kind)), f"{kind} {sign_in_again}")
                self.assertEqual(set(self.holds(kind)), set(a[kind]), kind)
        self.assertNotIn("value", json.dumps([self.holds(k, self.other) for k in KINDS] if join else ""))

    def test_a_store_from_another_accounts_time_put_back_later_sends_nothing(self) -> None:
        self.put_back_from_the_other(True)

    def test_a_store_from_a_sign_in_that_never_joined_sends_nothing(self) -> None:
        self.put_back_from_the_other(False)

    def test_there_and_back_for_each_kind(self) -> None:
        self.start_with({"one": "value 1", "two": "value 1"})
        self.sign_in(self.other)
        self.cycles()
        for kind in KINDS:
            self.put(kind, "two", f"of B {kind}")
        self.cycles()
        for kind in KINDS:
            self.assertEqual(self.holds(kind, self.other), {}, kind)
        self.sign_in(self.account)
        self.cycles(3)
        for kind in KINDS:
            self.assertEqual(self.holds(kind), {"one": f"value 1 {kind}", "two": f"value 1 {kind}"})
            self.assertEqual(self.here(kind)["two"], f"of B {kind}")
            self.put(kind, "new", f"value 3 {kind}")
        self.cycles(2)
        for kind in ("passwords", "wifi"):
            self.assertEqual(self.holds(kind), {"one": f"value 1 {kind}", "two": f"value 1 {kind}", "new": f"value 3 {kind}"})

    def test_an_app_unchanged_under_the_other_account_goes_on_syncing(self) -> None:
        self.start_with({"one": "value 1"})
        self.sign_in(self.other)
        self.cycles()
        self.sign_in(self.account)
        self.cycles(3)
        self.put("sign_ins", "one", "value 2 sign_ins")
        self.cycles()
        self.same({"one": "value 2"}, ("sign_ins",))

    def test_a_store_put_back_while_a_pass_runs_is_compared_by_the_next(self) -> None:
        self.start_with({"one": "value 1", "two": "value 1"})
        old = self.backup()
        for kind in ("passwords", "wifi"):
            self.put(kind, "one", f"value 2 {kind}")
            self.put(kind, "added", f"value 2 {kind}")
        self.cycles()
        for kind in ("passwords", "wifi"):
            self.put(kind, "two", f"value 3 {kind}")
            real = self.sync.engine.save_many

            def swap(*args, **kw):
                answers = real(*args, **kw)
                self.restore(old)
                return answers
            with mock.patch.object(self.sync.engine, "save_many", swap):
                getattr(self.sync, kind).run()
            self.cycles(3)
            self.assertEqual(self.holds(kind), {n: f"{v} {kind}" for n, v in (("one", "value 2"), ("added", "value 2"), ("two", "value 3"))})

    def history(self, seed: int) -> None:
        """Changes on two devices and stores put back at random: the account always has what was changed last."""
        rng, n, names, saved = random.Random(seed), 0, ("a", "b", "c", "d"), []
        self.start_with({"a": "value 0", "b": "value 0"})
        want = {kind: {"a": f"value 0 {kind}", "b": f"value 0 {kind}"} for kind in KINDS}
        for kind in ("passwords", "wifi"):
            self.elsewhere(kind, "a", f"value 0 {kind}")        # the other device is there from the start
        for step in range(14):
            kind, name, n, what = rng.choice(KINDS), rng.choice(names), n + 1, rng.random()
            value = None if rng.random() < .3 and kind != "sign_ins" else f"value {n} {kind}"
            if what < .45 or what >= .65 and not saved:
                self.put(kind, name, value)
                if rng.random() < .3:
                    saved.append(self.backup())         # with a change that wasn't sent yet
            elif what < .65:
                if kind == "sign_ins" and not value:
                    continue
                self.elsewhere(kind, name, value)
            else:
                self.restore(rng.choice(saved))
                value = want[kind].get(name)
            want[kind].pop(name, None)
            if value:
                want[kind][name] = value
            self.cycles(2)
            if rng.random() < .4:
                saved.append(self.backup())
            for one in KINDS:
                self.assertEqual(self.holds(one), want[one], f"seed {seed}, step {step}: {one}")

    def test_histories(self) -> None:
        self.history(1)

    def test_another_history(self) -> None:
        self.history(2)

    # -- the mark itself
    def test_a_mark_is_no_entry_and_says_nothing(self) -> None:
        self.start_with({"one": "value 1"})
        said = json.dumps([self.keyring.said, self.nm.said, self.mark_file.read_text()])
        for secret in ("value", "one", self.sync.hub.device, self.account):
            self.assertNotIn(secret, said)
        self.assertEqual(os.stat(self.mark_file).st_mode & 0o777, 0o600)
        self.assertIsNotNone(passwords.never({SCHEMA: passwords.MARK_SCHEMA, "kind": "passwords", passwords.MARK: "1"}))
        self.assertTrue(store_mark.valid(self.keyring.said["passwords"]))
        before = copy.deepcopy([self.keyring.said, self.nm.said, self.mark_file.read_text()])
        self.cycles(3)
        self.assertEqual([self.keyring.said, self.nm.said, self.mark_file.read_text()], before)


for name in [n for n in dir(HELD) if n.startswith("test")]:
    setattr(StoreMarkTests, name, None)
del HELD


if __name__ == "__main__":
    unittest.main()
