"""A Hub that answers with an older account list (a replica behind, a restored backup) doesn't take devices away."""

import unittest
from unittest import mock

from luma_connect_sync import account


def listing(seq, *devices, name="a1", device="desk"):
    return {"account": name, "device": device, "seq": seq, "devices": [{"device": d, "state": "member"} for d in devices]}


class OlderAccountListTests(unittest.TestCase):
    def test_a_lower_sequence_is_not_believed_at_once(self):
        a = account.Account.__new__(account.Account)
        a.hub, a._state, a._state_at, a._older_since = mock.Mock(), None, 0.0, None
        now = mock.patch.object(account.time, "monotonic", side_effect=lambda: self.now)
        self.now = 1000.0

        def read(answer):
            a.hub.get.return_value = answer
            return [d["device"] for d in a.state()["devices"]]
        with now:
            self.assertEqual(read(listing(7, "desk", "tv")), ["desk", "tv"])
            self.assertEqual(read(listing(5, "desk")), ["desk", "tv"], "an older list")
            self.assertEqual(read(listing(8, "desk")), ["desk"], "a removal raises the sequence")
            self.assertEqual(read(listing(8, "desk", "tv")), ["desk", "tv"])
            self.assertEqual(read(listing(3, "other", name="b1")), ["other"], "another account counts for itself")
            self.assertEqual(read(listing(9, "desk")), ["desk"])
            self.assertEqual(read(listing(2, "desk", "pad")), ["desk"])
            self.now += account.DISTRUST
            self.assertEqual(read(listing(2, "desk", "pad")), ["desk", "pad"], "the Hub stays with it: a restored backup")


if __name__ == "__main__":
    unittest.main()
