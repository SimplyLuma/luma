#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""luma-app-launch is the one way into an application from the image: the
signed application, or a window that says it is missing; never the old copy."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'src/luma-platform/apphost/luma-app-launch.c'
sys.path.insert(0, str(ROOT / 'src/luma-installer'))
from luma_installer import missing_app, native_app_roles

COMMANDS = dict(re.findall(r'\{"([^"]+)", "([^"]+)"\}', SOURCE.read_text()))
# These have a hand-over of their own, or no window in the image.
OTHERS = {'org.gnome.Nautilus', 'org.projectluma.Depot', 'org.projectluma.Ari', 'org.projectluma.Imager'}


class Commands(unittest.TestCase):
    def test_every_application_of_the_image_has_its_command(self):
        apps = json.loads((ROOT / 'config/os/first-party-app-baseline.json').read_text())['applications']
        self.assertEqual(set(COMMANDS.values()), set(apps) - OTHERS)

    def test_the_command_is_a_link_to_the_door(self):
        specs = '\n'.join(path.read_text() for path in (ROOT / 'packaging/rpm').glob('*.spec'))
        for command in COMMANDS:
            if command.startswith('prairie-'):
                self.assertIn('ln -s %{_libexecdir}/luma-app-launch %{buildroot}%{_bindir}/prairie-$app', specs)
                continue
            if command == 'luma-mods':
                self.assertIn('"/usr/libexec/luma-app-launch"', (ROOT / 'src/luma-mods/bin/luma-mods').read_text())
                continue
            self.assertIn(f'ln -s %{{_libexecdir}}/luma-app-launch %{{buildroot}}%{{_bindir}}/{command}\n', specs)
            self.assertRegex(specs, rf'(?m)^%{{_libexecdir}}/luma-app-launchers/{re.escape(command)}$')


@unittest.skipUnless(shutil.which('cc') and sys.platform == 'linux', 'needs a C compiler')
class Door(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = cls.root = Path(cls.temp.name)
        cls.roles, cls.exports, cls.launchers = root / 'roles.json', root / 'exports', root / 'launchers'
        cls.exports.mkdir(); cls.launchers.mkdir()
        for name in ('flatpak', 'python'):
            (root / name).write_text(f'#!/bin/sh\nprintf "%s\\n" {name} "$@"\n'); (root / name).chmod(0o755)
        cls.door = root / 'luma-app-launch'
        subprocess.run(['cc', '-O2', '-Wall', '-Wextra', '-Werror', '-o', cls.door, SOURCE, f'-DLUMA_ROLES_OWNER={os.getuid()}',
                        *(f'-D{key}="{value}"' for key, value in {
                            'LUMA_ROLES': cls.roles, 'LUMA_EXPORTS': cls.exports, 'LUMA_LAUNCHER_DIR': cls.launchers,
                            'LUMA_FLATPAK': root / 'flatpak', 'LUMA_PYTHON': root / 'python'}.items())], check=True)
        for command in COMMANDS:
            (root / command).symlink_to(cls.door); (cls.launchers / command).write_text('')
        for name in ('org.projectluma.Terminal', 'luma-terminal'): (cls.launchers / name).write_text('')
        (root / 'luma-terminal').symlink_to(cls.door)

    @classmethod
    def tearDownClass(cls): cls.temp.cleanup()

    def setUp(self):
        self.contract({app: 'signed-system-flatpak' for app in COMMANDS.values()})
        for path in self.exports.iterdir(): path.unlink()

    def contract(self, roles):
        self.roles.write_text(json.dumps({'roles': roles, 'schema': 'org.projectluma.first-party-app-roles/v1'}, indent=2))
        self.roles.chmod(0o644)

    def install(self, app):
        (self.exports / app).write_text('#!/bin/sh\n'); (self.exports / app).chmod(0o755)

    def run_it(self, *words):
        return subprocess.run([self.root / words[0], *words[1:]], capture_output=True, text=True, cwd=self.root,
                              env={'PATH': os.environ['PATH'], 'LUMA_APP_HOST': '0'}, timeout=10).stdout.splitlines()

    def test_installed(self):
        for command, app in COMMANDS.items():
            self.install(app)
            self.assertEqual(self.run_it(command, '--page', 'x'), ['flatpak', 'run', '--system', '--file-forwarding', app, '--page', 'x'])

    def test_files_reach_the_sandbox(self):
        self.install('org.projectluma.Viewer')
        self.assertEqual(self.run_it('luma-viewer', 'roles.json', 'file:///etc/hosts', '--zoom', 'mailto:a@example.org')[5:],
                         ['@@', 'roles.json', '@@', '@@u', 'file:///etc/hosts', '@@', '--zoom', 'mailto:a@example.org'])

    def test_removed_is_said_and_the_old_copy_stays_shut(self):
        self.assertEqual(self.run_it('org.projectluma.Leaf', 'book.epub'),
                         ['python', '-sP', '-m', 'luma_installer.missing_app', '--open', 'org.projectluma.Leaf', 'book.epub'])
        self.assertEqual(self.run_it('org.projectluma.Leaf', '--gapplication-service')[4:],
                         ['--service', 'org.projectluma.Leaf', '--gapplication-service'])

    def test_agents_stay_with_the_image(self):
        self.install('org.projectluma.Charlie')
        for command in ('org.projectluma.Charlie', 'prairie-clock'):
            self.assertEqual(self.run_it(command, '--agent', '--autostart'),
                             ['python', '-sP', str(self.launchers / command), '--agent', '--autostart'])

    def test_no_contract_no_role_or_an_unsafe_contract_runs_the_program(self):
        native = ['python', '-sP', str(self.launchers / 'prairie-clock')]
        self.contract({'org.projectluma.Clock.Other': 'signed-system-flatpak'})
        self.assertEqual(self.run_it('prairie-clock'), native)
        self.contract({'org.projectluma.Clock': 'native'})
        self.assertEqual(self.run_it('prairie-clock'), native)
        self.contract({'org.projectluma.Clock': 'signed-system-flatpak'}); self.roles.chmod(0o666)
        self.assertEqual(self.run_it('prairie-clock'), native)
        self.roles.unlink()
        self.assertEqual(self.run_it('prairie-clock'), native)
        self.contract({'org.projectluma.Clock': 'signed-system-flatpak'})
        self.assertEqual(self.run_it('luma-terminal'), ['python', '-sP', str(self.launchers / 'luma-terminal')])

    def test_a_program_named_in_full_is_the_same_door(self):
        self.install('org.projectluma.Mods')
        self.assertEqual(self.run_it('luma-app-launch', '/usr/bin/luma-mods', '--page', 'installed')[:5],
                         ['flatpak', 'run', '--system', '--file-forwarding', 'org.projectluma.Mods'])

    def test_it_costs_no_time(self):
        self.install('org.projectluma.Leaf')
        def best(*command):
            times = []
            for _ in range(60):
                start = time.perf_counter()
                subprocess.run(command, stdout=subprocess.DEVNULL, env={}); times.append(time.perf_counter() - start)
            return min(times)
        direct = best(self.root / 'flatpak', 'run'); door = best(self.root / 'org.projectluma.Leaf')
        self.assertLess(door - direct, .005, f'{(door - direct) * 1000:.2f} ms')


class Missing(unittest.TestCase):
    APP = 'org.projectluma.Leaf'

    def opened(self, installed, setup=None, outcome='closed', code='not-installed'):
        # What each look at the disk finds; the last one stays.
        state = iter([*installed, *installed[-1:] * 5])
        with mock.patch.object(missing_app, 'installed', side_effect=lambda _app: next(state)), \
             mock.patch.object(missing_app, 'being_set_up', return_value=setup), \
             mock.patch.object(missing_app, 'run_setup', return_value=outcome) as window, \
             mock.patch.object(missing_app, 'problem', return_value=code), \
             mock.patch.object(missing_app, 'show_repair') as repair, \
             mock.patch.object(missing_app.os, 'execv', side_effect=SystemExit) as execute:
            try: missing_app.open_app(self.APP, ['--page', 'x'])
            except SystemExit: pass
        return window.called, repair.call_args and repair.call_args.args[1], execute.call_args and execute.call_args.args[1]

    def test_what_a_person_sees(self):
        started = ['/usr/bin/flatpak', 'run', '--system', '--file-forwarding', self.APP, '--page', 'x']
        self.assertEqual(self.opened([False, False]), (False, 'not-installed', None))
        self.assertEqual(self.opened([False, True], (3, 23), 'ready'), (True, None, started))
        self.assertEqual(self.opened([False], (3, 23), 'closed'), (True, None, None))
        self.assertEqual(self.opened([False, False], (3, 23), 'stopped'), (True, 'not-installed', None))
        self.assertEqual(self.opened([False, False], code='unsigned'), (False, 'unsigned', None))
        self.assertEqual(self.opened([False, False], code=None), (False, None, started))

    def test_a_link_waits_for_the_browser_or_takes_another(self):
        with mock.patch.object(missing_app, 'other_browser', return_value=True) as other:
            self.APP = 'com.rhyme.viola'
            self.assertEqual(self.opened([False, False]), (False, None, None))
            self.assertTrue(other.called)
        self.assertFalse(missing_app.other_browser('org.projectluma.Leaf', ['https://example.org/']))
        self.assertFalse(missing_app.other_browser('com.rhyme.viola', ['--new-window', 'https://example.org/']))
        self.assertEqual(missing_app.command('com.rhyme.viola', ['https://example.org/'])[-1], 'https://example.org/')

    def test_words(self):
        self.assertEqual(missing_app.setup_text('Leaf', (7, 23)),
                         ('Leaf is being set up', 'It opens here as soon as it is ready. 7 of 23 apps are ready.'))
        self.assertNotIn('of 0', missing_app.setup_text('Leaf', (0, 0))[1])

    def test_the_other_hand_overs_say_it_too(self):
        with mock.patch.object(missing_app, 'being_set_up', return_value=(1, 23)), \
             mock.patch.object(missing_app, 'open_app', return_value=0) as opened:
            native_app_roles.show_repair('com.rhyme.viola', 'not-installed')
        opened.assert_called_once_with('com.rhyme.viola', [])

    def test_only_a_running_first_setup_counts(self):
        from luma_installer import app_baseline_progress as progress
        for status, expected in ((None, None), ({'state': 'done'}, None), ({'state': 'failed'}, None),
                                 ({'state': 'installing', 'apps_ready': 2, 'apps_total': 23}, (2, 23))):
            with mock.patch.object(progress, 'read', return_value=status):
                self.assertEqual(missing_app.being_set_up(), expected)


if __name__ == '__main__':
    unittest.main()
