# SPDX-License-Identifier: MPL-2.0
import json
import unittest

from luma_beam_web.inputs import InputChannel, normalise


class NormaliseTest(unittest.TestCase):
    def test_valid_events(self):
        self.assertEqual(normalise({"k": "pointer", "e": "down", "x": 1.7, "y": -2, "b": 1}),
                         {"k": "pointer", "e": "down", "x": 1.0, "y": 0.0, "b": 1})
        self.assertEqual(normalise({"k": "key", "code": "KeyA", "down": 1}), {"k": "key", "code": "KeyA", "down": True})
        self.assertEqual(normalise({"k": "remote", "key": "select"}), {"k": "remote", "key": "select"})
        self.assertEqual(normalise({"k": "touch", "e": "move", "id": 2, "x": 0.5, "y": 0.25})["id"], 2)
        self.assertEqual(normalise({"k": "wheel", "dy": 1e9})["dy"], 10000.0)

    def test_invalid_events(self):
        for bad in ({"k": "pointer", "e": "move", "x": "nan", "y": 0}, {"k": "pointer", "e": "drag", "x": 0, "y": 0},
                    {"k": "key", "code": "Key A"}, {"k": "key", "code": "x" * 40}, {"k": "remote", "key": "power"},
                    {"k": "touch", "e": "start", "id": 99, "x": 0, "y": 0}, {"k": "exec"}, [], None):
            self.assertIsNone(normalise(bad), bad)


class ChannelTest(unittest.TestCase):
    def test_gating_and_ping(self):
        events, replies = [], []
        channel = InputChannel(events.append, replies.append, allowed=False, clock=lambda: 2.0)
        channel.receive(json.dumps({"k": "key", "code": "Enter", "down": True}))
        channel.receive(json.dumps({"k": "ping", "t0": 5}))
        self.assertEqual(events, [])
        self.assertEqual(json.loads(replies[0]), {"k": "pong", "t0": 5, "t1": 2000.0})
        channel.allowed = True
        channel.receive(json.dumps({"k": "key", "code": "Enter", "down": True}))
        channel.receive("not json")
        self.assertEqual(len(events), 1)
        self.assertEqual(channel.dropped, 2)


if __name__ == "__main__":
    unittest.main()
