#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A Flatpak app's sign-ins between two devices: a changed one stays changed, a removed one stays removed."""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from luma_connect_sync import portal_secrets  # noqa: E402
from luma_connect_sync.appdata import Target  # noqa: E402

TARGET = Target("org.example.Editor", "flatpak", None, "Editor", owner="example")


class Account:
    """The account's keychain zone, as both devices see it."""

    def __init__(self) -> None:
        self.record = None

    def refuses(self, *_names) -> bool:
        return False

    def zone(self, *_names, **_more):
        return None

    def get(self, _zone, _name):
        return 1, json.loads(json.dumps(self.record))

    def save(self, _zone, _name, record) -> None:
        self.record = json.loads(json.dumps(record))


class Device:
    def __init__(self, account: Account) -> None:
        self.account, self.notes, self.keyring, self.writes, self.opens = account, {}, {}, 0, True

    # -- the local notes
    def get(self, name, default=None):
        return json.loads(json.dumps(self.notes.get(name, default)))

    def put(self, name, value) -> None:
        self.notes[name] = json.loads(json.dumps(value))

    def delete(self, name) -> None:
        self.notes.pop(name, None)

    # -- the app
    def sign(self, who: str, secret: str | None) -> None:
        self.writes += 1
        if secret is None:
            self.keyring.pop(who, None)
        else:
            self.keyring[who] = secret

    def read(self, _app):
        return [{"label": who, "attributes": {"account": who}, "content_type": "text/plain", "secret": secret}
                for who, secret in self.keyring.items()] if self.opens else None

    def write(self, _app, entries) -> None:
        if not self.opens:
            raise RuntimeError("locked")
        for entry in entries:
            self.sign(entry["attributes"]["account"], entry["secret"])

    def sync(self) -> None:
        """One quiet point, as AppData.sync_app does it: what came first, then what changed here."""
        with mock.patch.multiple(portal_secrets, read=self.read, write=self.write, uses_portal=lambda _a: True,
                                 _stamp=lambda _a: [self.writes] if self.writes else []):
            portal_secrets.restore(self.account, self, TARGET)
            portal_secrets.publish(self.account, self, TARGET)


class PortalSecrets(unittest.TestCase):
    def setUp(self) -> None:
        self.account = Account()
        self.desk, self.sofa = Device(self.account), Device(self.account)
        self.desk.sign("a", "old")
        self.desk.sync()
        self.sofa.sync()
        self.assertEqual(self.sofa.keyring, {"a": "old"})

    def test_a_changed_one_stays_changed(self):
        self.desk.sign("a", "new")
        for device in (self.desk, self.sofa, self.desk, self.sofa):
            device.sync()
        self.assertEqual((self.desk.keyring, self.sofa.keyring), ({"a": "new"}, {"a": "new"}))
        self.assertEqual([entry["secret"] for entry in self.account.record["items"]], ["new"])

    def test_a_removed_one_does_not_come_back(self):
        self.desk.sign("b", "other")
        self.desk.sync()
        self.desk.sign("a", None)
        for device in (self.desk, self.sofa, self.desk):
            device.sync()
        self.assertEqual(self.desk.keyring, {"b": "other"})
        self.sofa.sign("c", "third")
        for device in (self.sofa, self.desk):
            device.sync()
        self.assertEqual(self.desk.keyring, {"b": "other", "c": "third"})

    def test_the_last_one_removed_leaves_the_account(self):
        self.desk.sign("a", None)
        self.desk.sync()
        self.assertEqual((self.desk.keyring, self.account.record["items"]), ({}, []))

    def test_ones_made_on_both_are_kept(self):
        self.desk.sign("b", "desk")
        self.sofa.sign("c", "sofa")
        for device in (self.desk, self.sofa, self.desk):
            device.sync()
        self.assertEqual(self.desk.keyring, {"a": "old", "b": "desk", "c": "sofa"})
        self.assertEqual(self.sofa.keyring, self.desk.keyring)

    def test_a_keyring_that_does_not_open_removes_nothing(self):
        self.desk.sign("b", "desk")
        self.desk.opens = False
        try:
            self.desk.sync()
        except RuntimeError:
            pass
        self.assertEqual([entry["secret"] for entry in self.account.record["items"]], ["old"])


if __name__ == "__main__":
    unittest.main()
