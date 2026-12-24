# SPDX-License-Identifier: MPL-2.0
"""What keeps an idle phone awake: the rule and the readings it rests on."""

import json
import unittest

from luma_background.stay_awake import ORDER, REASONS, StayAwake, blocks_sleep, network_bytes, sound_running


class FakeFacts:
    def __init__(self, sleeps=True, **true):
        self.sleeps, self.true = sleeps, set(true)

    def can_sleep(self):
        return self.sleeps

    def __getattr__(self, name):
        if name not in ORDER:
            raise AttributeError(name)
        return lambda: name in self.true


class FakeHold:
    def __init__(self):
        self.calls = []

    def take(self, reason):
        self.calls.append(reason)

    def drop(self):
        self.calls.append(None)


class StayAwakeTests(unittest.TestCase):
    def test_every_reason_holds_and_the_last_one_gone_lets_go(self):
        for name in ORDER:
            facts, hold = FakeFacts(**{name: True}), FakeHold()
            watch = StayAwake(facts, hold)
            watch.look()
            watch.look()
            self.assertEqual(hold.calls, [REASONS[name]])
            facts.true.clear()
            watch.look()
            self.assertEqual(hold.calls, [REASONS[name], None])

    def test_a_change_of_reason_keeps_the_same_hold(self):
        facts, hold = FakeFacts(call=True, sound=True), FakeHold()
        watch = StayAwake(facts, hold)
        watch.look()
        facts.true = {"transfer"}
        watch.look()
        self.assertEqual(len(hold.calls), 1)

    def test_nothing_is_held_on_a_charger_or_when_sleep_is_off(self):
        facts, hold = FakeFacts(sound=True), FakeHold()
        watch = StayAwake(facts, hold)
        watch.look()
        facts.sleeps = False
        watch.look()
        self.assertEqual(hold.calls, [REASONS["sound"], None])

    def test_readings(self):
        node = lambda kind, state: {"info": {"state": state, "props": {"media.class": kind}}}  # noqa: E731
        self.assertTrue(sound_running(json.dumps([node("Audio/Sink", "suspended"), node("Audio/Source", "running")])))
        self.assertFalse(sound_running(json.dumps([node("Audio/Sink", "idle"), node("Video/Source", "running"), {}])))
        self.assertFalse(sound_running(""))
        text = "h\nh\n    lo: 9 0 0 0 0 0 0 0 9 0\n wlan0: 100 1 0 0 0 0 0 0 50 1\nrmnet0:7 0 0 0 0 0 0 0 3 0\n"
        self.assertEqual(network_bytes(text), 160)
        self.assertTrue(blocks_sleep([("shutdown:sleep", "a", "b", "block", 0, 1)]))
        self.assertFalse(blocks_sleep([("sleep", "a", "b", "delay", 0, 1), ("handle-lid-switch", "a", "b", "block", 0, 1)]))


if __name__ == "__main__":
    unittest.main()
