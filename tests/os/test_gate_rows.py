#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The gate's summary counts results, not words."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/os/lib/gate_rows.py'
GOOD = 'RESULT fresh-login pass gdm 60 s after a first try that did fail\nINFO 1 unit failed on purpose: fail\nRESULT fresh-off pass \n'


class GateRows(unittest.TestCase):
    def check(self, text, *more):
        with tempfile.NamedTemporaryFile('w') as rows:
            rows.write(text)
            rows.flush()
            done = subprocess.run([sys.executable, '-B', str(SCRIPT), *more, rows.name], capture_output=True, text=True)
        return done.returncode, done.stdout.splitlines()

    def test_the_word_fail_in_a_good_row_is_no_failure(self):
        self.assertEqual(self.check(GOOD), (0, ['2 pass, 0 fail, 0 notrun']))

    def test_a_failed_row_is_one(self):
        self.assertEqual(self.check(GOOD + 'RESULT fresh-units fail a.service (exit-code, boot 1 of 3);\n'),
                         (1, ['RESULT fresh-units fail a.service (exit-code, boot 1 of 3);', '2 pass, 1 fail, 0 notrun']))
        self.assertEqual(self.check('RESULT x fail\n')[0], 1)

    def test_nothing_missing_or_garbled_passes(self):
        self.assertEqual(self.check('')[0], 1)
        self.assertEqual(self.check(GOOD, '--expect', 'fresh-login')[0], 0)
        self.assertEqual(self.check(GOOD, '--expect', 'fresh-apps')[0], 1)
        self.assertEqual(self.check(GOOD + 'RESULT fresh-apps\n')[0], 1)
        for row in ('RESULT a skipped\n', 'fresh-apps fail broken\n', '12:00:01 RESULT a fail\n', 'RESU'):
            self.assertEqual(self.check(GOOD + row)[0], 1, row)
        self.assertEqual(self.check('RESULT a notrun no disk\n')[0], 1)
        self.assertEqual(self.check(GOOD + 'RESULT a notrun no disk\n')[0], 0)
        self.assertEqual(self.check(GOOD + 'RESULT a notrun no disk\n', '--expect', 'a')[0], 1)


if __name__ == '__main__':
    unittest.main()
