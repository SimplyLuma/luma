# SPDX-License-Identifier: Apache-2.0
"""Leases between two devices (ADR-057 §3.2): without take_over an active lease of another device is never replaced, and
the caller hears who holds it. The Living room TV (b) holds, the Desktop (a) asks."""
from __future__ import annotations

import unittest

from apps_harness import AppsBase

MINUTE = 60_000


class TwoDevices(AppsBase):
    def setUp(self) -> None:
        super().setUp()
        self.ready()

    def lease(self, device, seconds=600, take_over=False, record="slot"):
        return device.api.lease(device.ctx(), "saves", record, seconds, take_over)

    def release(self, device, record="slot"):
        return device.api.release(device.ctx(), "saves", record)

    def holder(self, device, record="slot") -> str:
        """Who this device says holds the record's lease ("" when nobody does)."""
        lease = device.api.get_lease(device.ctx(), "saves", record)
        return lease["holder"]["name"] if lease["active"] else ""

    def lease_events(self, device) -> list:
        return [e[3]["leases"] for e in device.events() if e[1] == "Changed" and "leases" in e[3]]

    def settle(self, *devices) -> None:
        for device in devices or (self.a, self.b, self.a, self.b):
            device.sync()

    def pass_time(self, ms: int) -> None:
        """Time goes by for both devices and the Hub."""
        self.later(ms)
        self.fake.ahead = ms

    def assert_holder(self, name: str) -> None:
        self.assertEqual((self.holder(self.a), self.holder(self.b)), (name, name))

    # ------------------------------------------------------------ asked before the other device's lease was known here
    def test_a_lease_asked_before_hearing_of_anothers_leaves_it(self):
        self.lease(self.b)
        self.settle(self.b)
        self.a.events()
        self.assertTrue(self.lease(self.a)["mine"], "a hasn't heard of b's lease yet")
        self.settle()
        self.assert_holder("Living room TV")
        answer = self.lease(self.a)
        self.assertEqual((answer["mine"], answer["active"], answer["holder"]["name"]), (False, True, "Living room TV"))
        self.assertEqual(self.lease_events(self.a), [["slot"]], "told once that it doesn't hold it after all")

    def test_the_other_lease_lands_between_the_fetch_and_the_send(self):
        real = self.a.cycle._drain

        def drain(*args):
            self.lease(self.b)
            self.b.sync()
            return real(*args)
        self.a.cycle._drain = drain
        self.lease(self.a)
        self.settle(self.a)
        self.a.cycle._drain = real
        self.settle()
        self.assert_holder("Living room TV")

    def test_a_renewal_after_another_took_over_leaves_it(self):
        self.lease(self.a)
        self.settle()
        self.assertTrue(self.lease(self.b, take_over=True)["mine"])
        self.settle(self.b)
        self.assertTrue(self.lease(self.a)["mine"], "a still believes it holds it")
        self.settle()
        self.assert_holder("Living room TV")

    # ------------------------------------------------------------ the rest of the life of a lease
    def test_the_holder_renews(self):
        self.lease(self.b, 60)
        self.settle()
        renewed = self.lease(self.b, 1800)
        self.settle()
        self.assert_holder("Living room TV")
        seen = self.a.api.get_lease(self.a.ctx(), "saves", "slot")
        self.assertEqual(seen["until_ms"], renewed["until_ms"])
        self.lease(self.b, 1800)
        self.settle(self.b)
        self.assertFalse(self.b.api.store(*self._key(self.b)).pending_leases(), "nothing left to send")

    def test_an_expired_lease_is_free(self):
        self.lease(self.b, 60)
        self.settle()
        self.pass_time(2 * MINUTE)
        self.assert_holder("")
        self.assertTrue(self.lease(self.a)["mine"])
        self.settle()
        self.assert_holder("Desktop")

    def test_take_over(self):
        self.lease(self.b)
        self.settle()
        self.assertTrue(self.lease(self.a, take_over=True)["mine"])
        self.settle()
        self.assert_holder("Desktop")
        self.assertIn(["slot"], self.lease_events(self.b))

    def test_take_over_asked_then_renewed_before_it_went_out(self):
        self.lease(self.b)
        self.settle()
        self.lease(self.a, take_over=True)
        self.lease(self.a, 900)
        self.settle()
        self.assert_holder("Desktop")

    def test_a_take_over_is_used_once(self):
        """After a's take-over b takes it back; a's next renewal without take_over leaves b's."""
        self.lease(self.b)
        self.settle()
        self.lease(self.a, take_over=True)
        self.settle()
        self.lease(self.b, take_over=True)
        self.settle(self.b)
        self.lease(self.a)
        self.settle()
        self.assert_holder("Living room TV")

    def test_release_frees_it(self):
        self.lease(self.b)
        self.settle()
        self.assertFalse(self.release(self.b)["active"])
        self.settle()
        self.assert_holder("")
        self.assertTrue(self.lease(self.a)["mine"])
        self.settle()
        self.assert_holder("Desktop")

    def test_releasing_a_lease_another_device_took_leaves_it(self):
        self.lease(self.a)
        self.settle()
        self.lease(self.b, take_over=True)
        self.settle(self.b)
        self.release(self.a)            # a hasn't heard yet
        self.settle()
        self.assert_holder("Living room TV")

    def test_a_take_over_released_before_it_went_out_leaves_theirs(self):
        self.lease(self.b)
        self.settle()
        self.lease(self.a, take_over=True)
        answer = self.release(self.a)
        self.assertEqual((answer["active"], answer["mine"], answer["holder"]["name"]), (True, False, "Living room TV"))
        self.settle()
        self.assert_holder("Living room TV")

    def while_sending(self, device, act) -> None:
        """``act`` runs once, after the device's next lease reached the Hub and before its answer is handled."""
        real = device.dev.engine.write

        def write(*args, **kwargs):
            out = real(*args, **kwargs)
            device.dev.engine.write = real
            act()
            return out
        device.dev.engine.write = write

    def test_changed_here_while_it_was_on_its_way(self):
        for act, name in ((lambda: self.lease(self.a, 1800), "Desktop"), (lambda: self.release(self.a), "")):
            self.lease(self.a, 60)
            self.while_sending(self.a, act)
            self.settle(self.a)
            self.settle()
            self.assert_holder(name)
            self.assertEqual(self.b.api.get_lease(self.b.ctx(), "saves", "slot")["until_ms"],
                             self.a.api.get_lease(self.a.ctx(), "saves", "slot")["until_ms"])

    # ------------------------------------------------------------ queued while offline
    def test_queued_offline_leaves_a_lease_taken_meanwhile(self):
        self.lease(self.a, 3600)        # offline: nothing goes out
        self.pass_time(5 * MINUTE)
        self.lease(self.b, 3600)
        self.settle(self.b)
        self.settle()
        self.assert_holder("Living room TV")

    def test_queued_offline_goes_out_once_the_other_has_expired(self):
        self.lease(self.b, 60)
        self.settle(self.b)
        self.lease(self.a, 3600)
        self.pass_time(2 * MINUTE)
        self.settle()
        self.assert_holder("Desktop")

    def test_queued_offline_until_it_expired_replaces_nothing(self):
        self.lease(self.b)
        self.settle()
        self.lease(self.a, 60, take_over=True)
        self.pass_time(5 * MINUTE)          # over before the device was online again
        self.settle()
        self.assert_holder("Living room TV")

    def test_a_queued_take_over_still_takes_over(self):
        self.lease(self.a, 3600, take_over=True)
        self.lease(self.b, 3600)
        self.settle(self.b)
        self.settle()
        self.assert_holder("Desktop")

    def test_a_lease_sent_late_lasts_as_long_as_its_holder_thinks(self):
        taken = self.lease(self.b, 1800)
        self.pass_time(10 * MINUTE)
        self.settle()
        self.assertAlmostEqual(self.a.api.get_lease(self.a.ctx(), "saves", "slot")["until_ms"], taken["until_ms"], delta=5000)

    # ------------------------------------------------------------ clocks that don't agree
    def test_a_fast_clock_here_doesnt_end_anothers_lease(self):
        self.later(10 * MINUTE, self.a)
        self.lease(self.b, 300)
        self.settle(self.b)
        self.settle(self.a)
        self.assertEqual(self.holder(self.a), "Living room TV")
        self.assertFalse(self.lease(self.a)["mine"])
        self.settle()
        self.assert_holder("Living room TV")
        self.later(16 * MINUTE, self.a)
        self.assertEqual(self.holder(self.a), "", "five minutes on, by a's clock")

    def test_a_fast_clock_there_doesnt_stretch_its_lease(self):
        self.later(50 * MINUTE, self.b)
        self.lease(self.b, 300)
        self.settle(self.b)
        self.settle(self.a)
        self.assertEqual(self.holder(self.a), "Living room TV")
        self.later(6 * MINUTE, self.a)
        self.assertEqual(self.holder(self.a), "", "b asked for five minutes")

    def test_no_lease_lasts_longer_than_an_hour(self):
        """A lease from a version that sends no time of its own is still at most an hour (§3.2)."""
        from luma_connect_sync.apps_api import model
        real = model.lease_body
        model.lease_body = lambda holder, until, clock, *_: {"k": "lease", "h": holder, "u": until + 86_400_000, "t": clock[0], "c": clock[1]}
        try:
            self.lease(self.b)
            self.settle(self.b)
        finally:
            model.lease_body = real
        self.settle(self.a)
        self.assertEqual(self.holder(self.a), "Living room TV")
        self.later(62 * MINUTE, self.a)
        self.assertEqual(self.holder(self.a), "")

    # ------------------------------------------------------------ stores written before the Hub's lease was kept
    def test_a_lease_queued_by_an_older_version_leaves_anothers(self):
        """An older version's store has the Hub's version of the lease but not whose it is: the Hub is asked."""
        self.lease(self.b)
        self.settle()
        self.lease(self.a, take_over=True)
        store = self.a.api.store(*self._key(self.a))
        store.db.execute("DELETE FROM hub_leases")
        store.db.execute("UPDATE leases SET take_over=0")
        self.settle()
        self.assert_holder("Living room TV")

    def _key(self, device):
        ctx = device.ctx()
        return ctx.owner, ctx.app


if __name__ == "__main__":
    unittest.main()
