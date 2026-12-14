# SPDX-License-Identifier: Apache-2.0
"""When Luma Connect opens "Sync what's on this computer?", and where the answer goes."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from luma_continuity import application
from luma_continuity.connect_view import held_types


class Dialog:
    def __init__(self, **kw): self.heading, self.body, self.responses = kw['heading'], kw['body'], {}
    def add_response(self, key, label): self.responses[key] = label
    def set_response_appearance(self, *_a): pass
    def set_default_response(self, key): self.default = key
    def set_close_response(self, key): self.close = key
    def connect(self, _signal, answered): self.answered = answered
    def present(self, _window): pass


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.said, self.sent, self.refreshed = [], [], []
        window = self.window = SimpleNamespace(paused_dialog=None, paused_offered=None, cloud_busy=set(), closed=False, _say=self.said.append,
                                               is_visible=lambda: True, _refresh_cloud=lambda: self.refreshed.append(1),
                                               cloud_sync=SimpleNamespace(answer=lambda *a: self.sent.append(a)), cloud=self.cloud(),
                                               ov=None, _ov_answer=lambda *a: self.sent.append(a))
        window._ov_held = lambda: [*((window.cloud or {}).get('services') or []), *held_types((window.ov or {}).get('state'))]
        window._ask_paused = lambda secrets=False: application.ConnectWindow._ask_paused(window, secrets)
        self.offer = lambda: application.ConnectWindow._offer_paused(window)
        dialogs = patch.object(application.Adw, 'AlertDialog', Dialog); dialogs.start(); self.addCleanup(dialogs.stop)

    @staticmethod
    def cloud(*ids, account='a', **more):
        return {'account': {'name': 'Alex'}, 'library_question': {'account': account, 'device': 'd'}, 'services': [
            {'id': i, 'held_reason': 'owner-unknown', 'answers': True, 'local_count': 3, **more} for i in ids or ('notes', 'contacts')]}

    def test_opens_once_and_the_answer_is_for_what_was_shown(self):
        self.offer(); dialog = self.window.paused_dialog
        self.assertEqual((dialog.heading[:16], dialog.default, dialog.close), ('Sync what’s on t', 'keep', 'keep'))
        self.assertTrue(dialog.body.endswith('You can change this later in Luma Connect.'))
        self.window.cloud = self.cloud('notes', 'contacts', 'calendar', account='b')     # arrives while it is open
        self.offer(); self.assertIs(self.window.paused_dialog, dialog)
        dialog.answered(dialog, 'sync')
        choice, shown, services, done = self.sent[0]
        self.assertEqual((choice, shown, services), ('adopt', {'account': 'a', 'device': 'd'}, ['contacts', 'notes']))
        self.offer(); self.assertIsNone(self.window.paused_dialog, 'not while the answer is on its way')
        done('What isn’t syncing has changed since you were asked. Nothing was changed.')
        self.assertEqual((len(self.said), len(self.refreshed)), (1, 1))
        self.offer(); self.assertIn('calendars', self.window.paused_dialog.body, 'asked again')

    def test_keep_is_not_asked_again(self):
        self.offer(); dialog = self.window.paused_dialog
        dialog.answered(dialog, dialog.close); self.sent[0][3](None)
        self.assertEqual(self.sent[0][0], 'keep')
        self.window.cloud = self.cloud(answer='keep')
        self.offer(); self.assertIsNone(self.window.paused_dialog)
        self.assertIsNotNone(self.window._ask_paused(), 'but can be opened')

    @staticmethod
    def state(*types, device='d', **more):
        return {'state': {'this_device': device, 'held': {kind: {
            'held': '', 'held_reason': 'owner-unknown', 'answers': True, 'local_count': 3, **more} for kind in types}}}

    def test_what_the_sync_service_holds_is_in_the_same_question(self):
        self.window.ov = self.state('app_data', 'settings')
        self.offer(); dialog = self.window.paused_dialog
        self.assertIn('notes, contacts, apps’ files and settings', dialog.body)
        self.window.ov = self.state('settings', device='another sign-in')
        dialog.answered(dialog, 'sync')
        self.assertEqual([self.sent[0][0], self.sent[0][2], *self.sent[1][:3]],
                         ['adopt', ['contacts', 'notes'], 'adopt', ['app_data', 'settings'], 'd'])
        self.sent[1][3]('Changed.')
        self.assertEqual((self.said, self.window.cloud_busy), ([], {'paused'}), 'waits for both')
        self.sent[0][3](None)
        self.assertEqual((self.said, self.window.cloud_busy, self.refreshed), (['Changed.'], set(), [1]))

    def test_passwords_are_a_question_of_their_own(self):
        self.window.ov = self.state('app_data', 'passwords', 'wifi')
        self.offer(); first = self.window.paused_dialog
        self.assertNotIn('password', first.body + first.heading); self.assertNotIn('Wi-Fi', first.body)
        first.answered(first, 'sync')
        self.assertEqual([sent[-2] if sent[-2] == 'd' else sent[2] for sent in self.sent], [['contacts', 'notes'], 'd'])
        self.assertEqual(self.sent[1][1], ['app_data'], 'and nothing else is given away')
        for sent in self.sent: sent[-1](None)
        self.window.cloud, self.window.ov, self.sent[:] = {**self.window.cloud, 'services': []}, self.state('passwords', 'wifi'), []
        self.offer(); second = self.window.paused_dialog
        self.assertEqual(second.heading, 'Sync passwords and Wi-Fi networks?')
        self.assertIn('they go to Alex’s account, the one signed in now, and to all its devices', second.body)
        self.assertTrue(second.body.endswith('If you keep them here, you can still sync them later.'), 'not the other way round')
        self.assertEqual((second.default, second.close), ('keep', 'keep'))
        second.answered(second, 'sync')
        self.assertEqual([sent[:3] for sent in self.sent], [('adopt', ['passwords', 'wifi'], 'd')])

    def test_every_kind_the_password_question_is_for_is_named(self):
        self.window.cloud = {'account': {}, 'services': []}
        self.window.ov = self.state('passwords', local_count=0)
        self.offer(); self.assertIsNone(self.window.paused_dialog, 'nothing here: not by itself')
        dialog = self.window._ask_paused(True)
        self.assertIn('passwords', dialog.heading); self.assertIn('they go to the account signed in now and', dialog.body)
        dialog.answered(dialog, 'sync'); self.assertEqual(self.sent[0][1], ['passwords'])

    def test_only_what_the_sync_service_holds(self):
        self.window.cloud = {'account': {'name': 'Alex'}, 'services': []}
        self.window.ov = self.state('passwords')
        self.offer(); dialog = self.window.paused_dialog
        dialog.answered(dialog, dialog.close)
        self.assertEqual([a[:3] for a in self.sent], [('keep', ['passwords'], 'd')])
        self.sent[0][3](None)
        self.window.ov = self.state('passwords', answer='keep')
        self.offer(); self.assertIsNone(self.window.paused_dialog)
        self.assertIsNone(self.window._ask_paused(), 'not in the other question')
        self.assertIsNotNone(self.window._ask_paused(True), 'but can be opened')
        self.window.paused_dialog = None
        self.window.ov = self.state('passwords', answers=False)         # a service from before the question
        self.assertIsNone(self.window._ask_paused(True))

    def test_nothing_to_answer(self):
        for cloud in (None, self.cloud(answers=False), self.cloud(held_reason='other-account'), self.cloud(held_reason='checking'),
                      {**self.cloud(), 'library_question': {}}):
            self.window.cloud = cloud
            self.offer(); self.assertIsNone(self.window.paused_dialog)


if __name__ == '__main__':
    unittest.main()
