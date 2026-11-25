# SPDX-License-Identifier: Apache-2.0
"""Actual GIO desktop catalogue and launch, plus bounded broker controls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from gi.repository import Gio, GLib
from luma_installer import application_directory as directory


class Protocol(unittest.TestCase):
    def test_desktop_ids_refuse_commands_paths_and_controls(self):
        for value in ('../../bin/sh.desktop', '/usr/bin/sh', 'x.desktop\n', 'x.desktop --evil', '', 'x'*260+'.desktop'):
            with self.subTest(value=value), self.assertRaises(ValueError): directory.validate_id(value)
        self.assertEqual(directory.validate_id('org.projectluma.Notes.desktop'),'org.projectluma.Notes.desktop')
    def test_mime_size_and_syntax(self):
        for value in ('x', '/x', 'text/plain\n', 'x/'+'y'*128):
            with self.subTest(value=value), self.assertRaises(ValueError): directory.validate_mime(value)
        directory.validate_mime('text/calendar');directory.validate_mime('')
    def test_file_authority_is_portal_and_uid_scoped(self):
        for uri in ('file:///home/user/.local/share/private/key','file:///run/user/123/doc/ab/../key',
                    'file:///run/user/124/doc/ab/x', 'file://host/run/user/123/doc/ab/x',
                    'file:///run/user/123/doc/not.a.token/x', 'file:///run/user/123/doc/ab/x?key=x',
                    'mailto:user@example.com','https://user:password@example.com/x'):
            with self.subTest(uri=uri), self.assertRaises(ValueError): directory.validate_uris([uri],123,check_files=False)
        directory.validate_uris(['file:///run/user/123/doc/ab/report.pdf','https://example.com/a'],123,check_files=False)
        directory.validate_uris(['file:///run/user/123/doc/9AVY_dAacjHr_F6nIKEYcQ/report.pdf'],123,check_files=False)
        for token in ('', '.', '..', 'a%2Fb', 'a%00b', 'a'*65, 'a%20b'):
            with self.subTest(token=token), self.assertRaises(ValueError):
                directory.validate_uris(['file:///run/user/123/doc/'+token+'/report.pdf'],123,check_files=False)
    def test_document_count_and_total_budget(self):
        directory.validate_uris(['https://example.com/track.flac']*256,check_files=False)
        with self.assertRaises(ValueError):directory.validate_uris(['https://example.com/a']*257,check_files=False)
        with self.assertRaises(ValueError):directory.validate_uris(['https://example.com/'+'a'*4096],check_files=False)
    def test_unsupported_receiver_does_not_launch(self):
        app=mock.Mock();app.should_show.return_value=True;app.supports_files.return_value=False;app.supports_uris.return_value=False
        with mock.patch.object(Gio.DesktopAppInfo,'new',return_value=app),self.assertRaises(ValueError):
            directory.launch_application('org.example.Test.desktop',['https://example.com/a'])
        app.launch.assert_not_called();app.launch_uris.assert_not_called()
    def test_catalogue_is_real_registered_desktop_metadata_and_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);apps=base/'data/applications';apps.mkdir(parents=True)
            marker=base/'accepted';script=base/'accept';script.write_text('#!/bin/sh\nprintf accepted > '+str(marker)+'\n');script.chmod(0o700)
            (apps/'org.projectluma.DirectoryProbe.desktop').write_text('[Desktop Entry]\nType=Application\nName=Actual directory probe\nIcon=application-x-executable\nExec='+str(script)+'\nMimeType=application/x-luma-directory-probe;\n')
            (apps/'org.projectluma.HiddenDirectoryProbe.desktop').write_text('[Desktop Entry]\nType=Application\nName=Hidden directory probe\nNoDisplay=true\nExec=/usr/bin/false\nMimeType=application/x-luma-directory-probe;\n')
            code='''import json,time
from luma_installer.application_directory import application_rows,launch_application
rows=application_rows('');assert any(r[0]=='org.projectluma.DirectoryProbe.desktop' for r in rows)
assert not any(r[0]=='org.projectluma.HiddenDirectoryProbe.desktop' for r in rows)
assert launch_application('org.projectluma.DirectoryProbe.desktop',[])
print(json.dumps(rows))
'''
            env={**os.environ,'XDG_DATA_HOME':str(base/'data'),'XDG_DATA_DIRS':str(base/'empty')}
            result=subprocess.run([sys.executable,'-B','-c',code],env=env,text=True,capture_output=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            import time
            deadline=time.monotonic()+3
            while not marker.exists() and time.monotonic()<deadline:time.sleep(.02)
            self.assertEqual(marker.read_text(),'accepted')
            self.assertTrue(json.loads(result.stdout)[0][0].endswith('.desktop'))


class MainContextAdmission(unittest.TestCase):
    def broker(self):
        b=directory.Broker.__new__(directory.Broker);b.active={};b.last=0
        return b
    def test_invalid_requests_never_authenticate_or_launch(self):
        b=self.broker();inv=mock.Mock()
        with mock.patch('luma_installer.app_data_broker.authenticate',side_effect=AssertionError('invalid request reached auth')):
            b._call(mock.Mock(),':1.1','','','Launch',GLib.Variant('(sas)',('/bin/sh',[])),inv)
        inv.return_dbus_error.assert_called_once();self.assertFalse(b.active)
    def test_four_jobs_and_one_per_sender_are_bounded(self):
        b=self.broker();b.active={':1.'+str(i):Gio.Cancellable() for i in range(4)};inv=mock.Mock()
        b._call(mock.Mock(),':1.8','','','List',GLib.Variant('(s)',('',)),inv)
        inv.return_dbus_error.assert_called_once();self.assertEqual(len(b.active),4)
    def test_actual_dbus_signature_is_bounded_public_rows(self):
        node=Gio.DBusNodeInfo.new_for_xml(directory.XML)
        self.assertEqual(node.interfaces[0].name,directory.BUS)
        row=('org.projectluma.Notes.desktop','Notes','org.projectluma.Notes',False,True,True)
        self.assertEqual(GLib.Variant('(a(sssbbb))',([row],)).unpack(),([row],))


class LaunchPolicy(unittest.TestCase):
    """A sandbox opens what the person's defaults say, signed Luma apps, or what the person chooses."""
    URI = 'file:///run/user/1000/doc/ab12/report.pdf'

    def decide(self, uris=(), caller='org.projectluma.Notes', sibling=False, system_app=False, defaults=None):
        return directory.launch_decision(caller, 'org.example.Host.desktop', list(uris), sibling=sibling,
            system_app=system_app, defaults=defaults if defaults is not None else [None] * len(uris))

    def test_an_arbitrary_host_app_with_documents_needs_the_person(self):
        self.assertEqual(self.decide([self.URI]), 'ask')
        self.assertEqual(self.decide(['https://example.com/x']), 'ask')
        # Default for one document but not the other: still the person's call.
        self.assertEqual(self.decide([self.URI, 'https://example.com/x'],
                                     defaults=['org.example.Host.desktop', 'org.example.Browser.desktop']), 'ask')

    def test_the_default_application_opens_directly(self):
        self.assertEqual(self.decide([self.URI], defaults=['org.example.Host.desktop']), 'launch')
        self.assertEqual(self.decide(['https://example.com/x'], defaults=['org.example.Host.desktop']), 'launch')

    def test_signed_luma_apps_open_directly(self):
        self.assertEqual(self.decide([self.URI], sibling=True), 'launch')
        self.assertEqual(self.decide([], sibling=True), 'launch')
        self.assertEqual(self.decide([], system_app=True), 'launch')
        # A system app gets nothing to open without the person.
        self.assertEqual(self.decide([self.URI], system_app=True), 'ask')

    def test_a_bare_host_launch_is_refused_except_for_filer(self):
        with self.assertRaises(ValueError):
            self.decide([])
        self.assertEqual(self.decide([], caller='org.gnome.Nautilus'), 'launch')
        self.assertEqual(self.decide([self.URI], caller='org.gnome.Nautilus'), 'ask')

    def test_a_sibling_is_the_flatpak_export_not_a_look_alike(self):
        exports = ('/var/lib/flatpak/exports/share/applications',)
        signed = frozenset({'org.projectluma.Photos'})
        export = '/var/lib/flatpak/exports/share/applications/org.projectluma.Photos.desktop'
        self.assertTrue(directory.is_signed_sibling('org.projectluma.Photos.desktop', export,
                                                    'org.projectluma.Photos', signed, exports))
        for filename, flatpak in (('/home/a/.local/share/applications/org.projectluma.Photos.desktop', 'org.projectluma.Photos'),
                                  (export, None), (export, 'org.example.Other'), ('/usr/share/applications/x.desktop', None)):
            self.assertFalse(directory.is_signed_sibling('org.projectluma.Photos.desktop', filename, flatpak, signed, exports))
        self.assertFalse(directory.is_signed_sibling('org.example.Evil.desktop',
            '/var/lib/flatpak/exports/share/applications/org.example.Evil.desktop', 'org.example.Evil', signed, exports))

    def test_a_luma_system_app_is_root_owned_under_usr(self):
        owned = lambda path: True
        self.assertTrue(directory.is_luma_system_app('org.projectluma.NaturalVoices.desktop',
            '/usr/share/applications/org.projectluma.NaturalVoices.desktop', owned))
        self.assertFalse(directory.is_luma_system_app('org.projectluma.NaturalVoices.desktop',
            '/home/a/.local/share/applications/org.projectluma.NaturalVoices.desktop', owned))
        self.assertFalse(directory.is_luma_system_app('org.gnome.Terminal.desktop',
            '/usr/share/applications/org.gnome.Terminal.desktop', owned))
        self.assertFalse(directory.is_luma_system_app('org.projectluma.NaturalVoices.desktop',
            '/usr/share/applications/org.projectluma.NaturalVoices.desktop', lambda path: False))

    def app(self, filename='/usr/share/applications/org.example.Host.desktop', flatpak=None):
        app = mock.Mock(); app.should_show.return_value = True; app.get_filename.return_value = filename
        app.get_string.return_value = flatpak
        return app

    def test_asking_launches_only_what_the_person_chose(self):
        connection = mock.Mock()
        connection.call_sync.return_value = GLib.Variant('(ua{sv})', (0, {'choice': GLib.Variant('s', 'org.example.Chosen')}))
        with mock.patch.object(Gio.DesktopAppInfo, 'new', return_value=self.app()), \
                mock.patch.object(directory, 'default_for', return_value='org.example.Default.desktop'), \
                mock.patch.object(directory, 'validate_uris', side_effect=lambda values, *a, **k: list(values)), \
                mock.patch.object(directory, 'launch_application', return_value=True) as launched:
            self.assertTrue(directory.launch_for(connection, 'org.projectluma.Viewer', 'org.example.Host.desktop', [self.URI]))
        launched.assert_called_once_with('org.example.Chosen.desktop', [self.URI])
        args = connection.call_sync.call_args[0]
        self.assertEqual((args[0], args[2], args[3]), (directory.PORTAL, 'org.freedesktop.impl.portal.AppChooser', 'ChooseApplication'))
        handle, caller, _parent, choices, options = args[4].unpack()
        self.assertEqual((caller, choices, options['last_choice']), ('org.projectluma.Viewer', ['org.example.Host'], 'org.example.Host'))

    def test_a_cancelled_or_missing_chooser_launches_nothing(self):
        for reply in (GLib.Variant('(ua{sv})', (1, {})), GLib.Error('no portal')):
            connection = mock.Mock()
            if isinstance(reply, GLib.Error): connection.call_sync.side_effect = reply
            else: connection.call_sync.return_value = reply
            with mock.patch.object(Gio.DesktopAppInfo, 'new', return_value=self.app()), \
                    mock.patch.object(directory, 'default_for', return_value=None), \
                    mock.patch.object(directory, 'validate_uris', side_effect=lambda values, *a, **k: list(values)), \
                    mock.patch.object(directory, 'launch_application') as launched, self.assertRaises(ValueError):
                directory.launch_for(connection, 'org.projectluma.Viewer', 'org.example.Host.desktop', [self.URI])
            launched.assert_not_called()

    def test_defaults_and_siblings_launch_without_asking(self):
        for app, default, uris in ((self.app(), 'org.example.Host.desktop', [self.URI]),
                                   (self.app('/var/lib/flatpak/exports/share/applications/org.projectluma.Photos.desktop',
                                             'org.projectluma.Photos'), None, [self.URI])):
            identity = os.path.basename(app.get_filename())
            connection = mock.Mock()
            with mock.patch.object(Gio.DesktopAppInfo, 'new', return_value=app), \
                    mock.patch.object(directory, 'default_for', return_value=default), \
                    mock.patch.object(directory, 'validate_uris', side_effect=lambda values, *a, **k: list(values)), \
                    mock.patch.object(directory, 'launch_application', return_value=True) as launched:
                self.assertTrue(directory.launch_for(connection, 'org.projectluma.Camera', identity, uris))
            launched.assert_called_once_with(identity, uris)
            connection.call_sync.assert_not_called()

    def test_default_for_reads_the_persons_choices(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); apps = base / 'data/applications'; apps.mkdir(parents=True)
            for name in ('Reader', 'Other', 'Browser'):
                (apps / f'org.example.{name}.desktop').write_text(
                    f'[Desktop Entry]\nType=Application\nName={name}\nExec=/usr/bin/true %U\n'
                    'MimeType=application/x-luma-policy-probe;x-scheme-handler/https;\n')
            (base / 'config').mkdir()
            (base / 'config/mimeapps.list').write_text('[Default Applications]\n'
                'application/x-luma-policy-probe=org.example.Reader.desktop\nx-scheme-handler/https=org.example.Browser.desktop\n')
            code = (
                'import sys; from gi.repository import Gio\n'
                'from luma_installer.application_directory import default_for\n'
                'print(default_for("https://example.com/x"))\n'
                'print(Gio.AppInfo.get_default_for_type("application/x-luma-policy-probe", False).get_id())\n')
            env = {**os.environ, 'XDG_DATA_HOME': str(base / 'data'), 'XDG_CONFIG_HOME': str(base / 'config'),
                   'XDG_DATA_DIRS': str(base / 'empty'), 'XDG_CONFIG_DIRS': str(base / 'empty')}
            result = subprocess.run([sys.executable, '-B', '-c', code], env=env, text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.split(), ['org.example.Browser.desktop', 'org.example.Reader.desktop'])


if __name__=='__main__':unittest.main()
