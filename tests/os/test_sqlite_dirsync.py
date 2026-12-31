#!/usr/bin/python3 -B
# SPDX-License-Identifier: Apache-2.0
"""sqlite_dirsync: a SQLite built with SQLITE_DISABLE_DIRSYNC is refused, wherever it is."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

REPO = Path(__file__).resolve().parents[2]
CHECK = REPO / 'scripts/os/lib/sqlite_dirsync.py'
CODE = b'\x7fELF' + bytes(400_000) + b'SQLite format 3\0' + b'sqlite_master\0'
SAFE = CODE + b'\0ENABLE_FTS5\0\0THREADSAFE=1\0'
UNSAFE = CODE + b'\0DISABLE_DIRSYNC\0ENABLE_FTS5\0\0THREADSAFE=1\0'


class SqliteDirsync(unittest.TestCase):
    def run_on(self, files, *more):
        with tempfile.TemporaryDirectory() as folder:
            for name, data in files.items():
                path = Path(folder, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            return subprocess.run([sys.executable, '-B', CHECK, '--root', folder, *more],
                                  capture_output=True, text=True)

    def test_a_library_that_syncs_is_accepted(self):
        result = self.run_on({'lib64/libsqlite3.so.3.51.2': SAFE}, '--expect', '1')
        self.assertEqual((result.returncode, result.stdout), (0, 'safe /lib64/libsqlite3.so.3.51.2\n'))

    def test_the_switch_is_refused_under_any_name(self):
        result = self.run_on({'lib64/libsqlite3.so.3.51.2': SAFE,
                              'lib/python3/site-packages/thing/_native.abi3.so': UNSAFE})
        self.assertEqual(result.returncode, 1)
        self.assertIn('unsafe /lib/python3/site-packages/thing/_native.abi3.so', result.stderr)

    def test_a_copy_without_an_option_list_needs_an_entry(self):
        result = self.run_on({'bin/tool': CODE})
        self.assertEqual(result.returncode, 1)
        self.assertIn('unlisted /bin/tool', result.stderr)
        result = self.run_on({'lib/opt/viola/browser/chrome': CODE})
        self.assertEqual(result.returncode, 0)
        self.assertIn("unlisted /lib/opt/viola/browser/chrome (Viola's engine", result.stdout)

    def test_the_wrong_folder_is_no_pass(self):
        result = self.run_on({'share/notes.txt': b'SQLite format 3\0'}, '--expect', '1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('expected 1', result.stderr)

    def test_what_is_mounted_into_the_folder_is_left_alone(self):
        sys.path.insert(0, str(CHECK.parent))
        import sqlite_dirsync
        real = os.lstat

        def lstat(path):
            info = real(path)
            if Path(path).name != 'proc':
                return info
            return os.stat_result((*info[:2], info.st_dev + 1, *info[3:10]))
        with tempfile.TemporaryDirectory() as folder:
            for name in ('proc/kcore', 'usr/lib64/libsqlite3.so.0'):
                path = Path(folder, name)
                path.parent.mkdir(parents=True)
                path.write_bytes(SAFE)
            with unittest.mock.patch.object(sqlite_dirsync.os, 'lstat', lstat):
                self.assertEqual(list(sqlite_dirsync.files_below(folder)), [('/usr/lib64/libsqlite3.so.0', 'safe')])

    def test_the_guards_are_called(self):
        for path in ('image/luma-desktop/scripts/finalize-image.sh', 'scripts/depot/build-app.sh',
                     'scripts/depot/runtime/assemble-from-rpms.py'):
            self.assertIn('sqlite_dirsync.py', (REPO / path).read_text(), path)

    def test_the_package_drops_the_switch_and_nothing_else(self):
        added, removed = [], []
        for line in (REPO / 'patches/sqlite/0000-luma-fedora-spec.patch').read_text().splitlines():
            if '-DSQLITE_' in line:
                (added if line.startswith('+') else removed if line.startswith('-') else []).append(line[1:].strip())
        self.assertEqual((added, removed), ([], ['-DSQLITE_DISABLE_DIRSYNC=1 \\'] * 2))
        options = (REPO / 'patches/sqlite/compile-options.txt').read_text().split('\n')
        self.assertNotIn('DISABLE_DIRSYNC', options)
        self.assertIn('SECURE_DELETE', options)


if __name__ == '__main__':
    unittest.main()
