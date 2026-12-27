# SPDX-License-Identifier: Apache-2.0
"""An app's start: one interpreter, and the host is asked once per version."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from luma_appkit import migration_startup as start

KIT = Path(start.__file__).resolve().parents[1]


class Note(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.asked = []
        self.reply = 'ready'
        self.settled = True
        self.identity()
        (self.root / 'machine').write_text('1' * 32 + '\n')
        test = self
        class Bus:
            def call_sync(self, *args):
                if args[3] == 'Settled':
                    if isinstance(test.settled, Exception): raise test.settled
                    class Answer: unpack = lambda _: (test.settled,)
                    return Answer()
                test.asked.append(args[3])
                if isinstance(test.reply, Exception): raise test.reply
                class Reply: unpack = lambda _: (test.reply,)
                return Reply()
        for target, name, value in ((start, 'INFO', self.root / 'info'), (start, 'MACHINE', self.root / 'machine')):
            patcher = patch.object(target, name, value); patcher.start(); self.addCleanup(patcher.stop)
        for patcher in (patch.object(start.Gio, 'bus_get_sync', return_value=Bus()),
                        patch.dict(os.environ, {'XDG_STATE_HOME': str(self.root / 'state')})):
            patcher.start(); self.addCleanup(patcher.stop)

    def identity(self, app='org.projectluma.Weather', commit='a' * 64):
        (self.root / 'info').write_text(
            f'[Application]\nname={app}\nruntime=runtime/x\n\n[Instance]\ninstance-id=5\napp-commit={commit}\n')

    def starts(self):
        before = len(self.asked)
        start.prepare()
        return len(self.asked) - before

    def test_the_host_is_asked_once_per_version(self):
        self.assertEqual([self.starts(), self.starts(), self.starts()], [1, 0, 0])
        self.identity(commit='b' * 64)
        self.assertEqual([self.starts(), self.starts()], [1, 0])

    def test_a_host_with_work_at_each_start_is_always_asked(self):
        for answer in (False, start.GLib.Error('UnknownMethod')):
            self.settled = answer
            self.assertEqual([self.starts(), self.starts()], [1, 1])
        self.settled = True
        self.assertEqual([self.starts(), self.starts()], [1, 0])

    def test_another_app_computer_or_profile_asks_again(self):
        self.starts()
        self.identity(app='org.projectluma.Clock'); self.assertEqual(self.starts(), 1)
        (self.root / 'machine').write_text('2' * 32); self.assertEqual(self.starts(), 1)
        os.environ['XDG_STATE_HOME'] = str(self.root / 'restored'); self.assertEqual(self.starts(), 1)

    def test_a_refusal_is_never_noted(self):
        self.reply = 'busy'
        for _ in range(2):
            with self.assertRaises(RuntimeError): start.prepare()
        self.reply = start.GLib.Error('no answer')
        with self.assertRaises(RuntimeError): start.prepare()
        self.assertFalse((self.root / 'state').exists())
        self.reply = 'ready'
        self.assertEqual(self.starts(), 1)

    def test_a_start_works_where_nothing_can_be_noted(self):
        (self.root / 'state').write_text('a file, not a folder')
        self.assertEqual([self.starts(), self.starts()], [1, 1])
        (self.root / 'machine').unlink()
        self.assertEqual(self.starts(), 1)

    def test_an_app_without_identity_is_refused(self):
        (self.root / 'info').unlink()
        with self.assertRaises(RuntimeError): start.prepare()


class SameInterpreter(unittest.TestCase):
    """What an app sees must not depend on who started its code."""
    CODE = ('import json,os,sys\nimport __main__\n'
            'class Kept: pass\n'
            'print(json.dumps({"argv":sys.argv,"name":__name__,"file":__file__,"main":__main__.__name__,'
            '"found":__main__.Kept is Kept,"pid":os.getpid(),"comm":open("/proc/self/comm").read().strip() if os.path.exists("/proc/self/comm") else "",'
            '"cwd_first":os.getcwd() in sys.path or "" in sys.path}))\nraise SystemExit(7)\n')

    def launch(self, text, *arguments, name='demo-real'):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve(); program = root / name
            program.write_text(text); program.chmod(0o755)
            (root / 'demo_app.py').write_text(self.CODE)
            code = 'from luma_appkit import migration_startup as m; m.prepare=lambda: None; m.run(m.sys.argv[1:])'
            process = subprocess.Popen([sys.executable, '-c', code, name, *arguments], cwd=root, text=True,
                stdout=subprocess.PIPE, env={**os.environ, 'PATH': f'{root}:{os.environ["PATH"]}', 'PYTHONPATH': str(KIT)})
            output, _ = process.communicate(timeout=60)
            return process, output, root

    def test_a_python_app_runs_in_the_interpreter_that_is_there(self):
        process, output, root = self.launch('#!/usr/bin/python3 -sP\n' + self.CODE, 'a b', '--view')
        seen = json.loads(output)
        self.assertEqual(process.returncode, 7)
        self.assertEqual(seen['pid'], process.pid)
        self.assertEqual(seen['argv'], [str(root / 'demo-real'), 'a b', '--view'])
        self.assertEqual((seen['name'], seen['main'], seen['found']), ('__main__', '__main__', True))
        self.assertFalse(seen['cwd_first'])
        if sys.platform == 'linux': self.assertEqual(seen['comm'], 'demo-real')

    def test_a_module_app_too(self):
        process, output, root = self.launch('#!/bin/sh\nexec python3 -m demo_app "$@"\n', 'x')
        seen = json.loads(output)
        self.assertEqual((process.returncode, seen['pid']), (7, process.pid))
        self.assertEqual(seen['argv'], [str(root / 'demo_app.py'), 'x'])
        self.assertEqual((seen['name'], seen['found']), ('__main__', True))

    def test_any_other_command_is_started_as_it_is(self):
        for text in ('#!/bin/sh\necho "$$ $1"\nexit 5\n', '#!/bin/sh\nexport A=1\nexec python3 -m demo_app "$@"\n',
                     '#!/usr/bin/python3 -I\nimport os,sys;print(os.getpid(),sys.argv[1]);sys.exit(5)\n'):
            process, output, _ = self.launch(text, 'arg')
            if 'demo_app' in text: self.assertEqual(json.loads(output)['pid'], process.pid)
            else: self.assertEqual((process.returncode, output), (5, f'{process.pid} arg\n'))


if __name__ == '__main__':
    unittest.main()
