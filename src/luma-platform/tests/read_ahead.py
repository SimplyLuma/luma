# SPDX-License-Identifier: Apache-2.0
"""A cold start asks for the app's files at once; a warm one, or a new version, doesn't."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from luma_appkit import read_ahead


class ReadAhead(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.version('app1', 'runtime1')
        self.note = self.root / read_ahead.NOTE
        for each in (patch.object(read_ahead, 'INFO', str(self.root / 'info')),
                     patch.object(read_ahead, 'ROOTS', (str(self.root) + '/', os.path.realpath(sys.prefix) + '/')),
                     patch.dict(os.environ, XDG_CACHE_HOME=str(self.root))):
            each.start(); self.addCleanup(each.stop)

    def version(self, app, runtime):
        (self.root / 'info').write_text(f'[Instance]\napp-commit={app}\nruntime-commit={runtime}\n')

    def start(self, cached):
        """(files asked for, whether a note will be made)"""
        asked = []
        def advise(descriptor, offset, length, _advice):
            asked.append((os.path.basename(os.readlink(f'/proc/self/fd/{descriptor}')), offset, length))
        with patch.object(os, 'posix_fadvise', advise), \
                patch.object(read_ahead, '_in_memory', lambda _files: cached), \
                patch.object(read_ahead.threading, 'Timer') as timer:
            read_ahead.start()
            for thread in read_ahead.threading.enumerate():
                if thread.name == 'read-ahead':
                    thread.join()
        return sorted(asked), timer.called

    def noted(self):
        library = self.root / 'library.so'
        library.write_bytes(b'x' * read_ahead.PAGE * 40)
        self.note.parent.mkdir(exist_ok=True)
        self.note.write_text(f'app1 runtime1\n{library}\t0 10\t30 5\n/etc/passwd\t0 1\n{self.root}/gone\t0 1\n')

    def test_the_first_start_of_a_version_makes_the_note(self):
        self.assertEqual(self.start(False), ([], True))

    def test_a_cold_start_asks_for_what_was_noted_below_usr_and_app(self):
        self.noted()
        size = read_ahead.PAGE
        self.assertEqual(self.start(False), ([('library.so', 0, 10 * size), ('library.so', 30 * size, 5 * size)], False))

    def test_a_warm_start_asks_for_nothing(self):
        self.noted()
        self.assertEqual(self.start(True), ([], False))

    def test_another_version_makes_a_new_note(self):
        self.noted()
        self.version('app1', 'runtime2')
        self.assertEqual(self.start(False), ([], True))

    def test_a_damaged_note_is_no_reason_to_stop(self):
        self.note.parent.mkdir(exist_ok=True)
        for text in ('app1 runtime1\nnonsense', 'app1 runtime1\n' + str(self.root / 'info') + '\tx y', ''):
            self.note.write_text(text)
            with patch.object(read_ahead.threading, 'Timer'):
                read_ahead.start()

    def test_without_a_sandbox_nothing_happens(self):
        (self.root / 'info').unlink()
        self.assertEqual(self.start(False), ([], False))

    def test_the_note_names_the_libraries_and_modules_in_use(self):
        code = ('import sys, json; from luma_appkit import read_ahead; import sqlite3, email.message; '
                'read_ahead._keep(sys.argv[1], "v"); print(json.dumps(sorted(read_ahead._used())))')
        path = self.root / 'made/note'
        used = json.loads(subprocess.run([sys.executable, '-c', code, str(path)], check=True, text=True,
                                         stdout=subprocess.PIPE).stdout)
        lines = path.read_text().splitlines()
        self.assertEqual(lines[0], 'v')
        self.assertTrue(any('libsqlite3' in line for line in lines), used[:5])
        self.assertTrue(any('/message.' in name for name in used), used[:5])
        self.assertTrue(all(line.startswith('/usr/') for line in lines[1:]))
        # The largest first: the look whether they are in memory is at those.
        sizes = [sum(int(part.split()[1]) for part in line.split('\t')[1:]) for line in lines[1:]]
        self.assertEqual(sizes, sorted(sizes, reverse=True))


if __name__ == '__main__':
    unittest.main()
