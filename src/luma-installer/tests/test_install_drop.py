# SPDX-License-Identifier: Apache-2.0
"""Files dropped on Applications: the bus method checks all of them, and Valet starts once."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gi.repository import GLib
from luma_installer import appimage_run, service


class InstallDrop(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.root = Path(self.home.name)

    def file(self, name):
        path = self.root / name
        path.write_bytes(b'not executed')
        return path

    def ask(self, method, value, launch_error=None):
        invocation = Mock()
        with patch.object(service.subprocess, 'Popen', side_effect=launch_error) as launch:
            service.Service().on_method_call(None, None, None, None, method, value, invocation)
        return invocation, launch

    def ask_files(self, uris, **more):
        return self.ask('RequestInstallFiles', GLib.Variant('(as)', (uris,)), **more)

    def test_the_interface_offers_both_methods(self):
        for method in ('RequestInstall', 'RequestInstallFiles'):
            self.assertIn(f'<method name="{method}">', service.INTERFACE_XML)

    def test_several_files_start_one_valet_in_the_order_dropped(self):
        paths = [self.file(name) for name in ('one ; $(no).deb', 'two.APK', 'three.flatpakref')]
        invocation, launch = self.ask_files([path.as_uri() for path in [*paths, paths[0]]])
        launch.assert_called_once_with(['/usr/bin/luma-install', '--install', *map(str, paths)],
                                       start_new_session=True, close_fds=True)
        invocation.return_value.assert_called_once_with(None)
        invocation.return_dbus_error.assert_not_called()

    def test_one_file_of_an_older_filer_is_asked_about_the_same_way(self):
        path = self.file('one.rpm')
        invocation, launch = self.ask('RequestInstall', GLib.Variant('(s)', (path.as_uri(),)))
        self.assertEqual(launch.call_args.args[0], ['/usr/bin/luma-install', '--install', str(path)])
        invocation.return_value.assert_called_once_with(None)

    def test_one_wrong_file_and_none_is_started(self):
        good = self.file('good.deb')
        link = self.root / 'link.deb'
        link.symlink_to(good)
        photo = self.file('photo.jpg')
        for wrong in (link.as_uri(), photo.as_uri(), (self.root / 'gone.deb').as_uri(),
                      'sftp://example.invalid/far.deb', 'https://example.invalid/far.deb'):
            with self.subTest(wrong=wrong):
                invocation, launch = self.ask_files([good.as_uri(), wrong])
                launch.assert_not_called()
                invocation.return_value.assert_not_called()
                invocation.return_dbus_error.assert_called_once()

    def test_the_number_is_limited(self):
        uris = [self.file(f'{n}.deb').as_uri() for n in range(service.MAX_INSTALL_FILES + 1)]
        for wrong in ([], uris):
            invocation, launch = self.ask_files(wrong)
            launch.assert_not_called()
            invocation.return_dbus_error.assert_called_once()
        _invocation, launch = self.ask_files(uris[:-1])
        self.assertEqual(len(launch.call_args.args[0]), 2 + service.MAX_INSTALL_FILES)

    def test_a_valet_that_does_not_start_is_reported(self):
        invocation, _launch = self.ask_files([self.file('one.deb').as_uri()], launch_error=OSError('cannot start'))
        invocation.return_value.assert_not_called()
        invocation.return_dbus_error.assert_called_once()

    def test_a_dropped_appimage_is_asked_about_and_not_run(self):
        path = self.file('tool.AppImage')
        with patch.object(appimage_run, 'run', return_value=0) as run:
            self.assertIsNone(appimage_run.main_for_open(['--install', str(path)]))
            run.assert_not_called()
            appimage_run.main_for_open([str(path)])
            run.assert_called_once_with(path)


if __name__ == '__main__':
    unittest.main()
