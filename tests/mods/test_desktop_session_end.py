#!/usr/bin/python3
"""A desktop Mod's session ends with nothing of it left running: session-bound and session-end."""

import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import signal
import subprocess
import sys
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
        self.bin = pathlib.Path(self.directory.name).resolve()
        self.libexec = self.bin / 'luma-mod-test'
        self.libexec.mkdir()
        shutil.copy2(SESSION / 'session-bound', self.libexec)
        self.log = self.bin / 'calls'
        for name, body in (('systemd-run', 'echo "systemd-run $*" >> {log}'),
                           ('systemctl', 'echo "systemctl $*" >> {log}'),
                           # The end takes a while (units stopping); it must be over when the session is.
                           ('luma-mod-test/session-end', 'sleep 0.3; echo "session-end $*" >> {log}')):
            (self.bin / name).write_text('#!/bin/sh\n' + body.format(log=self.log) + '\n')
            (self.bin / name).chmod(0o755)

    def start_bound(self, desktop, **env):
        return subprocess.Popen([sys.executable, '-I', str(self.libexec / 'session-bound'), 'sh', '-c', desktop],
                                env={'PATH': f'{self.bin}:/usr/bin:/bin', **env}, stdout=subprocess.PIPE, text=True)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_the_session_ends_before_the_display_manager_sees_it_end(self):
        bound = self.start_bound(f'echo "desktop $PPID" >> {self.log}; exit 3', XDG_SESSION_ID='7')
        self.assertEqual(bound.wait(timeout=20), 3)
        calls = self.calls()
        watch = calls[0].split()
        self.assertEqual(watch[1:6], ['--user', '--quiet', '--collect', '--no-block', '--unit=luma-mod-session-end-7'])
        self.assertEqual(watch[-3:], [str(self.libexec / 'session-end'), str(bound.pid), '7'])
        # The desktop runs as session-bound's child; once it exits, the watcher is cancelled and the end
        # (graphical-session.target and the Mod's units stopping) is over before session-bound exits, so
        # a sign-in right after finds no graphical session left running.
        self.assertEqual(calls[1:], [f'desktop {bound.pid}', 'systemctl --user stop luma-mod-session-end-7',
                                     'session-end --ended 7'])

    def test_it_starts_where_apps_stay_open_and_comes_back_once(self):
        libexec = self.bin / 'luma-mod-kde-plasma'
        libexec.mkdir()
        shutil.copy2(self.libexec / 'session-end', libexec)
        hold = self.bin / 'hold'
        hold.write_text(f'#!/bin/sh\necho "hold $1" >> {self.log}\nshift\nexec "$@"\n')
        hold.chmod(0o755)
        bound = libexec / 'session-bound'
        bound.write_text((SESSION / 'session-bound').read_text().replace('/usr/libexec/luma-swap/luma-hold-session', str(hold)))
        bound.chmod(0o755)
        ran = subprocess.run([str(bound), 'sh', '-c', f'echo "desktop $1 ${{LUMA_MOD_USUAL-none}}" >> {self.log}', 'x', 'two words'],
                             env={'PATH': f'{self.bin}:{os.path.dirname(sys.executable)}:/usr/bin:/bin'}, timeout=20)
        self.assertEqual(ran.returncode, 0)
        self.assertEqual(self.calls()[:2], ['hold kde-plasma', 'desktop two words none'])
        # one that can't be run keeps nobody out
        self.log.write_text('')
        hold.chmod(0o644)
        self.assertEqual(subprocess.run([str(bound), 'sh', '-c', f'echo desktop >> {self.log}'],
                                        env={'PATH': f'{self.bin}:{os.path.dirname(sys.executable)}:/usr/bin:/bin'}, timeout=20).returncode, 0)
        self.assertEqual(self.calls()[:1], ['desktop'])

    def test_a_signal_to_the_session_reaches_the_desktop_and_the_session_still_ends(self):
        bound = self.start_bound(f'trap "echo terminated >> {self.log}; exit 0" TERM; echo ready; '
                                 'for i in $(seq 200); do sleep 0.1; done', XDG_SESSION_ID='7')
        self.assertEqual(bound.stdout.readline(), 'ready\n')
        bound.send_signal(signal.SIGTERM)
        self.assertEqual(bound.wait(timeout=20), 0)
        self.assertEqual(self.calls()[1:], ['terminated', 'systemctl --user stop luma-mod-session-end-7',
                                            'session-end --ended 7'])

    def test_a_signal_while_the_desktop_starts_reaches_it_too(self):
        # subprocess.Popen returns late: the signal comes once the desktop runs, before its pid is known.
        late = ('import os, runpy, signal, subprocess, sys\n'
                'start = subprocess.Popen\n'
                'def popen(command, **options):\n'
                '    child = start(command, **options)\n'
                '    if command[0] == "sh":\n'
                '        sys.stdin.readline()\n'
                '        os.kill(os.getpid(), signal.SIGTERM)\n'
                '    return child\n'
                'main = runpy.run_path(sys.argv[1])["main"]\n'
                'subprocess.Popen = popen\n'
                'raise SystemExit(main(sys.argv[1:]))\n')
        desktop = f'trap "echo terminated >> {self.log}; exit 0" TERM; echo ready; for i in $(seq 200); do sleep 0.1; done'
        bound = subprocess.Popen([sys.executable, '-c', late, str(self.libexec / 'session-bound'), 'sh', '-c', desktop],
                                 env={'PATH': f'{self.bin}:/usr/bin:/bin', 'XDG_SESSION_ID': '7'},
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertEqual(bound.stdout.readline(), 'ready\n')
        bound.stdin.write('\n')
        bound.stdin.flush()
        self.assertEqual(bound.wait(timeout=20), 0)
        self.assertEqual(self.calls()[1:], ['terminated', 'systemctl --user stop luma-mod-session-end-7',
                                            'session-end --ended 7'])

    def test_without_a_session_it_only_becomes_the_desktop(self):
        bound = self.start_bound('echo "session $$"')
        self.assertEqual(bound.stdout.read().split(), ['session', str(bound.pid)])
        self.assertEqual(bound.wait(timeout=20), 0)
        self.assertEqual(self.calls(), [])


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

    def test_an_ended_session_is_not_waited_for(self):
        with mock.patch.object(self.module, 'session_desktop', lambda session: 'plasma'), \
                mock.patch.object(self.module, 'other_sessions', lambda session: []):
            self.assertEqual(self.module.main(['session-end', '--ended', '7']), 0)
        self.assertNotIn('waited', self.calls)
        self.assertEqual(self.calls[0], ('systemctl', '--user', 'stop', 'graphical-session.target'))

    def test_bad_arguments(self):
        self.assertEqual(self.module.main(['session-end', 'x', '7']), 2)
        self.assertEqual(self.module.main(['session-end', '1', '7; rm']), 2)
        self.assertEqual(self.module.main(['session-end', '--ended']), 2)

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
        for name in ('session-bound', 'session-end'):
            compile((SESSION / name).read_text(), name, 'exec')
        for name in ('session-bound', 'session-end'):
            self.assertTrue(os.access(SESSION / name, os.X_OK), name)


if __name__ == '__main__':
    unittest.main()
