# SPDX-License-Identifier: Apache-2.0
import os
import stat
import tempfile
import unittest
from pathlib import Path

from luma_fold_gate import policy, posture


class Policy(unittest.TestCase):
    def test_switch_state(self):
        self.assertTrue(policy.folded_from_switches(b"\x01" + bytes(7)))
        self.assertFalse(policy.folded_from_switches(b"\x02" + bytes(7)))
        self.assertEqual(policy.eviocgsw(8), 0x8008451B)

    def test_only_lid_events_move_the_hinge(self):
        event = policy.EVENT.pack
        data = event(0, 0, 5, 1, 1) + event(0, 0, 5, 0, 1) + event(0, 0, 0, 0, 0) + event(0, 0, 5, 0, 0)
        self.assertEqual(list(policy.hinge_events(data + b"\0" * 5)), [True, False])

    def test_the_side_facing_away_takes_no_touch(self):
        self.assertFalse(policy.inhibited("outer", folded=True))
        self.assertTrue(policy.inhibited("inner", folded=True))
        self.assertTrue(policy.inhibited("outer", folded=False))
        self.assertFalse(policy.inhibited("inner", folded=False))
        with self.assertRaises(ValueError):
            policy.inhibited("back", folded=True)

    def test_posture_word(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "posture")
            old = os.umask(0o077)
            try:
                posture.write_posture(True, path)
            finally:
                os.umask(old)
            self.assertEqual(Path(path).read_text(), "folded\n")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            posture.write_posture(False, path)
            self.assertEqual(Path(path).read_text(), "unfolded\n")
            posture.clear_posture(path)
            self.assertEqual(os.listdir(folder), [])


if __name__ == "__main__":
    unittest.main()
