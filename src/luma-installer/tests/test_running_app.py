# SPDX-License-Identifier: Apache-2.0
"""An open application is asked to close before it is removed, and is never killed."""
import json
import subprocess
import unittest
from unittest import mock

from luma_installer import running_app
from luma_installer.errors import BackendError, InstallerError, plain, tool_message
from luma_installer.progress import Cancelled, Transaction, current
from luma_installer.removal import removal_view

NOTES = {'format': 'flatpak', 'flatpak_id': 'org.projectluma.Notes', 'application_id': 'org.projectluma.Notes', 'name': 'Notes'}
HARBOR = {'format': 'deb', 'application_id': 'com-example.harbor'}


class App:
    """An application, the Shell that sees it, and time."""

    def __init__(self, windows=1, lingers=0.0, keeps_open=False, stubborn=False, knows=True):
        self.windows, self.lingers, self.keeps_open, self.stubborn, self.knows = windows, lingers, keeps_open, stubborn, knows
        self.now, self.closed_at, self.ended, self.asked = 0.0, None, [], 0

    def pids(self, _identity):
        return ([7] if self.windows else []) if self.knows else None

    def quit(self, identity, pids):
        assert pids
        self.asked += 1
        if not self.keeps_open:
            self.windows, self.closed_at = 0, self.now
        return True

    def units(self, _record):
        if self.ended and not self.stubborn:
            return []
        if self.closed_at is not None and self.now - self.closed_at >= self.lingers:
            return []
        return ['app-flatpak-x-1.scope']

    def end(self, units):
        self.ended += units

    def sleep(self, seconds):
        self.now += seconds

    def close(self, record=NOTES, name='Notes'):
        running_app.close(record, name, shell=self, units=self.units, end=self.end, clock=lambda: self.now, sleep=self.sleep)


class Closing(unittest.TestCase):
    def test_an_open_app_is_asked_once_and_waited_for(self):
        app = App(lingers=1)
        app.close()
        self.assertEqual((app.asked, app.ended), (1, []))
        self.assertGreaterEqual(app.now, 1)

    def test_unsaved_work_stops_the_removal(self):
        app = App(keeps_open=True)
        with self.assertRaisesRegex(InstallerError, 'Notes is still open, so it wasn’t uninstalled'):
            app.close()
        self.assertEqual((app.asked, app.ended), (1, []))  # asked, and left alone

    def test_what_stays_without_a_window_ends_as_at_sign_out(self):
        app = App(lingers=1e9)
        app.close()
        self.assertEqual(app.ended, ['app-flatpak-x-1.scope'])
        self.assertGreaterEqual(app.now, running_app.SETTLE)
        app = App(windows=0, stubborn=True)
        with self.assertRaisesRegex(InstallerError, 'running in the background'):
            app.close()
        self.assertEqual(len(app.ended), 1)

    def test_a_service_with_no_window_to_ask_ends_too(self):
        app = App()
        with mock.patch.object(app, 'quit', return_value=False) as quit:
            app.end = lambda units: (app.ended.extend(units), setattr(app, 'windows', 0))
            app.close()
        self.assertEqual((quit.call_count, len(app.ended)), (3, 1))

    def test_without_a_shell_to_ask_the_person_is_told_and_the_app_is_left_alone(self):
        # On a phone (phosh) nothing could close an app that runs in the background.
        app = App(knows=False)
        self.assertEqual(running_app.question(NOTES, 'Notes', shell=app, units=app.units),
                         'Notes is running. Save your work and close it first.')
        app.close()
        self.assertEqual((app.asked, app.ended, app.now), (0, [], 0.0))

    def test_a_shell_that_goes_away_while_the_app_closes_stops_the_removal(self):
        app = App(keeps_open=True)
        app.sleep = lambda _seconds: setattr(app, 'knows', False)
        with self.assertRaisesRegex(InstallerError, 'Notes is still open, so it wasn’t uninstalled. Close it'):
            app.close()
        self.assertEqual(app.ended, [])

    def test_cancel_stops_waiting(self):
        app = App(keeps_open=True)
        transaction = Transaction(title='Removing Notes')
        said = []
        transaction.callback = lambda event: said.append(event.label)
        app.sleep = lambda _seconds: transaction.cancel()
        token = current.set(transaction)
        try:
            with self.assertRaises(Cancelled):
                app.close()
        finally:
            current.reset(token)
        self.assertEqual((set(said), transaction.title), ({'Waiting for Notes to close…'}, 'Removing Notes'))

    def test_a_closed_app_and_a_staged_removal_wait_for_nothing(self):
        app = App(windows=0)
        app.closed_at = 0.0
        app.close()
        self.assertEqual((app.asked, app.now), (0, 0.0))
        App(keeps_open=True).close({'format': 'rpm', 'external_layered': True, 'application_id': 'x'})

    def test_the_words_and_the_scopes(self):
        self.assertEqual(running_app.notice(running_app.OPEN, 'Notes'), 'Notes is open and will close.')
        self.assertEqual(running_app.notice('', 'Notes'), '')
        listed = ('app-flatpak-org.projectluma.Notes-4242.scope loaded active running x\n'
                  'app-flatpak-org.projectluma.Notes.Extra-7.scope loaded active running x\n')
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, listed, ''))
        self.assertEqual(running_app.scopes(NOTES, runner), ['app-flatpak-org.projectluma.Notes-4242.scope'])
        runner.return_value.stdout = 'app-luma-com_example_harbor-9.scope loaded active running\n'
        self.assertEqual(running_app.scopes(HARBOR, runner), ['app-luma-com_example_harbor-9.scope'])
        self.assertEqual(running_app.desktop_id(HARBOR), 'org.projectluma.Installed.com-example.harbor.desktop')

    def test_the_question_says_that_it_will_close(self):
        self.assertEqual(removal_view(NOTES, 'Notes', True, 'Notes is open and will close.').message, 'Notes is open and will close.')
        self.assertEqual(removal_view(NOTES, 'Notes', False, 'Notes is open and will close.').message,
                         'Notes is open and will close. Notes’s settings and data will be deleted and can’t be recovered.')
        self.assertEqual(removal_view(NOTES, 'Notes').message, '')


class Said:
    """What applications tell the session."""

    def __init__(self, holds=(), system=(), messages=(), recorders=()):
        self.holds, self.system_holds = lambda: list(holds), lambda: list(system)
        self.messages, self.recorders = lambda: list(messages), lambda: list(recorders)


class Busy(unittest.TestCase):
    ID = 'org.projectluma.Notes'

    def busy(self, record=NOTES, **said):
        return running_app.busy(record, Said(**said), units=lambda _record: ['app-x-1.scope'], inside=lambda pid, _units: pid == 7)

    def test_the_apps_own_words_are_shown_before_uninstall_is_pressed(self):
        app = App(windows=0)
        ask = lambda **said: running_app.question(NOTES, 'Notes', shell=app, units=app.units, session=Said(**said))
        self.assertEqual(ask(holds=[(self.ID, 'Uploading 3 photos…')]),
                         'Notes is still busy: “Uploading 3 photos”. Uninstalling stops that.')
        self.assertEqual(ask(recorders=[(self.ID, 0)]), 'Notes is recording. Uninstalling stops the recording.')
        self.assertEqual(ask(holds=[(self.ID, '')]), 'Notes is still busy. Uninstalling stops what it’s doing.')
        self.assertEqual(ask(holds=[('org.example.Other', 'Uploading')]), 'Notes is running in the background and will close.')
        app.units = lambda _record: []
        self.assertEqual(ask(holds=[(self.ID, 'Uploading')]), '')

    def test_every_way_an_app_says_so(self):
        self.assertEqual(self.busy(), '')
        self.assertEqual(self.busy(messages=[(self.ID, 'Syncing')]), 'Syncing')
        self.assertEqual(self.busy(messages=[(self.ID, '')]), '')  # listed because it runs, not because it works
        self.assertEqual(self.busy(system=[(7, 'Backing up'), (8, 'Other')]), 'Backing up')
        self.assertEqual(self.busy(recorders=[('', 7)]), running_app.RECORDING)
        self.assertEqual(self.busy(recorders=[('', 8), ('org.example.Other', 0)]), '')

    def test_its_words_stay_one_short_line(self):
        said = self.busy(messages=[(self.ID, 'One\n“two” ' + 'x' * 200)])
        self.assertEqual(len(said), 60)
        self.assertTrue(said.startswith('One two x'))

    def test_streams_and_holds_as_the_services_describe_them(self):
        dump = [{'id': 5, 'info': {'props': {'pipewire.access.portal.app_id': self.ID}}},
                {'id': 6, 'info': {'props': {'application.process.id': '42'}}},
                {'id': 9, 'info': {'state': 'running', 'props': {'media.class': 'Stream/Input/Audio', 'client.id': 5}}},
                {'id': 10, 'info': {'state': 'running', 'props': {'media.class': 'Stream/Input/Audio', 'client.id': 6}}},
                {'id': 11, 'info': {'state': 'idle', 'props': {'media.class': 'Stream/Input/Video', 'client.id': 5}}},
                {'id': 12, 'info': {'state': 'running', 'props': {'media.class': 'Stream/Output/Audio', 'client.id': 5}}}]
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(dump), ''))
        self.assertEqual(running_app.Session(runner).recorders(), [(self.ID, 0), ('', 42)])
        runner.return_value.stdout = ''
        self.assertEqual(running_app.Session(runner).recorders(), [])


class Reasons(unittest.TestCase):
    def said(self, stdout, stderr, action='remove'):
        return plain(BackendError(tool_message(stdout, stderr, 'nothing')), 'Notes', action)

    def test_the_reason_and_not_the_progress(self):
        # What flatpak prints when it fails: the progress goes to stdout, the reason to stderr.
        self.assertEqual(self.said('Uninstalling app/org.x.Notes/x86_64/beta\n',
                                   'error: Error uninstalling: Error removing file /var/x/current: Operation not permitted\n'),
                         'Notes couldn’t be uninstalled because one of its files can’t be changed.')
        self.assertEqual(self.said('Uninstalling app/org.x.Notes/x86_64/beta\n',
                                   'error: Failed to uninstall org.x.Notes: The app is odd\n'),
                         'Notes couldn’t be uninstalled: The app is odd.')
        self.assertEqual(self.said('', "error: Can't remove org.x.Notes, it is needed for: org.x.One, org.x.Two\n"),
                         'Notes couldn’t be uninstalled because it’s still needed by org.x.One, org.x.Two.')
        self.assertEqual(self.said('Uninstalling app/org.x.Notes/x86_64/beta\n',
                                   'error: Flatpak system operation Uninstall not allowed for user\n'),
                         'Notes couldn’t be uninstalled because this account isn’t allowed to, or permission wasn’t given.')
        self.assertEqual(self.said('', 'Error executing command as another user: Request dismissed\n'),
                         'Notes wasn’t uninstalled because the password question was closed.')
        self.assertEqual(self.said('Installing\n', "error: While pulling x: No space left on device\n", 'install'),
                         'Notes couldn’t be installed because this computer is out of space. Free some space and try again.')

    def test_a_tool_that_says_nothing_on_stderr_is_still_quoted(self):
        self.assertEqual(self.said('one\ntwo\n', ''), 'Notes couldn’t be uninstalled: two.')

    def test_valets_own_sentences_stay(self):
        self.assertEqual(plain(InstallerError('Notes is part of Luma and can’t be uninstalled.'), 'Notes', 'remove'),
                         'Notes is part of Luma and can’t be uninstalled.')


if __name__ == '__main__':
    unittest.main()
