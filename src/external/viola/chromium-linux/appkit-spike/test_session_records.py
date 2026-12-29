# SPDX-License-Identifier: GPL-3.0-only
"""The state folder keeps the last few sessions, always the running one."""
import os
from pathlib import Path
import tempfile
import unittest
from session_records import KEPT_SESSIONS, forget_old_sessions


class SessionRecordsTest(unittest.TestCase):
    def test_keeps_the_newest_and_the_running_one(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for number in range(9):
                (root / f'native-window-{number}').mkdir()
                os.utime(root / f'native-window-{number}', (number, number))
            (root / 'other').mkdir()
            (root / 'native-window-link').symlink_to(root / 'other')
            forget_old_sessions(root, keep=root / 'native-window-0')
            self.assertEqual({path.name for path in root.iterdir()},
                             {'native-window-0', 'native-window-5', 'native-window-6', 'native-window-7',
                              'native-window-8', 'native-window-link', 'other'})
            self.assertEqual(KEPT_SESSIONS, 5)


if __name__ == '__main__':
    unittest.main()
