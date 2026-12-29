# SPDX-License-Identifier: Apache-2.0
"""ApplicationUpdates1: what the Dock and Filer are told, and one queue with Depot's own updates."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from gi.repository import GLib

from luma_depot import providers
from luma_depot.providers import Permission, Progress, ProviderError, Result
from luma_installer import application_updates as updates, depot_autoupdate, depot_host as host

A, B, C = 'a' * 64, 'b' * 64, 'c' * 64
NOTES, MAPS, OWN = 'org.example.Notes', 'org.example.Maps', 'org.projectluma.Clock'
MORE = (Permission('camera', 'Camera', '', 'high', change='added'),)


def row(name, app_id='', **changes):
    return {'version': '2', 'commit': B, 'installed_commit': A, 'bytes': 5, 'summary': 'Version 2', 'changes': (),
            'app_id': app_id or 'catalog:' + name.rsplit('.', 1)[1].lower(), 'ref': f'app/{name}/x86_64/stable',
            'user': False, 'blocked': False} | changes


class Installer:
    """Depot's installation without Flatpak: updates run when the test says so."""

    def __init__(self, *_):
        self.known, self.newest, self.ran, self.offline = {}, {}, [], False
        self.found_updates = lambda _found: None

    def known_updates(self):
        return self.known

    def latest_update(self, source, _cancel=None):
        if self.offline:
            raise ProviderError('Offline', hint='This computer isn’t online. Connect and try again.')
        return self.newest.get(source, self.known.get(source))

    def update(self, app_id, progress, callback, _cancel, *, expected_commit, expected_installed_commit):
        self.ran.append(SimpleNamespace(app_id=app_id, progress=progress, done=callback, commit=expected_commit))


class Service(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.installation = Path(self.home.name) / 'flatpak'
        self.addCleanup(self.home.cleanup)
        self.installer = Installer()
        now = lambda work, callback, _cancel=None: callback(self.outcome(work))
        for patch in (
                mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.home.name + '/state', 'HOME': self.home.name}),
                mock.patch('luma_installer.system_app_updates.INSTALLATION', self.installation),
                mock.patch('luma_depot.native.NativeCatalogue'),
                mock.patch('luma_depot.native.NativeInstallation', return_value=self.installer),
                mock.patch.object(updates.Gio, 'bus_own_name', return_value=1),
                mock.patch.object(updates.Gio, 'bus_watch_name_on_connection', return_value=1),
                mock.patch.object(updates, 'permitted', side_effect=lambda _bus, sender: sender == ':shell'),
                mock.patch.object(host.GLib, 'timeout_add_seconds', return_value=1),
                mock.patch.object(providers, 'run_async', side_effect=now),
                mock.patch.object(host, 'run_async', side_effect=now)):
            patch.start()
            self.addCleanup(patch.stop)
        self.broker = host.Broker()
        self.bus = self.broker.bus = self.broker.applications.bus = mock.Mock()
        self.front = self.broker.applications
        self.front._applications = lambda: tuple(
            {'id': name + '.desktop', 'source': name, 'removable': name != 'org.gnome.Nautilus'}
            for name in (NOTES, MAPS, OWN, 'org.gnome.Nautilus'))
        for name in (NOTES, MAPS, OWN):
            self.install(name, A)

    @staticmethod
    def outcome(work):
        try:
            return Result(value=work())
        except ProviderError as error:
            return Result(error=error)

    def install(self, name, commit):
        branch = self.installation / 'app' / name / 'x86_64/stable'
        branch.mkdir(parents=True, exist_ok=True)
        (branch / 'active').unlink(missing_ok=True)
        (branch / 'active').symlink_to(commit)

    def call(self, method, *arguments, sender=':shell'):
        invocation = mock.Mock()
        self.front._call(self.bus, sender, '', updates.BUS, method, GLib.Variant('(ss)', arguments), invocation)
        if invocation.return_dbus_error.called:
            return invocation.return_dbus_error.call_args.args
        return invocation.return_value.call_args.args[0].unpack()[0]

    def shown(self, name=NOTES):
        return self.call('List', '', '').get(name + '.desktop', {})

    def changes(self):
        """How often Changed was told since the last question."""
        while GLib.MainContext.default().iteration(False):
            pass
        told = [call for call in self.bus.emit_signal.call_args_list if call.args[3] == 'Changed']
        self.bus.emit_signal.reset_mock()
        return len(told)

    # ── List ──

    def test_only_what_there_is_to_say(self):
        self.installer.known = {NOTES: row(NOTES)}
        self.assertEqual(self.call('List', '', ''), {
            NOTES + '.desktop': {'state': 'available', 'depot': 'catalog:notes', 'removable': True},
            MAPS + '.desktop': {'removable': True}, OWN + '.desktop': {'removable': True}})

    def test_an_update_made_elsewhere_ends_the_mark_without_a_check(self):
        self.installer.known = {NOTES: row(NOTES)}
        self.install(NOTES, B)
        self.assertNotIn('state', self.shown())
        self.assertEqual(self.call('Update', NOTES + '.desktop', ''), 'current')
        self.assertEqual((self.changes(), self.installer.ran), (1, []))

    def test_what_was_taken_back_or_waits_for_luma_is_not_offered(self):
        self.installer.known = {NOTES: row(NOTES), MAPS: row(MAPS, blocked=True)}
        with mock.patch('luma_installer.depot_app_history.holds', side_effect=lambda _history, app, *_: app == 'catalog:notes'):
            self.assertNotIn('state', self.shown())
            self.assertNotIn('state', self.shown(MAPS))

    def test_strangers_learn_and_start_nothing(self):
        self.installer.known = {NOTES: row(NOTES)}
        for method, arguments in (('List', ('', '')), ('Update', (NOTES + '.desktop', ''))):
            self.assertEqual(self.call(method, *arguments, sender=':stranger')[0], updates.BUS + '.Refused')
        self.assertFalse(self.broker.jobs)
        self.changes()
        self.front.changed()
        while GLib.MainContext.default().iteration(False):
            pass
        self.assertIsNone(self.bus.emit_signal.call_args.args[4])  # the signal names no application

    # ── Update ──

    def test_from_the_mark_to_the_ring_and_away(self):
        self.installer.known = {NOTES: row(NOTES)}
        self.assertEqual(self.call('Update', NOTES + '.desktop', ''), 'started')
        self.assertEqual(self.shown()['state'], 'updating')
        self.assertEqual(self.call('Update', NOTES + '.desktop', ''), 'running')
        self.changes()
        job, = self.installer.ran
        job.progress(Progress('catalog:notes', .4, 2, 5, 'Updating'))
        self.assertEqual(self.shown()['progress'], .4)
        self.install(NOTES, B)
        job.done(Result())
        self.assertNotIn('state', self.shown())
        self.assertEqual(self.changes(), 1)

    def test_a_luma_app_outside_the_catalogue_updates_too(self):
        self.installer.known = {OWN: row(OWN, 'luma:' + OWN)}
        self.assertEqual(self.shown(OWN)['state'], 'available')
        self.assertEqual(self.call('Update', OWN + '.desktop', ''), 'started')
        self.assertEqual(self.installer.ran[0].app_id, 'luma:' + OWN)

    def test_two_apps_and_depot_share_one_queue(self):
        self.installer.known = {NOTES: row(NOTES), MAPS: row(MAPS)}
        depot = mock.Mock()
        self.broker.submit((':depot', '1'), 'Update', {'app_id': 'catalog:notes'},
                           lambda done, progress, cancel: self.installer.update('catalog:notes', progress, done, cancel,
                                                                                expected_commit=B, expected_installed_commit=A), depot)
        self.assertEqual(self.shown()['state'], 'updating')      # Depot's own update shows in the Dock
        self.assertEqual(self.call('Update', NOTES + '.desktop', ''), 'running')
        self.assertEqual(self.call('Update', MAPS + '.desktop', ''), 'queued')
        self.assertEqual(self.shown(MAPS)['state'], 'queued')
        self.assertEqual(len(self.installer.ran), 1)
        self.installer.ran[0].done(Result())
        depot.assert_called_once()
        self.assertEqual([job.app_id for job in self.installer.ran], ['catalog:notes', 'catalog:maps'])
        self.assertEqual(self.shown(MAPS)['state'], 'updating')

    def test_depot_asking_for_the_same_update_is_answered_and_not_refused(self):
        done = mock.Mock()
        self.installer.installed = lambda callback, _cancel, force: callback(Result(value=(
            providers.InstalledApp('catalog:notes', '2', 1, commit=B),)))
        self.broker._dispatch(':depot', 'Update', {'app_id': 'catalog:notes', 'commit': B, 'baseline': A, 'approve': False},
                              done, None, mock.Mock(is_cancelled=lambda: False))
        self.assertTrue(done.call_args.args[0].ok)
        self.assertFalse(self.installer.ran)

    def test_an_update_that_asks_for_more_opens_depot_and_is_never_approved(self):
        self.installer.known = {NOTES: row(NOTES, changes=MORE)}
        self.assertEqual(self.shown()['state'], 'held')
        self.assertEqual(self.call('Update', NOTES + '.desktop', 'token-1'), 'review')
        opened = self.bus.call.call_args.args
        self.assertEqual((opened[0], opened[3]), ('org.projectluma.Depot', 'ActivateAction'))
        self.assertEqual(opened[4].unpack(), ('show-view', ['updates'],
                                              {'activation-token': 'token-1', 'desktop-startup-id': 'token-1'}))
        self.assertEqual((self.installer.ran, depot_autoupdate.load()['approved']), ([], []))

    def test_what_is_newest_decides_and_not_the_row_in_the_menu(self):
        self.installer.known = {NOTES: row(NOTES)}
        self.installer.newest = {NOTES: row(NOTES, commit=C, changes=MORE)}
        self.assertEqual(self.call('Update', NOTES + '.desktop', ''), 'started')
        self.assertEqual((self.installer.ran, self.bus.call.call_args.args[3]), ([], 'ActivateAction'))
        self.installer.newest = {NOTES: row(NOTES, commit=C)}
        self.call('Update', NOTES + '.desktop', '')
        self.assertEqual(self.installer.ran[0].commit, C)

    def test_a_failure_says_why_until_the_next_try(self):
        self.installer.known, self.installer.offline = {NOTES: row(NOTES)}, True
        self.call('Update', NOTES + '.desktop', '')
        self.assertEqual(self.shown(), {'state': 'failed', 'depot': 'catalog:notes', 'removable': True,
                                        'message': 'This computer isn’t online. Connect and try again.'})
        self.assertEqual(self.changes(), 1)
        self.installer.offline = False
        self.assertEqual(self.call('Update', NOTES + '.desktop', ''), 'started')
        self.assertEqual(self.shown()['state'], 'updating')

    # ── memory ──

    def test_the_last_check_outlives_the_service(self):
        found = {NOTES: row(NOTES, changes=MORE)}
        updates.remember(found)
        self.assertEqual(updates.recall(), found)
        path = updates.memory_path()
        for broken in ('', '[]', '{"org.example.Notes": {"commit": "x"}}', '{"a": 1}'):
            path.write_text(broken)
            self.assertEqual(updates.recall(), {})

    def test_a_check_that_found_the_same_tells_nobody(self):
        self.front._found({NOTES: row(NOTES)})
        self.assertEqual(self.changes(), 1)
        self.front._found({NOTES: row(NOTES)})
        self.assertEqual(self.changes(), 0)
        self.front._found({})
        self.assertEqual(self.changes(), 1)


class Callers(unittest.TestCase):
    def permitted(self, *, uid=None, sandbox='', namespace='mnt:[1]', flatpak=False):
        bus = mock.Mock()
        bus.call_sync.side_effect = lambda _n, _p, _i, method, *_: mock.Mock(
            unpack=lambda: (os.getuid() if uid is None else uid,) if method.endswith('User') else (7,))
        with (mock.patch.object(updates.Path, 'exists', return_value=flatpak),
              mock.patch.object(updates.os, 'readlink', side_effect=lambda path: 'mnt:[1]' if 'self' in path else namespace),
              mock.patch('luma_installer.app_data_broker.authenticate', return_value=sandbox)):
            return updates.permitted(bus, ':1.5')

    def test_the_session_filer_and_depot_may_ask(self):
        self.assertTrue(self.permitted())
        self.assertTrue(self.permitted(flatpak=True, namespace='mnt:[2]', sandbox='org.gnome.Nautilus'))
        self.assertTrue(self.permitted(flatpak=True, namespace='mnt:[2]', sandbox='org.projectluma.Depot'))

    def test_every_other_sandbox_and_user_may_not(self):
        self.assertFalse(self.permitted(uid=os.getuid() + 1))
        self.assertFalse(self.permitted(flatpak=True, namespace='mnt:[2]', sandbox='org.example.App'))
        self.assertFalse(self.permitted(namespace='mnt:[2]', sandbox='org.example.Capsule'))


if __name__ == '__main__':
    unittest.main()
