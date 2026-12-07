#!/usr/bin/python3
"""A desktop Mod's session ends with nothing of it left running: session-bound and session-end."""

import importlib.machinery
import importlib.util
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
SESSION = ROOT / 'scripts/mods/desktop/session'


def watcher():
    loader = importlib.machinery.SourceFileLoader('session_end', str(SESSION / 'session-end'))
    spec = importlib.util.spec_from_loader('session_end', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class SessionBound(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.bin = pathlib.Path(self.directory.name)
        self.log = self.bin / 'calls'
        (self.bin / 'systemd-run').write_text(f'#!/bin/sh\necho "$@" >> {self.log}\n')
        (self.bin / 'systemd-run').chmod(0o755)

    def run_bound(self, **env):
        return subprocess.run([str(SESSION / 'session-bound'), 'sh', '-c', 'echo "session $$"'],
                              env={'PATH': f'{self.bin}:/usr/bin:/bin', **env}, capture_output=True, text=True)

    def test_the_session_hands_itself_to_the_watcher_then_becomes_the_desktop(self):
        result = self.run_bound(XDG_SESSION_ID='7')
        self.assertEqual(result.returncode, 0, result.stderr)
        call = self.log.read_text().split()
        self.assertEqual(call[:5], ['--user', '--quiet', '--collect', '--no-block', '--unit=luma-mod-session-end-7'])
        # The pid it hands over is the session program's own: session-bound execs into it.
        pid = result.stdout.split()[1]
        self.assertEqual(call[-3:], [str(SESSION / 'session-end'), pid, '7'])

    def test_without_a_session_it_only_starts_the_desktop(self):
        result = self.run_bound()
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.startswith('session '))
        self.assertFalse(self.log.exists())


class SessionEnd(unittest.TestCase):
    def setUp(self):
        self.module = watcher()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        units = pathlib.Path(self.directory.name, 'session-units')
        units.write_text('unit plasma-plasmashell.service\nunit plasma-kded6.service\nbus org.kde.kded6\n')
        self.calls = []
        self.loaded = 'plasma-plasmashell.service loaded active running x\ndbus-:1.4-org.kde.kded6@0.service loaded\n'
        for patch in (mock.patch.object(self.module, 'UNITS', units),
                      mock.patch.object(self.module, 'run', self.fake_run),
                      mock.patch.object(self.module, 'wait_for', lambda pid, session: self.calls.append('waited'))):
            patch.start()
            self.addCleanup(patch.stop)

    def fake_run(self, *args):
        self.calls.append(args)
        return self.loaded if 'list-units' in args else ''

    def test_the_end_stops_the_graphical_session_and_the_mods_units(self):
        with mock.patch.object(self.module, 'session_desktop', lambda session: 'plasma'), \
                mock.patch.object(self.module, 'other_sessions', lambda session: []):
            self.assertEqual(self.module.main(['session-end', '4242', '7']), 0)
        self.assertEqual(self.calls[0], 'waited')
        self.assertIn(('systemctl', '--user', 'stop', 'graphical-session.target'), self.calls)
        listed = next(call for call in self.calls if 'list-units' in call)
        self.assertEqual(listed[-4:], ('plasma-plasmashell.service', 'plasma-kded6.service',
                                       'dbus-*-org.kde.kded6@*.service', 'dbus-*-org.kde.kded6.service'))
        self.assertEqual(self.calls[-1], ('systemctl', '--user', 'stop', 'plasma-plasmashell.service',
                                          'dbus-:1.4-org.kde.kded6@0.service'))

    def test_another_graphical_session_keeps_the_target_and_its_own_desktop(self):
        desktops = {'7': 'plasma', '9': 'cosmic'}
        with mock.patch.object(self.module, 'session_desktop', desktops.get), \
                mock.patch.object(self.module, 'other_sessions', lambda session: ['9']):
            self.module.main(['session-end', '4242', '7'])
        self.assertNotIn(('systemctl', '--user', 'stop', 'graphical-session.target'), self.calls)
        self.assertTrue(any('stop' in call and 'plasma-plasmashell.service' in call for call in self.calls
                            if isinstance(call, tuple)))
        self.calls.clear()
        with mock.patch.object(self.module, 'session_desktop', lambda session: 'plasma'), \
                mock.patch.object(self.module, 'other_sessions', lambda session: ['9']):
            self.module.main(['session-end', '4242', '7'])
        # Session 9 runs Plasma too: its units stay.
        self.assertFalse(any(isinstance(call, tuple) and call[:3] == ('systemctl', '--user', 'stop')
                             for call in self.calls))

    def test_bad_arguments(self):
        self.assertEqual(self.module.main(['session-end', 'x', '7']), 2)
        self.assertEqual(self.module.main(['session-end', '1', '7; rm']), 2)

    def test_the_mod_is_named_by_its_libexec_directory(self):
        self.assertEqual(self.module.MOD, 'session')  # here; luma-mod-kde-plasma in a layer is kde-plasma
        self.assertEqual(pathlib.Path('/usr/libexec/luma-mod-kde-plasma').name.removeprefix('luma-mod-'), 'kde-plasma')

    @unittest.skipUnless(hasattr(os, 'pidfd_open') and pathlib.Path('/proc/self/cgroup').is_file(), 'Linux')
    def test_a_pid_outside_the_session_is_not_waited_for(self):
        child = subprocess.Popen(['sleep', '30'])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        module = watcher()
        module.wait_for(child.pid, '999999')  # returns at once: not that session's scope

    @unittest.skipUnless(hasattr(os, 'pidfd_open'), 'Linux')
    def test_a_gone_session_ends_at_once(self):
        child = subprocess.Popen(['true'])
        child.wait()
        watcher().wait_for(child.pid, '1')


class Build(unittest.TestCase):
    def test_every_session_file_goes_through_session_bound(self):
        text = (ROOT / 'scripts/mods/desktop/container.sh').read_text()
        self.assertIn('scripts/mods/desktop/session/session-bound', text)
        self.assertIn('sed -i "s|^Exec=|Exec=/usr/libexec/luma-mod-$MOD_NAME/session-bound |" "$f"', text)
        self.assertIn('"$P$MOD/session-units"', text)
        # The wrapper goes in front of the Mod's own wrapper: it is the outermost.
        wrapper = text.index('$SESSION_WRAPPER |" "$f"')
        bound = text.index('session-bound |" "$f"')
        self.assertLess(wrapper, bound)

    def test_scripts_parse(self):
        subprocess.run(['sh', '-n', str(SESSION / 'session-bound')], check=True)
        compile((SESSION / 'session-end').read_text(), 'session-end', 'exec')
        for name in ('session-bound', 'session-end'):
            self.assertTrue(os.access(SESSION / name, os.X_OK), name)


if __name__ == '__main__':
    unittest.main()
