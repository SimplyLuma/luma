# SPDX-License-Identifier: Apache-2.0
"""Records that wait for the next account key: other threads, the requests it costs, zones made again."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import coedit  # noqa: E402
from luma_connect_sync.account import Account  # noqa: E402
from luma_connect_sync.crypto import CryptoError  # noqa: E402
from luma_connect_sync.engine import Engine, LocalState  # noqa: E402
from luma_connect_sync.hub import HubError  # noqa: E402

ONE = {"kind": "flatpak", "id": "org.example.One"}


class WaitingRecordTests(test_sync.Base):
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

    def changed(self, *names: str) -> None:
        """b replaces the account key and writes right after."""
        self.b.account.replace_recovery()
        self.b.engine.refresh_zones()
        for name in names:
            self.b.engine.save("apps", name, ONE)

    def during_listing(self, action, after: bool = True, at: int = 1):
        """Another thread's ``action`` while a's ``at``-th zone listing is under way."""
        get, count = self.a.hub.get, [0]

        def slow(path, **kwargs):
            if path != "zones":
                return get(path, **kwargs)
            count[0] += 1
            mine = count[0] == at
            answer = get(path, **kwargs)
            if mine:
                action()
            return answer
        return mock.patch.object(self.a.hub, "get", slow)

    def read_again(self) -> None:
        self.a.account.refresh()
        self.a.engine.refresh_zones()
        self.a.engine.fetch("apps")

    # ---- the service: the settings thread fetches while the sync thread's cycle takes the new account key
    def test_key_taken_while_the_record_is_opened(self) -> None:
        """fetch opens the record with the old account key (one listing, a round trip); the cycle's refresh ends in it."""
        self.changed("setting")
        self.a.engine.refresh_zones()
        with self.during_listing(self.a.account.refresh):
            self.a.engine.fetch("apps")
        self.read_again()
        self.assertEqual(self.a.engine.get("apps", "setting")[1], ONE, "passed over for good")

    def test_key_taken_while_the_record_is_opened_for_apps(self) -> None:
        self.changed("setting")
        before = self.a.local.token(self.zone)
        self.a.engine.refresh_zones()
        with self.during_listing(self.a.account.refresh):
            rows, after, _more = self.a.engine.changes_page(self.zone, before)
        self.a.account.refresh()
        self.a.engine.refresh_zones()
        again, _after, _more = self.a.engine.changes_page(self.zone, after)
        self.assertIn("setting", [row[0] for row in [*rows, *again]], "passed over for good")

    def test_older_listing_arrives_last(self) -> None:
        """Another thread's listing, asked for before the key change, is put in place after this one's."""
        stale = self.a.engine.refresh_zones()
        self.changed("setting")
        with mock.patch.object(self.a.engine, "_open", side_effect=self.late(stale)):
            self.a.engine.fetch("apps")
        self.read_again()
        self.assertEqual(self.a.engine.get("apps", "setting")[1], ONE, "passed over for good")

    def late(self, stale):
        real = type(self.a.engine)._open

        def opened(zone, row):
            try:
                return real(self.a.engine, zone, row)
            finally:
                self.a.engine._zones = stale
        return opened

    # ---- what waiting costs
    def test_requests_while_waiting(self) -> None:
        """Twenty records wait; a looks three times before it has the key."""
        self.changed(*(f"s{i}" for i in range(20)))
        self.a.engine.refresh_zones()
        costs = []
        for _ in range(3):
            start = self.a.hub.requests
            self.a.engine.fetch("apps")
            costs.append(self.a.hub.requests - start)
        self.assertLessEqual(sum(costs[1:]), 4, f"requests per look: {costs}")

    # ---- a zone made again under the newer account key, the old key remembered under the old one
    def test_write_with_the_old_key_into_a_zone_made_again(self) -> None:
        self.b.account.replace_recovery()
        self.b.engine.delete_zone("apps")
        for name in ("zone_generations", "zone_floor"):       # as a device that joined since and never saw the zone
            self.b.local.put(name, {})
        self.b.engine.refresh_zones()
        self.b.engine.save("apps", "again", ONE)
        self.a.engine.refresh_zones()
        try:
            self.a.engine.save("apps", "one", ONE)
        except Exception:  # noqa: BLE001 - waiting is right
            return
        self.b.engine.refresh_zones()
        self.b.engine.fetch("apps")
        self.assertEqual(self.b.engine.get("apps", "one")[1], ONE, "saved with a key nobody else has")

    def test_record_of_a_zone_made_again_read_with_the_old_key(self) -> None:
        """a lists the new zone, whose key is listed only for the newer account key, and still remembers the old zone's
        key of the same generation: the record waits like any other."""
        self.b.account.replace_recovery()
        self.b.engine.delete_zone("apps")
        for name in ("zone_generations", "zone_floor"):       # as a device that joined since and never saw the zone
            self.b.local.put(name, {})
        self.b.engine.refresh_zones()
        self.b.engine.save("apps", "again", ONE)
        self.a.engine.refresh_zones()
        self.a.engine.fetch("apps")
        self.read_again()
        self.assertEqual(self.a.engine.get("apps", "again")[1], ONE, "passed over for good")

    def test_conflict_with_a_waiting_record_is_no_deletion(self) -> None:
        """b changes the account key and the record; a writes from the listing before that, so the Hub answers with b's
        record. Told (version, None), a's next write goes over it as over a deletion."""
        self.changed("zero")
        try:
            saved, now = self.a.engine.save("apps", "zero", {"mine": 1})
        except Exception:  # noqa: BLE001 - waiting is right
            return
        self.a.account.refresh()                # the cycle, before this thread tries again
        if not saved and now is None:
            self.a.engine.save("apps", "zero", {"mine": 1})
        self.b.engine.refresh_zones()
        self.b.engine.fetch("apps")
        self.assertEqual(self.b.engine.get("apps", "zero")[1], ONE, "b's change is written over, never seen here")

    def test_document_kept_over_one_that_waits(self) -> None:
        """luma-coedit, its own process, keeps its listing and its account key while a document is open. Told "another
        wrote first" without that copy, the app commits its own again."""
        local = LocalState(self.root / "coedit.sqlite")
        account = Account(self.a.hub, self.a.keystore, local)           # as coedit_service.Keys
        mine, theirs = coedit.Durable(Engine(self.a.hub, account, local)), coedit.Durable(self.b.engine)

        def keys_read_again() -> None:          # Sync took the new account key; Keys.bundle(fresh=True)
            self.a.account.refresh()
            account._bundle = None
        self.assertEqual(theirs.commit("org.example.Doc", "doc", b"one"), (True, None))
        self.assertEqual(mine.fetch("org.example.Doc", "doc")[1], b"one")
        self.b.account.replace_recovery()
        self.b.engine.refresh_zones()
        self.assertEqual(theirs.commit("org.example.Doc", "doc", b"one and theirs"), (True, None))
        for _try in range(3):
            try:
                saved, stored = mine.commit("org.example.Doc", "doc", b"one and mine")
            except (HubError, CryptoError):
                keys_read_again()               # said as an error: the app waits, and opens the document again
                self.assertEqual(mine.fetch("org.example.Doc", "doc")[1], b"one and theirs")
                return
            if saved or stored:
                break
            keys_read_again()
        self.assertEqual((saved, stored), (False, b"one and theirs"), "the other device's text is written over")

    def test_own_write_never_moves_past_a_waiting_record(self) -> None:
        self.changed("setting")
        engine = self.a.engine
        engine.refresh_zones()
        engine.fetch("apps")
        self.a.account.refresh()
        seq = self.a.account.state()["seq"]
        engine.refresh_zones()
        engine.hub_seq = engine.listed_for = seq
        engine.save("apps", "mine", ONE)
        engine.fetch("apps")
        self.assertEqual(engine.get("apps", "setting")[1], ONE)

    def test_waiting_record_with_more_than_a_page_after_it(self) -> None:
        self.changed("setting")
        self.b.engine.save_many("apps", {f"r{i}": ONE for i in range(450)})
        engine, before = self.a.engine, self.a.local.token(self.zone)
        engine.refresh_zones()
        engine.fetch("apps")
        self.assertEqual(self.a.local.token(self.zone), before)
        self.read_again()
        self.assertEqual(len(engine.all("apps")), 452)


if __name__ == "__main__":
    unittest.main()
