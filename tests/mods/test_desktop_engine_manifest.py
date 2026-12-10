#!/usr/bin/python3
"""engine-manifest.py: the Mods engine's record of a desktop Mod, written by the desktop Mod build."""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/mods/desktop/engine-manifest.py'


class EngineManifest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = pathlib.Path(self.directory.name)
        self.tree, self.config = root / 'tree', root / 'config'
        for path in ('usr/share/wayland-sessions', 'usr/lib/systemd/user/foo.target.wants', 'usr/share/dbus-1/services',
                     'usr/bin'):
            (self.tree / path).mkdir(parents=True)
        (self.tree / 'usr/share/wayland-sessions/foo.desktop').write_text(
            '[Desktop Entry]\nName=Foo\nExec=/usr/bin/start-foo\nDesktopNames=Foo;Bar;\n')
        (self.tree / 'usr/lib/systemd/user/foo-panel.service').write_text('[Service]\nExecStart=/usr/bin/foo\n')
        os.symlink('../foo-panel.service', self.tree / 'usr/lib/systemd/user/foo.target.wants/foo-panel.service')
        (self.tree / 'usr/share/dbus-1/services/org.foo.Panel.service').write_text('[D-BUS Service]\nName=org.foo.Panel\n')
        (self.tree / 'usr/bin/start-foo').write_text('#!/bin/sh\n')
        (self.tree / 'usr/bin/start-foo').chmod(0o755)
        self.image = root / 'foo.raw'
        self.image.write_bytes(b'image')
        self.config.mkdir()
        (self.config / 'manifest.json').write_text(json.dumps({
            'id': 'org.projectluma.mod.foo', 'title': 'Foo', 'summary': 'A desktop.',
            'special_modes': {'/usr/bin/x': {'mode': '4755', 'reason': 'r'}}}))

    def build(self, *extra):
        return subprocess.run([sys.executable, '-I', str(SCRIPT), 'foo', '--tree', str(self.tree), '--image',
                               str(self.image), '--config', str(self.config), *extra],
                              capture_output=True, text=True)

    def test_the_record_names_the_os_build_it_was_made_for(self):
        base = pathlib.Path(self.directory.name) / 'base'
        base.mkdir()
        (base / 'os-release').write_text('ID=luma\nVERSION_ID=1\nIMAGE_VERSION=20261208.1\nSYSEXT_LEVEL=20261208.1\n')
        (base / 'commit').write_text('c' * 64 + ' luma/1/x86_64/nightly\n')
        result = self.build('--base', str(base))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['built_for'],
                         {'commit': 'c' * 64, 'image_version': '20261208.1', 'sysext_level': '20261208.1'})
        self.assertNotIn('built_for', json.loads(self.build().stdout))

    def test_the_record_lists_what_the_layer_brings(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(result.stdout)
        self.assertEqual((manifest['name'], manifest['kind'], manifest['title']), ('foo', 'desktop', 'Foo'))
        sysext = manifest['layers']['sysext']
        self.assertEqual(sysext['path'], '/var/lib/luma/mods/available/foo.raw')
        self.assertEqual(sysext['enable'], '/etc/extensions/foo.raw')
        self.assertEqual(sysext['size'], 5)
        self.assertEqual(len(sysext['sha256']), 64)
        files = {entry['path']: entry for entry in sysext['files']}
        start = files['/usr/bin/start-foo']
        self.assertEqual((start['type'], start['mode'], start['uid']), ('file', '0755', os.getuid()))
        self.assertEqual(start['sha256'], 'a8076d3d28d21e02012b20eaf7dbf75409a6277134439025f282e368e3305abf')
        self.assertNotIn('package', start)
        self.assertEqual(manifest['presentations'], ['desktop', 'tablet'])
        self.assertEqual(manifest['session_scoped_settings'], [])
        self.assertEqual(files['/usr/lib/systemd/user/foo.target.wants/foo-panel.service']['type'], 'symlink')
        self.assertIn('/usr/lib/systemd/user/foo-panel.service', manifest['units'])
        self.assertIn('/usr/lib/systemd/user/foo.target.wants/foo-panel.service', manifest['units'])
        self.assertEqual(manifest['dbus_names'], ['org.foo.Panel'])
        self.assertEqual(manifest['desktop'], {'sessions': ['/usr/share/wayland-sessions/foo.desktop'],
                                               'desktop_names': ['Bar', 'Foo']})
        self.assertEqual(manifest['special_modes'], {'/usr/bin/x': {'mode': '4755', 'reason': 'r'}})
        self.assertFalse(manifest['default_enabled'])
        self.assertEqual(manifest['data'], [])

    def test_package_builds_presentations_and_scoped_settings_are_recorded(self):
        owners = pathlib.Path(self.directory.name) / 'owners.txt'
        owners.write_text('/usr/bin/start-foo\tfoo-1.0-1.fc44.x86_64\n/usr/bin\tfilesystem-3-1.fc44.x86_64\n')
        declared = json.loads((self.config / 'manifest.json').read_text())
        declared['session_scoped_settings'] = ['/sm/puri/phosh/', '/org/gnome/desktop/a11y/applications/screen-reader-enabled']
        (self.config / 'manifest.json').write_text(json.dumps(declared))
        result = self.build('--owners', str(owners), '--presentations', 'mobile tablet')
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(result.stdout)
        files = {entry['path']: entry for entry in manifest['layers']['sysext']['files']}
        self.assertEqual(files['/usr/bin/start-foo']['package'], 'foo-1.0-1.fc44.x86_64')
        self.assertNotIn('package', files['/usr/bin'])  # directories are never one package's
        self.assertEqual(manifest['presentations'], ['mobile', 'tablet'])
        self.assertEqual(manifest['session_scoped_settings'],
                         ['/org/gnome/desktop/a11y/applications/screen-reader-enabled', '/sm/puri/phosh/'])

    def test_prairie_settings_and_unknown_presentations_are_refused(self):
        for scoped in (['/org/gnome/shell/'], ['/org/gnome/'], ['/org/project-luma/shell/'], ['/'], ['sm/puri/']):
            declared = json.loads((self.config / 'manifest.json').read_text())
            declared['session_scoped_settings'] = scoped
            (self.config / 'manifest.json').write_text(json.dumps(declared))
            result = self.build()
            self.assertNotEqual(result.returncode, 0, scoped)
            self.assertIn('session_scoped_settings', result.stderr)
        declared['session_scoped_settings'] = []
        (self.config / 'manifest.json').write_text(json.dumps(declared))
        self.assertNotEqual(self.build('--presentations', 'phone').returncode, 0)

    def test_the_engine_accepts_the_record(self):
        sys.path.insert(0, str(ROOT / 'src/luma-mods'))
        try:
            from luma_mods import builtin_engine as engine
        finally:
            sys.path.pop(0)
        out = pathlib.Path(self.directory.name, 'available')
        out.mkdir()
        self.assertEqual(self.build('--out', str(out / 'foo.json')).returncode, 0)
        (out / 'foo.raw').write_bytes(b'image')
        from unittest import mock
        with mock.patch.object(engine, 'DELIVERED', out), mock.patch.object(engine, 'BUILTIN', out / 'none'), \
                mock.patch.object(engine, '_read_json', lambda path, limit=0: json.loads(pathlib.Path(path).read_text())), \
                mock.patch.object(engine, 'delivered_layer', lambda name: {
                    'path': f'/var/lib/luma/mods/available/{name}.raw', 'enable': f'/etc/extensions/{name}.raw'}):
            manifest = engine.load('foo')
        self.assertEqual(engine.desktop_keys(manifest, set()), ({'foo'}, {'foo', 'bar'}))
        self.assertEqual(engine.steps(manifest, 'reinstall')[2], 'Turning Foo on')

    def test_identity_is_required(self):
        (self.config / 'manifest.json').write_text(json.dumps({'title': 'Foo'}))
        self.assertNotEqual(self.build().returncode, 0)

    def test_every_desktop_mod_has_an_identity(self):
        for mod in ('kde-plasma', 'cosmic'):
            declared = json.loads((ROOT / 'config/mods' / mod / 'manifest.json').read_text())
            for key in ('id', 'title', 'summary'):
                self.assertTrue(declared.get(key), (mod, key))
            self.assertEqual(declared['id'], f'org.projectluma.mod.{mod}')

    def test_the_build_writes_it(self):
        text = (ROOT / 'scripts/mods/desktop/container.sh').read_text()
        self.assertIn('scripts/mods/desktop/engine-manifest.py" "$MOD_NAME"', text)
        self.assertIn('--out "$O/$MOD_NAME.json"', text)


if __name__ == '__main__':
    unittest.main()
