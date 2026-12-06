# SPDX-License-Identifier: Apache-2.0
"""Requests in, answers out: the same methods and arguments the Shell's cards use."""
from __future__ import annotations

import json
import unittest

from luma_approvals import requests as r


class FakeBus:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.handlers: dict[tuple, list] = {}
        self.watches: dict[str, tuple] = {}
        self.replies: dict[str, object] = {}
        self.errors: dict[str, Exception] = {}
        self.timers: dict[int, tuple] = {}
        self._next = 0

    def call(self, service, method, signature, args, on_done, timeout_ms=r.CALL_TIMEOUT_MS):
        self.calls.append((service[0], method, signature, args, timeout_ms))
        if method in self.errors:
            on_done(None, self.errors[method])
        else:
            on_done(self.replies.get(method, ()), None)

    def subscribe(self, service, signal, handler):
        self.handlers.setdefault((service[0], signal), []).append(handler)

    def emit(self, service, signal, *args):
        for handler in self.handlers.get((service[0], signal), []):
            handler(args)

    def watch(self, name, appeared, vanished):
        self.watches[name] = (appeared, vanished)

    def timeout(self, seconds, callback):
        self._next += 1
        self.timers[self._next] = (seconds, callback)
        return self._next

    def cancel(self, source):
        del self.timers[source]


ROW = {"id": "j1", "name": "ThinkPad", "class": "computer", "code": "418207", "created_at": 10}


class Joins(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus()
        self.approvals = r.Approvals(self.bus)
        self.approvals.start()

    def listed(self, *rows):
        self.bus.replies["ListJoinRequests"] = (json.dumps(list(rows)),)

    def test_a_join_request_is_a_card_and_approve_calls_approvejoin_with_its_code(self):
        self.listed(ROW)
        self.bus.emit(r.CONNECT_SYNC, "JoinRequested", "j1", "dev", "ThinkPad", "computer")
        [request] = self.approvals.pending
        self.assertEqual((request.title, request.code, request.accept, request.decline),
                         ("Approve ThinkPad?", "418 207", "Approve", "Not me"))
        self.assertEqual(request.line, "Computer · wants to sync with your devices")
        self.listed()
        self.approvals.answer(request, True)
        self.assertIn(("org.projectluma.ConnectSync1", "ApproveJoin", "(ss)", ("j1", "418207"), r.APPROVE_TIMEOUT_MS),
                      self.bus.calls)
        self.assertEqual(self.approvals.pending, [])

    def test_not_me_calls_denyjoin(self):
        self.listed(ROW)
        self.bus.watches["org.projectluma.ConnectSync1"][0]()
        self.approvals.answer(self.approvals.pending[0], False)
        self.assertIn(("org.projectluma.ConnectSync1", "DenyJoin", "(s)", ("j1",), r.CALL_TIMEOUT_MS), self.bus.calls)

    def test_a_refused_approval_keeps_the_card(self):
        # A cancelled password prompt: the service refuses, the card stays to be answered again.
        self.listed(ROW)
        self.bus.watches["org.projectluma.ConnectSync1"][0]()
        self.bus.errors["ApproveJoin"] = RuntimeError("not_authorized")
        self.approvals.answer(self.approvals.pending[0], True)
        self.assertEqual([request.id for request in self.approvals.pending], ["j1"])
        self.assertEqual(self.approvals.busy, set())

    def test_before_its_code_approve_waits(self):
        self.listed({**ROW, "code": ""})
        self.bus.watches["org.projectluma.ConnectSync1"][0]()
        [request] = self.approvals.pending
        self.assertEqual(request.waiting, "Waiting for its code")
        self.approvals.answer(request, True)
        self.assertNotIn("ApproveJoin", [call[1] for call in self.bus.calls])
        # Re-read every 2 s until the code is there, then every 20 s while the card is up.
        self.assertEqual([seconds for seconds, _ in self.bus.timers.values()], [r.EARLY_RECHECK_S])
        self.listed(ROW)
        next(iter(self.bus.timers.values()))[1]()
        self.assertEqual(self.approvals.pending[0].code, "418 207")
        self.assertEqual([seconds for seconds, _ in self.bus.timers.values()], [r.CARD_RECHECK_S])

    def test_held_and_tampered_requests_get_no_card_and_cleared_ones_leave(self):
        self.listed(ROW, {**ROW, "id": "j2", "held": True}, {**ROW, "id": "j3", "tampered": True})
        self.bus.watches["org.projectluma.ConnectSync1"][0]()
        self.assertEqual([request.id for request in self.approvals.pending], ["j1"])
        self.bus.emit(r.CONNECT_SYNC, "JoinCleared", "j1", "approved")
        self.assertEqual(self.approvals.pending, [])
        self.assertEqual(self.bus.timers, {})


class Beam(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus()
        self.approvals = r.Approvals(self.bus)
        self.approvals.start()

    def test_requested_then_accept_responds_allow(self):
        self.bus.emit(r.BEAM, "ApprovalRequested", "req-1", {"sender_name": "Pixel", "mode": "window", "verified": True})
        [request] = self.approvals.pending
        self.assertEqual((request.title, request.body, request.line), ("Beam from Pixel?", "Wants to show one app.", "Verified"))
        self.approvals.answer(request, True)
        self.assertIn(("org.projectluma.Beam1", "Respond", "(ssa{sv})", ("req-1", "allow", {}), r.CALL_TIMEOUT_MS),
                      self.bus.calls)
        self.assertEqual(self.approvals.pending, [])

    def test_decline_responds_deny_and_cancelled_requests_leave(self):
        self.bus.emit(r.BEAM, "ApprovalRequested", "req-2", {})
        self.approvals.answer(self.approvals.pending[0], False)
        self.assertEqual(self.bus.calls[-1][1:4], ("Respond", "(ssa{sv})", ("req-2", "deny", {})))
        self.bus.emit(r.BEAM, "ApprovalRequested", "req-3", {})
        self.bus.emit(r.BEAM, "ApprovalCancelled", "req-3", "timeout")
        self.assertEqual(self.approvals.pending, [])

    def test_pending_requests_are_read_when_beam_appears(self):
        self.bus.replies["GetPendingRequests"] = ([{"request_id": "req-9", "sender_name": "TV"}],)
        self.bus.watches["org.projectluma.Beam1"][0]()
        self.assertEqual([request.key for request in self.approvals.pending], ["beam:req-9"])
        self.bus.watches["org.projectluma.Beam1"][1]()
        self.assertEqual(self.approvals.pending, [])


class NearbyAndPairing(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus()
        self.approvals = r.Approvals(self.bus)
        self.approvals.start()

    def test_an_offer_is_answered_through_hand(self):
        offer = {"id": "o1", "peer": {"name": "Priya", "verified": True},
                 "items": [{"mime": "image/jpeg"}] * 3, "count": 3}
        self.bus.emit(r.HAND, "OfferReceived", offer)
        [request] = self.approvals.pending
        self.assertEqual(request.title, "Priya wants to send 3 photos")
        self.approvals.answer(request, True)
        self.assertEqual(self.bus.calls[-1][:4], ("org.projectluma.Nearby1.Hand", "Answer", "(ss)", ("o1", "accept")))
        self.bus.emit(r.HAND, "OfferReceived", {**offer, "id": "o2"})
        self.approvals.answer(self.approvals.pending[0], False)
        self.assertEqual(self.bus.calls[-1][3], ("o2", "decline"))

    def test_accepted_offers_get_no_card_and_finished_ones_leave(self):
        self.bus.emit(r.HAND, "OfferReceived", {"id": "o3", "accepted": True})
        self.assertEqual(self.approvals.pending, [])
        self.bus.emit(r.HAND, "OfferReceived", {"id": "o4"})
        self.bus.emit(r.HAND, "Finished", "o4", "cancelled", {})
        self.assertEqual(self.approvals.pending, [])

    def test_a_pairing_shows_its_code_and_can_only_be_cancelled(self):
        self.bus.emit(r.NEARBY, "PairingCodeShown", "pair-1", {"name": "Pixel"}, "123456")
        [request] = self.approvals.pending
        self.assertEqual((request.code, request.accept, request.decline), ("123456", "", "Cancel"))
        self.approvals.answer(request, True)
        self.assertEqual(self.bus.calls, [])
        self.approvals.answer(request, False)
        self.assertEqual(self.bus.calls[-1][:4], ("org.projectluma.Nearby1", "CancelPairing", "(s)", ("pair-1",)))
        self.bus.emit(r.NEARBY, "PairingCodeShown", "pair-2", {}, "654321")
        self.bus.emit(r.NEARBY, "PairingFinished", "pair-2", "paired", "dev")
        self.assertEqual(self.approvals.pending, [])

    def test_oldest_first_and_one_answer_at_a_time(self):
        self.bus.emit(r.BEAM, "ApprovalRequested", "req-1", {})
        self.bus.emit(r.HAND, "OfferReceived", {"id": "o1"})
        first = self.approvals.pending[0]
        self.assertEqual(first.key, "beam:req-1")
        self.approvals.busy.add(first.key)
        self.approvals.answer(first, True)
        self.assertEqual(self.bus.calls, [])

    def test_malformed_requests_are_dropped(self):
        self.bus.emit(r.BEAM, "ApprovalRequested", "", {})
        self.bus.emit(r.HAND, "OfferReceived", {"peer": {}})
        self.bus.emit(r.NEARBY, "PairingCodeShown", "", {}, "1")
        self.bus.replies["ListJoinRequests"] = ("not json",)
        self.bus.watches["org.projectluma.ConnectSync1"][0]()
        self.bus.replies["ListJoinRequests"] = (json.dumps({"id": "x"}),)
        self.bus.watches["org.projectluma.ConnectSync1"][0]()
        self.assertEqual(self.approvals.pending, [])


if __name__ == "__main__":
    unittest.main()
