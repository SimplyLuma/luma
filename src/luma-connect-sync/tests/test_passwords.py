# SPDX-License-Identifier: Apache-2.0
"""Sign-ins in the keyring between devices (ADR-054 §3 "Keychain", hazard review row 23), against the fake Hub and
a fake keyring."""
from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from fakes_wifi_passwords import FakeKeyring
from test_sync import Base

from luma_connect_sync import passwords
from luma_connect_sync.passwords import MARK, SCHEMA, Entry, Passwords
from luma_connect_sync.sync import PHASE_ONE, Sync

NOTHING = {"sent": 0, "applied": 0, "added": 0, "removed": 0, "kept": 0, "skipped": 0}
LISTED = [Entry("org.example.Mail.Account", "", ("computer", "handheld")),
          Entry("org.example.TvPlayer.Account", "org.example.TvPlayer", ("tv",))]
MAIL = {SCHEMA: "org.example.Mail.Account", "account": "me@example.org"}


class PasswordTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b, self.tv, self.tv2 = (self.device(n) for n in ("Desktop", "Phone", "Television", "Bedroom TV"))
        pending = self.a.account.begin_setup()
        self.a.account.setup(pending.entropy)
        for device in (self.b, self.tv, self.tv2):
            self.joined(self.a, device)
        self.keyrings = {name: FakeKeyring() for name in ("a", "b", "tv", "tv2")}
        self.installed = {"tv": {"flatpak:org.example.TvPlayer"}, "tv2": {"flatpak:org.example.TvPlayer"}}
        classes = {"a": "computer", "b": "handheld", "tv": "tv", "tv2": "tv"}
        devices = {"a": self.a, "b": self.b, "tv": self.tv, "tv2": self.tv2}
        self.p = {name: Passwords(devices[name].engine, devices[name].local, devices[name].hub.device, classes[name],
                                  keyring=self.keyrings[name], installed=lambda name=name: self.installed.get(name, set()),
                                  entries=LISTED) for name in devices}

    def run_all(self, *names: str) -> dict:
        return {name: self.p[name].run() for name in names or ("a", "b", "tv", "tv2")}

    def quiet(self) -> None:
        self.run_all()
        writes = {name: k.writes for name, k in self.keyrings.items()}
        for _ in range(2):
            for name in self.p:
                self.assertEqual(self.p[name].run(), NOTHING, f"{name} keeps changing")
        self.assertEqual({name: k.writes for name, k in self.keyrings.items()}, writes)

    def secret(self, name: str, attributes: dict) -> str | None:
        found = self.keyrings[name].find(attributes)
        return found[0]["secret"] if found else None

    # -------------------------------------------------------------- what syncs
    def test_only_items_apps_mark_or_list_go_and_never_device_credentials(self) -> None:
        k = self.keyrings["a"]
        k.add("Recipes sign-in", {SCHEMA: "org.example.Recipes", "user": "me", MARK: "1"}, "marked")
        k.add("Mail", MAIL, "listed")
        k.add("Unmarked", {SCHEMA: "org.example.Other", "user": "me"}, "stays")
        for attributes in ({SCHEMA: "org.projectluma.Connect.Token", "device": "d", MARK: "1"},
                           {SCHEMA: "org.projectluma.ConnectSync", "kind": "bundle", MARK: "1"},
                           {SCHEMA: "org.projectluma.Messages.Device", "account": "x", MARK: "1"},
                           {SCHEMA: "org.freedesktop.NetworkManager.Connection", "connection-uuid": "u", MARK: "1"},
                           {SCHEMA: "org.freedesktop.Secret.Generic", "unique": "ssh-store:/home/me/.ssh/id_ed25519", MARK: "1"},
                           {SCHEMA: "org.gnupg.Passphrase", "keygrip": "ABC", MARK: "1"},
                           {SCHEMA: "org.example.Sync", "device-id": "1234", MARK: "1"},
                           {SCHEMA: "org.example.Recipes", "user": "work", MARK: "device-only"}):
            k.add("never", attributes, "must not leave")
        k.add("Chromium Safe Storage", {"application": "chromium", MARK: "1"}, "must not leave")
        self.assertEqual(self.p["a"].run()["sent"], 2)
        self.a.engine.fetch(passwords.ZONE)
        sent = [v for _n, (_ver, v, _w) in self.a.engine.all(passwords.ZONE).items()]
        self.assertNotIn("must not leave", repr(sent))
        self.assertNotIn("stays", repr(sent))
        self.assertEqual(self.p["b"].run()["added"], 2)
        self.assertEqual(self.secret("b", {SCHEMA: "org.example.Recipes", "user": "me"}), "marked")
        self.assertEqual(self.secret("b", MAIL), "listed")
        self.quiet()

    def test_an_edit_follows_and_a_change_that_changes_nothing_isnt_written(self) -> None:
        self.keyrings["a"].add("Mail", MAIL, "one")
        self.keyrings["b"].add("Mail", MAIL, "one")              # b has the same sign-in already
        self.run_all("a", "b")
        self.assertEqual(self.keyrings["b"].writes, 0)
        self.keyrings["b"].store("Mail", MAIL, "two")
        self.assertEqual(self.p["b"].run()["sent"], 1)
        self.assertEqual(self.p["a"].run()["applied"], 1)
        self.assertEqual(self.secret("a", MAIL), "two")
        self.quiet()

    def test_newest_change_wins(self) -> None:
        self.keyrings["a"].add("Mail", MAIL, "start")
        self.run_all("a", "b")
        self.keyrings["a"].store("Mail", MAIL, "from a")
        self.keyrings["b"].store("Mail", MAIL, "from b")
        self.p["a"].run()
        self.p["b"].run()
        self.run_all("a", "b")
        self.assertEqual((self.secret("a", MAIL), self.secret("b", MAIL)), ("from b", "from b"))

    def test_an_item_a_receiver_keeps_on_its_device_isnt_replaced(self) -> None:
        self.keyrings["a"].add("Mail", MAIL, "account")
        self.p["a"].run()
        self.keyrings["b"].add("Mail", {**MAIL, MARK: "device-only"}, "b's own")
        self.assertEqual(self.p["b"].run()["kept"], 1)
        self.assertEqual((self.secret("b", MAIL), self.keyrings["b"].writes), ("b's own", 0))

    def test_the_receivers_never_list_wins_over_an_older_sender(self) -> None:
        # A device without today's never-list sent a device credential: nobody stores it.
        record = {"c": [1, 0, "old"], "label": "Connect", "attributes": {SCHEMA: "org.projectluma.Connect.Token", "device": "d"},
                  "secret": "token", "type": "text/plain"}
        self.a.engine.save(passwords.ZONE, passwords.name_of(record["attributes"]), record)
        self.p["b"].run()
        self.assertEqual(self.keyrings["b"].items, [])

    def test_an_item_stored_from_another_device_isnt_read_as_deleted_later(self) -> None:
        # a lists a schema this device's allow-list doesn't (a newer a): b stores it, and finds it by its attributes after.
        self.keyrings["a"].add("Notes", {SCHEMA: "org.example.Notes.Account", "user": "me"}, "pw")
        self.p["a"]._entries = LISTED + [Entry("org.example.Notes.Account", "", ("computer", "handheld"))]
        self.p["a"].run()
        self.p["b"].run()
        self.assertEqual(self.secret("b", {SCHEMA: "org.example.Notes.Account"}), "pw")
        self.quiet()
        self.assertEqual(self.secret("a", {SCHEMA: "org.example.Notes.Account"}), "pw")

    # -------------------------------------------------------------- TVs
    def test_a_tv_never_reads_the_vault_and_shares_its_own_apps_sign_ins_with_tvs(self) -> None:
        self.keyrings["a"].add("Mail", MAIL, "secret mail")
        self.keyrings["a"].add("Player", {SCHEMA: "org.example.TvPlayer.Account", "user": "me", MARK: "1"}, "computer's player")
        self.keyrings["tv"].add("Player", {SCHEMA: "org.example.TvPlayer.Account", "user": "tv"}, "tv player")
        self.keyrings["tv"].add("Other TV app", {SCHEMA: "org.example.Game", APP_ATTR: "org.example.NotOnTv2", MARK: "1"}, "x")
        self.installed["tv"] = self.installed["tv"] | {"flatpak:org.example.NotOnTv2"}
        self.run_all()
        self.assertEqual(self.secret("tv", MAIL), None)
        self.assertEqual(self.secret("tv2", MAIL), None)
        self.assertIsNone(self.secret("tv2", {"user": "me"}), "a computer's items never reach a TV")
        self.assertEqual(self.secret("tv2", {SCHEMA: "org.example.TvPlayer.Account", "user": "tv"}), "tv player")
        self.assertEqual(self.keyrings["tv2"].find({SCHEMA: "org.example.Game"}), [], "an app the TV doesn't have")
        self.assertEqual(self.secret("b", {SCHEMA: "org.example.TvPlayer.Account", "user": "tv"}), None, "and a TV's stay on TVs")
        self.quiet()

    def test_passwords_are_on_except_on_a_tv(self) -> None:
        self.assertIn("passwords", PHASE_ONE)
        on = {klass: Sync.settings(SimpleNamespace(local=self.a.local, device_class=klass))["categories"]["passwords"]
              for klass in ("computer", "handheld", "tv")}
        self.assertEqual(on, {"computer": True, "handheld": True, "tv": False})

    # -------------------------------------------------------------- deletes and a locked keyring
    def test_a_delete_removes_synced_copies_and_keeps_items_that_were_there_first(self) -> None:
        recipes = {SCHEMA: "org.example.Recipes", "user": "me", MARK: "1"}
        self.keyrings["a"].add("Kept", {SCHEMA: "org.example.Kept", MARK: "1"}, "k")
        self.keyrings["a"].add("Mail", MAIL, "pw")
        self.keyrings["a"].add("Recipes", recipes, "r")
        self.keyrings["b"].add("Recipes", recipes, "r")         # b had it before Sync started there
        self.run_all("a", "b")
        self.assertEqual(self.secret("b", MAIL), "pw")
        self.keyrings["a"].delete(MAIL)
        self.keyrings["a"].delete(recipes)
        self.assertEqual(self.p["a"].run()["sent"], 2)
        result = self.p["b"].run()
        self.assertEqual((result["removed"], result["kept"]), (1, 1))
        self.assertIsNone(self.secret("b", MAIL))
        self.assertEqual(self.secret("b", recipes), "r")
        self.quiet()

    def test_a_locked_keyring_is_never_read_as_empty(self) -> None:
        self.keyrings["a"].add("Mail", MAIL, "pw")
        self.keyrings["a"].add("Recipes", {SCHEMA: "org.example.Recipes", MARK: "1"}, "r")
        self.run_all("a", "b")
        self.keyrings["a"].locked = True
        self.assertEqual(self.p["a"].run(), NOTHING)
        self.assertEqual(self.p["a"].fingerprint(), "locked")
        self.keyrings["a"].locked = False
        self.keyrings["a"].items.clear()
        self.keyrings["a"].said.clear()                         # then a new, empty keyring: every item gone at once
        self.assertEqual(self.p["a"].run()["added"], 2, "the keyring started over: it takes the account's items again")
        self.assertEqual(self.secret("a", MAIL), "pw")
        self.p["b"].run()
        self.assertEqual(self.secret("b", MAIL), "pw")
        self.quiet()

    def test_the_allow_list_ships_and_reads(self) -> None:
        folder = Path(__file__).resolve().parent.parent / "data/sync/keychain.d"
        entries = passwords.allow_list([folder])
        self.assertTrue(entries)
        for entry in entries:
            self.assertIsNone(passwords.never({SCHEMA: entry.schema}), entry.schema)
            self.assertNotIn("tv", entry.classes)

    def test_a_listed_schema_can_ask_for_one_kind_of_item(self) -> None:
        entries = [Entry("org.example.Stream", "org.example.Stream", ("computer",), (("kind", "stream-key"),))]
        self.p["a"]._entries = entries
        k = self.keyrings["a"]
        k.add("Key", {SCHEMA: "org.example.Stream", "account": "main", "kind": "stream-key"}, "live_123")
        k.add("Sign-in", {SCHEMA: "org.example.Stream", "account": "main", "kind": "oauth"}, "refresh-token")
        self.p["a"].run()
        self.a.engine.fetch(passwords.ZONE)
        sent = repr([v for _n, (_ver, v, _w) in self.a.engine.all(passwords.ZONE).items()])
        self.assertIn("live_123", sent)
        self.assertNotIn("refresh-token", sent)

    def test_streamy_keys_are_listed_and_its_sign_ins_are_not(self) -> None:
        folder = Path(__file__).resolve().parent.parent / "data/sync/keychain.d"
        streamy = [e for e in passwords.allow_list([folder]) if e.app == "org.projectluma.Streamy"]
        self.assertEqual({e.schema for e in streamy}, {"org.projectluma.Streamy", "org.projectluma.Streamy.Destination"})
        self.assertTrue(all(dict(e.match) == {"kind": "stream-key"} and e.classes == ("computer",) for e in streamy))


APP_ATTR = passwords.APP


if __name__ == "__main__":
    unittest.main()
