#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The image's launcher of a first-party app exists only while the app does."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('first_party_launchers', REPO / 'scripts/os/lib/first_party_launchers.py')
launchers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launchers)

PROBE = '''import json
from gi.repository import Gio
print(json.dumps({app.get_id(): app.get_string('X-Origin') for app in Gio.AppInfo.get_all()}))
'''


def entry(path, name, program, *more):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(['[Desktop Entry]', 'Type=Application', f'Name={name}', f'Exec={program} %U', *more]) + '\n')


class Launchers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.native, self.overrides = (self.root / folder for folder in launchers.FOLDERS)
        self.flatpak = self.root / 'flatpak/exports'
        self.bin = self.root / 'bin'
        # GIO skips an entry whose Exec is missing: every program exists here.
        for name in ('notes', 'web', 'terminal', 'flatpak'):
            self.program(self.bin / name)
        entry(self.native / 'org.luma.Notes.desktop', 'Notes', self.bin / 'notes', 'X-Origin=image', '',
              '[Desktop Action new]', 'Name=New', f'Exec={self.bin / "notes"} --new')
        entry(self.native / 'org.luma.Web.desktop', 'Web', self.bin / 'web', 'X-Origin=image')
        entry(self.native / 'web-browser.desktop', 'Web', self.bin / 'web', 'X-Origin=image')
        entry(self.native / 'org.luma.Terminal.desktop', 'Terminal', self.bin / 'terminal', 'X-Origin=image')
        entry(self.overrides / 'org.luma.Web.desktop', 'Web', self.bin / 'web', 'X-Origin=override')
        contract = self.root / 'usr/share/luma/first-party-app-roles.json'
        contract.write_text(json.dumps({'roles': {'org.luma.Notes': 'signed-system-flatpak', 'org.luma.Web': 'signed-system-flatpak',
                                                  'org.luma.NoLauncherHere': 'signed-system-flatpak'}}))
        # The tree under test looks for the Flatpaks inside itself.
        launchers.EXPORTS, before = str(self.flatpak / 'bin'), launchers.EXPORTS
        self.addCleanup(setattr, launchers, 'EXPORTS', before)

    @staticmethod
    def program(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\n')
        path.chmod(0o755)

    def install(self, app, installation=None):
        exports = installation or self.flatpak
        self.program(exports / 'bin' / app)
        entry(exports / 'share/applications' / f'{app}.desktop', app, self.bin / 'flatpak', 'X-Origin=flatpak')

    def remove(self, app):
        (self.flatpak / 'bin' / app).unlink()
        (self.flatpak / 'share/applications' / f'{app}.desktop').unlink()

    def found(self):
        folders = (self.overrides.parent, self.flatpak / 'share', self.native.parent)
        environment = dict(os.environ, HOME=str(self.root / 'home'), XDG_DATA_HOME=str(self.root / 'home/share'),
                           XDG_DATA_DIRS=':'.join(map(str, folders)))
        return json.loads(subprocess.run([sys.executable, '-c', PROBE], env=environment, check=True,
                                         capture_output=True, text=True).stdout)

    def test_a_removed_app_has_no_launcher_and_an_installed_one_has(self):
        self.assertIn('org.luma.Notes.desktop', self.found())  # as it was: the app is not installed
        launchers.compose(self.root)
        self.assertEqual(self.found(), {'org.luma.Terminal.desktop': 'image'})
        self.install('org.luma.Notes')
        self.install('org.luma.Web')
        self.assertEqual(self.found(), {'org.luma.Terminal.desktop': 'image', 'org.luma.Notes.desktop': 'flatpak',
                                        'org.luma.Web.desktop': 'override', 'web-browser.desktop': 'image'})
        self.remove('org.luma.Web')
        self.assertEqual(set(self.found()), {'org.luma.Terminal.desktop', 'org.luma.Notes.desktop'})

    def test_an_app_installed_for_one_person_is_theirs(self):
        launchers.compose(self.root)
        self.install('org.luma.Notes', self.root / 'home')  # ~/.local/share comes before every system folder
        self.assertEqual(self.found()['org.luma.Notes.desktop'], 'flatpak')

    def test_the_key_goes_into_the_main_group(self):
        changed = launchers.compose(self.root)
        self.assertEqual({path.name for path in changed}, {'org.luma.Notes.desktop', 'org.luma.Web.desktop', 'web-browser.desktop'})
        text = (self.native / 'org.luma.Notes.desktop').read_text()
        self.assertLess(text.index(f'TryExec={self.flatpak}/bin/org.luma.Notes\n'), text.index('[Desktop Action new]'))
        with self.assertRaisesRegex(ValueError, 'already has a TryExec'):
            launchers.compose(self.root)


if __name__ == '__main__':
    unittest.main()
