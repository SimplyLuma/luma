# SPDX-License-Identifier: Apache-2.0
"""When Luma Connect opens "Sync what's on this computer?", and where the answer goes."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from luma_continuity import application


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
                                               cloud_sync=SimpleNamespace(answer=lambda *a: self.sent.append(a)), cloud=self.cloud())
        window._ask_paused = lambda: application.ConnectWindow._ask_paused(window)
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

    def test_nothing_to_answer(self):
        for cloud in (None, self.cloud(answers=False), self.cloud(held_reason='other-account'), self.cloud(held_reason='checking'),
                      {**self.cloud(), 'library_question': {}}):
            self.window.cloud = cloud
            self.offer(); self.assertIsNone(self.window.paused_dialog)


if __name__ == '__main__':
    unittest.main()
