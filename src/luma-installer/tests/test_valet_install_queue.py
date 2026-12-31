# SPDX-License-Identifier: Apache-2.0
"""Several files dropped on Applications: Valet's own window, one file after the other."""
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

DISPLAY = bool(os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and Gtk.init_check()

if DISPLAY:
    gi.require_version('Adw', '1')
    from gi.repository import Adw
    from luma_installer.errors import InstallerError
    from luma_installer.installer import InstallerWindow
    from luma_installer.model import PackageReport
    from luma_installer.progress import Cancelled, current


def report(path):
    if path.stem == 'broken':
        raise InstallerError('This is not a valid Debian package.')
    if path.suffix == '.exe':
        raise InstallerError('This program is for ARM computers. This one has an Intel or AMD processor. Look elsewhere.')
    return PackageReport(path=path, kind='appimage' if path.suffix == '.appimage' else 'deb',
                         title=path.stem.title(), summary='Synthetic', byte_size=1000, sha256=path.stem)


@unittest.skipUnless(DISPLAY, 'needs a display')
class InstallQueue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(application_id='org.projectluma.ValetQueueTest')
        cls.app.register(None)

    def setUp(self):
        self.installed = []
        self.cancel = set()
        for target, value in (('iter_records', lambda: []), ('inspect_package', report),
                              ('architecture_is_compatible', lambda _report: True)):
            self.start(patch('luma_installer.installer.' + target, value))
        self.start(patch('luma_installer.installer.workflow.install', self.install))
        self.start(patch('luma_installer.installer.ChooserWindow', side_effect=AssertionError('left the queue')))
        self.start(patch.object(InstallerWindow, 'NEW_FILE_SECONDS', 0))
        self.opened = self.start(patch.object(InstallerWindow, 'open_record'))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def install(self, package):
        if package.title in self.cancel:
            self.assertTrue(current.get().cancelled.wait(3))
            raise Cancelled('Stopped')
        self.installed.append(package.title)
        return {'application_id': package.sha256, 'name': package.title}

    def window(self, *names):
        window = InstallerWindow(self.app, install=[Path('/tmp') / name for name in names])
        window.closed = False
        close = window.close
        window.close = lambda: (setattr(window, 'closed', True), close())
        self.addCleanup(window.destroy)
        self.settle(lambda: not window.inspecting)
        return window

    def settle(self, check):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            if check():
                return
            time.sleep(.01)
        self.fail('Valet did not get there')

    def state(self, window):
        card = window.card
        return (card.name.get_label(), card.subtitle.split(' · ')[0],
                card.primary_label.get_label(), card.secondary.get_label() if card.secondary.get_visible() else None)

    def test_each_is_shown_and_confirmed_in_one_window(self):
        window = self.window('alder.deb', 'birch.deb')
        self.assertEqual(self.state(window), ('Alder', '1 of 2', 'Install', 'Skip'))
        self.assertEqual(window.get_title(), '1 of 2 · Install · Alder')
        self.assertEqual(self.installed, [])  # nothing without the person's yes
        window.primary_clicked()
        self.settle(lambda: window.done)
        self.assertEqual(self.installed, ['Alder'])
        self.assertEqual(self.state(window)[2:], ('Next', None))
        window.primary_clicked()
        self.settle(lambda: not window.inspecting)
        self.assertEqual(self.state(window), ('Birch', '2 of 2', 'Install', 'Cancel'))
        self.assertFalse(window.card.stamp.get_visible())
        self.assertEqual(self.installed, ['Alder'])
        window.primary_clicked()
        self.settle(lambda: window.done)
        self.assertEqual(self.state(window)[2:], ('Open', 'Done'))
        window.secondary_clicked()
        self.assertTrue(window.closed)

    def test_skipping_and_a_file_that_cannot_be_read_go_on(self):
        window = self.window('alder.deb', 'broken.deb', 'cedar.deb')
        window.secondary_clicked()
        self.settle(lambda: not window.inspecting)
        self.assertEqual(self.state(window)[0], 'Cannot read application')
        self.assertFalse(window.card.primary.get_sensitive())
        window.secondary_clicked()
        self.settle(lambda: not window.inspecting)
        self.assertEqual(self.state(window), ('Cedar', '3 of 3', 'Install', 'Cancel'))
        self.assertTrue(window.card.primary.get_sensitive())
        self.assertFalse(window.card.phase_label.has_css_class('error'))
        window.secondary_clicked()
        self.assertTrue(window.closed)
        self.assertEqual(self.installed, [])

    def test_a_windows_program_that_cannot_run_says_why_and_only_closes(self):
        window = self.window('tool.exe')
        self.assertEqual(self.state(window), ('This program is for ARM computers', 'tool.exe', 'Close', None))
        self.assertEqual(window.card.phase_label.get_label(), 'This one has an Intel or AMD processor. Look elsewhere.')
        self.assertFalse(window.card.phase_label.has_css_class('error'))
        self.assertFalse(window.card.advanced.get_visible())
        window.primary_clicked()
        self.assertTrue(window.closed)

    def test_one_that_cannot_run_among_others_leads_to_the_next(self):
        window = self.window('tool.exe', 'birch.deb')
        self.assertEqual(self.state(window), ('This program is for ARM computers', '1 of 2', 'Next', None))
        window.primary_clicked()
        self.settle(lambda: not window.inspecting)
        self.assertEqual(self.state(window), ('Birch', '2 of 2', 'Install', 'Cancel'))
        self.assertTrue(window.card.advanced.get_visible())

    def test_a_second_click_does_not_answer_for_the_next_file(self):
        window = self.window('alder.deb', 'birch.deb', 'cedar.deb')
        with patch.object(InstallerWindow, 'NEW_FILE_SECONDS', 60):
            window.secondary_clicked()
            self.settle(lambda: not window.inspecting)
            window.primary_clicked()
            window.secondary_clicked()
            self.assertEqual(self.state(window)[:2], ('Birch', '2 of 3'))
            self.assertFalse(window.busy)
        self.assertEqual(self.installed, [])

    def test_stopping_an_installation_goes_on_to_the_next(self):
        self.cancel.add('Alder')
        window = self.window('alder.deb', 'birch.deb')
        window.primary_clicked()
        self.settle(lambda: window.card.secondary.get_visible() and window.busy)
        window.secondary_clicked()
        self.settle(lambda: window.report is not None and window.report.title == 'Birch')
        self.assertEqual(self.installed, [])

    def test_closing_during_an_installation_ends_the_queue(self):
        self.cancel.add('Alder')
        window = self.window('alder.deb', 'birch.deb')
        window.primary_clicked()
        self.settle(lambda: window.busy)
        self.assertTrue(window.close_requested())
        self.settle(lambda: not window.busy)
        self.assertEqual((window.report.title, window.more_to_install), ('Alder', False))

    def test_an_appimage_is_installed_after_a_yes_and_never_started(self):
        window = self.window('tool.appimage')
        self.assertEqual(self.state(window)[:3], ('Tool', 'Synthetic', 'Install'))
        self.assertEqual(self.installed, [])
        window.primary_clicked()
        self.settle(lambda: window.done)
        self.assertEqual(self.installed, ['Tool'])
        self.opened.assert_not_called()


if __name__ == '__main__':
    unittest.main()
