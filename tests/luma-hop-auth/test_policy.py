# SPDX-License-Identifier: Apache-2.0
import unittest

from luma_hop_auth import policy


class PolicyTest(unittest.TestCase):
    def test_device_lockout_doubles_and_resets(self):
        state = policy.State()
        for _ in range(4):
            self.assertEqual(state.record_failure("mac", 0)[0], "wrong")
        self.assertEqual(state.record_failure("mac", 0), ("locked-out", 900))
        self.assertEqual(state.check("mac", 10), ("locked-out", 890))
        self.assertEqual(state.check("phone", 10), ("ok", 0))
        self.assertEqual(state.check("mac", 901), ("ok", 0))
        for _ in range(4):
            state.record_failure("mac", 1000)
        self.assertEqual(state.record_failure("mac", 1000), ("locked-out", 1800))
        state.record_success("mac")
        self.assertEqual(state.check("mac", 1001), ("ok", 0))

    def test_lockout_caps_at_a_day(self):
        state = policy.State()
        state.devices["mac"] = policy.Device(failures=4, lockouts=20)
        self.assertEqual(state.record_failure("mac", 0), ("locked-out", 86400))

    def test_target_pauses_after_twenty_in_a_day(self):
        state = policy.State()
        for i in range(19):
            self.assertNotEqual(state.record_failure(f"d{i}", i)[0], "paused")
        self.assertEqual(state.record_failure("d19", 19)[0], "paused")
        self.assertEqual(state.check("new", 20), ("paused", 0))
        state.resume()
        self.assertEqual(state.check("new", 21), ("ok", 0))

    def test_old_failures_leave_the_window(self):
        state = policy.State()
        for i in range(19):
            state.record_failure(f"d{i}", 0)
        self.assertEqual(state.record_failure("late", policy.TARGET_WINDOW + 1)[0], "wrong")

    def test_approval_limit(self):
        state = policy.State()
        self.assertTrue(all(state.allow_approval("mac", t) for t in (0, 1, 2)))
        self.assertFalse(state.allow_approval("mac", 3))
        self.assertTrue(state.allow_approval("mac", policy.APPROVAL_WINDOW + 1))

    def test_round_trip(self):
        state = policy.State()
        state.record_failure("mac", 5.0)
        state.allow_approval("mac", 6.0)
        copy = policy.State.from_json(state.to_json())
        self.assertEqual(copy.to_json(), state.to_json())


if __name__ == "__main__":
    unittest.main()
