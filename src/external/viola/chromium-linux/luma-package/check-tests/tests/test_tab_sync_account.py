"""Tabs belong to the Luma account they were synced with (tab_sync.py)."""
import base64
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock


class Variant:
    def __init__(self, _signature, value):
        self.value = value


GLib = types.SimpleNamespace(Variant=Variant, SOURCE_REMOVE=False, Error=Exception, source_remove=lambda _source: None,
                             timeout_add=lambda _ms, _work, *_a: 1, timeout_add_seconds=lambda s, work, *_a: work() or 1 if s == tab_sync.TELL_S else 1,
                             idle_add=lambda work, *_a: work())
repository = types.ModuleType('gi.repository')
repository.GLib, repository.Gio = GLib, types.SimpleNamespace()
# Only for this file: the other tests of the same run need the real GLib.
STANDINS = {'gi': sys.modules.get('gi') or types.ModuleType('gi'), 'gi.repository': repository}


class Dialog:
    shown = []

    def __init__(self, heading, body):
        self.shown.append(self)

    def add_response(self, *_a): pass
    set_default_response = set_close_response = present = add_response

    def connect(self, _signal, responded):
        self.responded = responded

    def close(self):
        self.responded(self, 'keep')


repository.Adw = types.SimpleNamespace(AlertDialog=Dialog)
WINDOWS = types.SimpleNamespace(active_window=lambda: 'window', contexts={})

with mock.patch.dict(sys.modules, STANDINS):
    sys.modules.pop('tab_sync', None)
    import tab_sync


def entry(key):
    clock = [int(time.time() * 1000), 0, 'x']
    return {'alive': [True, clock], 'url': [f'https://{key}.example/', clock]}


class Service:
    """luma-coeditd as tab_sync sees it: one document for each account."""

    def __init__(self):
        self.account, self.stored, self.sent, self.members, self.reached = 'mark-a', {}, [], 0, True

    def call(self, method, parameters, answered, failed=None):
        account = self.account
        if method == 'Join':
            self.members += 1
            state = self.stored.get(account)
            state = state if self.reached else None
            answered({'channel': 'available', 'peers': [], 'state': base64.urlsafe_b64encode(state).decode() if state else '',
                      'room': account, 'device': 'device-' + account, 'fetched': self.reached})
        elif method == 'Leave':
            self.members -= 1
        elif method == 'Commit':
            self.stored[account] = parameters.value[1]
            answered({'saved': True})
        elif method == 'Send':
            self.sent.append((account, parameters.value[1]))


class AccountTest(unittest.TestCase):
    def setUp(self):
        standins = mock.patch.dict(sys.modules, STANDINS)
        standins.start()
        self.addCleanup(standins.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile, self.service = Path(folder.name), Service()
        Dialog.shown.clear()

    def browser(self):
        sync = tab_sync.TabSync(self.profile, WINDOWS)
        sync._call = self.service.call
        sync._join()
        return sync

    def open_tab(self, sync, key):
        sync.model.state['t'][key] = entry(key)
        sync.uncommitted.add(('t', key))
        sync.durable_dirty = True
        sync._commit()
        sync._save()

    def quit(self, sync):
        sync._save()

    def switch(self, sync, account):
        """luma-coeditd ends the rooms; the browser hears it at its next call and joins again."""
        self.service.account = account
        sync.joined = False
        sync._join()

    def names(self, account):
        data = self.service.stored.get(account)
        return set(tab_sync.unpack(data)['t']) if data else set()

    def test_after_a_browser_restart_the_other_account_gets_nothing(self):
        first = self.browser()
        self.open_tab(first, 'alpha')
        self.quit(first)
        self.service.account = 'mark-b'
        second = self.browser()
        self.assertFalse(second.joined)
        self.assertEqual(self.service.members, 1)       # the first browser's; the second left again
        self.open_tab(second, 'beta')
        second._send()
        self.assertEqual(self.names('mark-b'), set())
        self.assertEqual([account for account, _data in self.service.sent if account == 'mark-b'], [])
        self.quit(second)
        self.service.account = 'mark-a'
        third = self.browser()
        third._commit()
        self.assertEqual(self.names('mark-a'), {'alpha', 'beta'})

    def test_switched_while_the_browser_runs(self):
        sync = self.browser()
        self.open_tab(sync, 'alpha')
        other = tab_sync.Model('other')
        other.state['t']['theirs'] = entry('theirs')
        self.service.stored['mark-b'] = before = tab_sync.pack(other.snapshot())
        self.switch(sync, 'mark-b')
        self.assertTrue(sync.held)
        sync._message(None, None, None, None, 'Message', types.SimpleNamespace(unpack=lambda: ('tabs', before, 'x')))
        sync._message(None, None, None, None, 'Channel', types.SimpleNamespace(unpack=lambda: (json.dumps({'state': 'available'}),)))
        self.open_tab(sync, 'beta')
        self.assertNotIn('theirs', sync.model.state['t'])
        self.assertEqual(self.service.stored['mark-b'], before)
        self.switch(sync, 'mark-a')
        self.assertTrue(sync.joined)
        self.assertFalse(sync.held)

    def before_the_fix(self):
        """A profile whose tabs are with mark-a, saved by a browser that kept no account."""
        sync = self.browser()
        self.open_tab(sync, 'alpha')
        self.quit(sync)
        saved = json.loads(sync.path.read_text())
        del saved['account'], saved['told']
        sync.path.write_text(json.dumps(saved))

    def test_a_profile_from_before_goes_on_with_its_account(self):
        self.before_the_fix()
        sync = self.browser()
        self.assertTrue(sync.joined)
        self.assertEqual(sync.account, 'mark-a')

    def test_a_profile_from_before_gives_another_account_nothing(self):
        self.before_the_fix()
        self.service.account = 'mark-b'
        sync = self.browser()
        self.assertFalse(sync.joined)
        self.open_tab(sync, 'beta')
        self.assertEqual(self.names('mark-b'), set())
        self.quit(sync)
        self.service.account = 'mark-a'
        again = self.browser()
        again._commit()
        self.assertEqual(self.names('mark-a'), {'alpha', 'beta'})

    def test_a_profile_from_before_waits_while_the_hub_is_away(self):
        self.before_the_fix()
        self.service.account, self.service.reached = 'mark-b', False
        sync = self.browser()
        self.assertFalse(sync.joined or sync.held)
        self.assertEqual(Dialog.shown, [])
        self.service.reached = True
        sync._join()
        self.assertTrue(sync.held)

    def test_a_browser_that_never_synced_takes_the_first_account(self):
        sync = self.browser()
        self.assertTrue(sync.joined)
        self.assertEqual(sync.account, 'mark-a')

    def test_the_person_is_told_once_for_each_sign_in(self):
        self.before_the_fix()
        self.service.account = 'mark-b'
        sync = self.browser()
        sync._tell()
        self.assertEqual(len(Dialog.shown), 1)
        Dialog.shown[0].close()
        sync._join()
        self.quit(sync)
        self.browser()
        self.assertEqual(len(Dialog.shown), 1)

    def test_the_person_gives_the_tabs_to_this_account(self):
        self.before_the_fix()
        before = self.service.stored['mark-a']
        self.service.account = 'mark-b'
        sync = self.browser()
        Dialog.shown[0].responded(None, 'take')
        self.assertTrue(sync.joined)
        self.assertEqual(sync.model.state['t'], {})     # the open tabs come with the next look at the browser
        self.open_tab(sync, 'beta')
        self.assertEqual(self.names('mark-b'), {'beta'})
        self.assertEqual(self.service.stored['mark-a'], before)
        self.quit(sync)
        self.assertTrue(self.browser().joined)

    def test_the_first_account_comes_back_while_the_question_is_open(self):
        self.before_the_fix()
        self.service.account = 'mark-b'
        sync = self.browser()
        self.service.account = 'mark-a'
        sync._join()
        self.assertTrue(sync.joined)
        self.assertIsNone(sync.dialog)
        self.assertIn('alpha', sync.model.state['t'])


if __name__ == '__main__':
    unittest.main()
