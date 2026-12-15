# SPDX-License-Identifier: Apache-2.0
"""Records read while the account key changes: none is passed over because its key came a moment later."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import crypto  # noqa: E402

ONE = {"kind": "flatpak", "id": "org.example.One"}


class KeyChangeReadTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.a, self.b = self.device("Desktop"), self.device("Laptop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        self.a.engine.save("apps", "zero", ONE)
        for device in (self.a, self.b):
            device.account.refresh()
            device.engine.refresh_zones()
            device.engine.fetch("apps")
        self.zone = self.a.engine.zone_id("apps")

    # ---- the long-poll lists the zones, and the settings pass reads them, before the cycle takes the new account key
    def test_change_before_a_key_change_is_read_by_the_pass_before_the_cycle(self) -> None:
        """b changes a setting, then replaces the recovery key (or removes a device). a wakes: list_zones and the
        settings pass fetch under a's old account key, then the cycle takes the new one."""
        self.b.engine.save("apps", "setting", ONE)
        self.b.account.replace_recovery()
        self.a.engine.refresh_zones()                   # service.poller: Sync.list_zones
        self.a.engine.fetch("apps")                     # service.poller: the settings pass
        self.a.account.refresh()                        # the cycle
        self.a.engine.refresh_zones()
        self.a.engine.fetch("apps")
        self.assertEqual(self.a.engine.get("apps", "setting")[1], ONE, "skipped as unreadable and never read again")

    def test_change_after_a_key_change_is_read_by_the_pass_before_the_cycle(self) -> None:
        """The same with the setting changed just after the new key."""
        self.b.account.replace_recovery()
        self.b.engine.refresh_zones()
        self.b.engine.save("apps", "setting", ONE)
        self.a.engine.refresh_zones()
        self.a.engine.fetch("apps")
        self.a.account.refresh()
        self.a.engine.refresh_zones()
        self.a.engine.fetch("apps")
        self.assertEqual(self.a.engine.get("apps", "setting")[1], ONE, "skipped as unreadable and never read again")

    def test_the_same_for_apps_own_records(self) -> None:
        self.b.account.replace_recovery()
        self.b.engine.refresh_zones()
        self.b.engine.save("apps", "setting", ONE)
        before = self.a.local.token(self.zone)
        self.a.engine.refresh_zones()
        rows, after, more = self.a.engine.changes_page(self.zone, before)
        self.assertEqual((rows, after, more), ([], before, False))
        self.a.account.refresh()
        self.a.engine.refresh_zones()
        rows, after, _more = self.a.engine.changes_page(self.zone, before)
        self.assertEqual([row[0] for row in rows], ["setting"])
        self.assertGreater(after, before)

    def test_a_forged_record_holds_nothing_up(self) -> None:
        self.a.engine.save("apps", "setting", ONE)
        with mock.patch.object(self.b.engine, "_open", side_effect=crypto.CryptoError("forged")):
            self.b.engine.refresh_zones()
            self.b.engine.fetch("apps")
        self.assertGreater(self.b.local.token(self.zone), 0)
        self.assertEqual(self.b.local.token(self.zone), self.b.engine.known("apps")["seq"])

    # ---- a key that isn't the Hub's
    def remake(self) -> None:
        self.b.engine.delete_zone("apps")
        self.b.engine.save("apps", "again", ONE)

    def readable(self, name: str) -> None:
        self.b.engine._keys.clear()
        self.b.engine.refresh_zones()
        self.b.engine.fetch("apps")
        self.assertEqual(self.b.engine.get("apps", name)[1], ONE, "saved, but no other device can open it")

    def test_listing_between_the_two_notes_of_a_key(self) -> None:
        """Another thread's listing lands between ``_key_from`` and ``_keys``: the old key stays with no envelope."""
        engine = self.a.engine
        engine._keys.clear()
        getattr(engine, "_key_from", {}).clear()
        test = self

        class Keys(dict):
            def __setitem__(self, known, key) -> None:
                if not getattr(self, "done", False):
                    self.done = True
                    test.remake()
                    engine.refresh_zones()
                super().__setitem__(known, key)
        engine._keys = Keys()
        engine.key(self.zone, 1)
        engine.refresh_zones()
        engine.refresh_zones()
        engine.save("apps", "one", ONE)
        self.readable("one")


if __name__ == "__main__":
    unittest.main()
