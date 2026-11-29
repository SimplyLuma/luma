# SPDX-License-Identifier: MPL-2.0
import hashlib
import hmac
import json
import unittest

from luma_beam_web import session, spake2


class Browser:
    """The receiver page's side of the exchange, in Python."""

    def __init__(self, code):
        self.code, self.seq, self.inbox = code, 0, []

    def hello(self, welcome):
        self.room_id = welcome["room"]
        self.party = spake2.Party("A", spake2.password_scalar(self.code), session.ID_A,
                                  session.sender_identity(self.room_id))
        return {"t": "hello", "v": 1, "pA": self.party.message.hex(), "name": "Test\x07 browser"}

    def confirm(self, spake_msg):
        keys = self.party.finish(bytes.fromhex(spake_msg["pB"]))
        self.ok = hmac.compare_digest(keys.confirmation("B").hex(), spake_msg["cB"])
        self.ks = session.signalling_key(keys.ke)
        return {"t": "confirm", "cA": keys.confirmation("A").hex()}

    def signed(self, message):
        self.seq += 1
        message["seq"] = self.seq
        message["mac"] = hmac.new(self.ks, session.mac_input("b2s", message["t"], self.seq, session.payload_of(message)),
                                  hashlib.sha256).hexdigest()
        return message

    def verify(self, message):
        expected = hmac.new(self.ks, session.mac_input("s2b", message["t"], message["seq"], session.payload_of(message)),
                            hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, message["mac"])


class Harness:
    def __init__(self, room, decision=True):
        self.sent, self.events = [], []
        self.peer = session.Peer(
            room, self.sent.append,
            approve=lambda peer, done: (self.events.append("approve?"), done(decision)),
            on_approved=lambda peer: self.events.append("approved"),
            on_answer=lambda peer, sdp: self.events.append(("answer", sdp)),
            on_ice=lambda peer, mline, cand: self.events.append(("ice", mline, cand)),
            on_closed=lambda peer, reason: self.events.append(("closed", reason)))
        self.peer.start()

    def last(self, kind):
        return [m for m in self.sent if m["t"] == kind][-1]


def join(room, code, decision=True):
    h, b = Harness(room, decision), Browser(code)
    h.peer.receive(b.hello(h.last("welcome")))
    h.peer.receive(b.confirm(h.last("spake")))
    return h, b


class SignallingTest(unittest.TestCase):
    def test_full_join(self):
        room = session.Room(sender_name="Desk")
        h, b = join(room, room.code)
        self.assertTrue(b.ok)
        self.assertEqual(h.peer.state, "approved")
        self.assertEqual(h.peer.name, "Test browser")
        self.assertEqual(h.events, ["approve?", "approved"])
        allow = h.last("allow")
        self.assertTrue(b.verify(allow))
        self.assertFalse(allow["input"])
        h.peer.send_offer("v=0 offer")
        self.assertTrue(b.verify(h.last("offer")))
        h.peer.receive(b.signed({"t": "answer", "sdp": "v=0 answer"}))
        h.peer.receive(b.signed({"t": "ice", "mline": 1, "candidate": "candidate:1 1 UDP 1 10.0.0.2 5000 typ host"}))
        self.assertEqual(h.events[2:], [("answer", "v=0 answer"), ("ice", 1, "candidate:1 1 UDP 1 10.0.0.2 5000 typ host")])
        self.assertEqual(room.failures, 0)

    def test_wrong_code_is_rejected_and_detected_by_browser(self):
        room = session.Room()
        wrong = "0" * 6 if room.code != "0" * 6 else "1" * 6
        h, b = join(room, wrong)
        self.assertFalse(b.ok)
        self.assertEqual(h.events[-1], ("closed", "wrong code"))
        self.assertEqual(room.failures, 1)

    def test_code_rotates_after_three_attempts(self):
        changed = []
        room = session.Room(on_code_changed=changed.append)
        first = room.code
        for _ in range(session.MAX_FAILURES):
            h, b = Harness(room), Browser("12")
            h.peer.receive(b.hello(h.last("welcome")))  # abandons after seeing cB
        self.assertEqual(len(changed), 1)
        self.assertEqual(room.failures, 0)
        self.assertEqual(room.code, changed[0])
        h, b = join(room, first)
        self.assertEqual(h.events[-1], ("closed", "wrong code"))

    def test_decline(self):
        room = session.Room()
        h, b = join(room, room.code, decision=False)
        self.assertEqual(h.events[-1], ("closed", "declined"))
        self.assertEqual(h.last("bye")["reason"], "declined")

    def test_tampered_and_replayed_messages_close(self):
        room = session.Room()
        h, b = join(room, room.code)
        answer = b.signed({"t": "answer", "sdp": "v=0 answer"})
        answer["sdp"] = "v=0 mitm"
        h.peer.receive_text(json.dumps(answer))
        self.assertEqual(h.events[-1], ("closed", "bad mac"))

        h, b = join(room, room.code)
        answer = b.signed({"t": "answer", "sdp": "v=0 answer"})
        h.peer.receive_text(json.dumps(answer))
        h.peer.receive_text(json.dumps(answer))
        self.assertEqual(h.events[-1], ("closed", "bad sequence"))

    def test_out_of_order_and_garbage(self):
        room = session.Room()
        h = Harness(room)
        h.peer.receive_text(json.dumps({"t": "answer", "sdp": "x"}))
        self.assertEqual(h.events[-1][0], "closed")
        h = Harness(room)
        h.peer.receive_text("{" * 10)
        self.assertEqual(h.events[-1], ("closed", "not JSON"))
        h = Harness(room)
        h.peer.receive_text(json.dumps({"t": "hello", "v": 1, "pA": "04" + "00" * 64}))
        self.assertEqual(h.events[-1], ("closed", "bad pA"))

    def test_code_digits(self):
        self.assertEqual(len(session.Room(digits=4).code), 4)
        with self.assertRaises(ValueError):
            session.Room(digits=3)


if __name__ == "__main__":
    unittest.main()
