# SPDX-License-Identifier: Apache-2.0
"""Letters typed while the account is still asked for a page's live document arrive in the page, its document and
what is saved. (The page was read-only until the answer, up to 2.5 s: the first letters after opening it were lost.)"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gio, GLib

import notes_reopen_keeps_content_runtime as reopen
from prairie_apps import notes_crdt, notes_live
from prairie_apps.connect_notes import local_etag
from prairie_apps.notes import NotesApplication
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_lumaui import NotesLumaWindow

pump = reopen.pump
TEXT = 'First line.\nSecond line.\n'


class SlowChannel(reopen.FakeChannel):
    """The account answers a Join only when the test says so."""
    waiting = []

    def call(self, method, values, reply, done=None, timeout=15000):
        if method != 'Join':
            return super().call(method, values, reply, done, timeout)
        answers = []
        super().call(method, values, reply, lambda answer, error: answers.append(answer), timeout)
        SlowChannel.waiting.append(lambda: done(answers[0], None))


class TypingWhileJoining(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.TypingWhileJoining')
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        reopen.ACCOUNT.docs.clear()
        SlowChannel.waiting.clear()
        for patch in (mock.patch.dict(os.environ, {'LUMA_NOTES_DATA_DIR': temporary.name, 'LUMA_NOTES_LIVE': '1'}),
                      mock.patch.object(notes_live, 'Channel', SlowChannel)):
            patch.start()
            self.addCleanup(patch.stop)
        self.store = NotesStore(Path(temporary.name) / 'notes.sqlite3')
        self.note = self.store.create_note(title='Join')
        self.store.update_note(self.note.id, title='Join', body=TEXT, runs=())
        self.w = NotesLumaWindow(self.app)
        self.addCleanup(self.w.destroy)
        self.w.present()
        pump(.5)

    def open_and_type(self, letters='abc', at=0, late=True):
        self.w._open_note(self.store.get_note(self.note.id))
        pump(.2)
        if late:        # the host said only now whose these notes are: after the window's own refresh of the page
            SlowChannel.waiting.clear()
            self.w.live.open(self.w.current)
            pump(.05)
        del SlowChannel.waiting[:-1]
        self.assertEqual(len(SlowChannel.waiting), 1, 'the account was not asked')
        buffer = self.w.buffer
        buffer.place_cursor(buffer.get_iter_at_offset(at))
        for letter in letters:           # as a key or the on-screen keyboard puts it in: refused while read-only
            buffer.insert_interactive_at_cursor(letter, len(letter), self.w.editor.get_editable())

    def answer(self):
        SlowChannel.waiting.pop()()
        pump(.4)

    def everywhere(self):
        """The page on screen, in its document, and saved."""
        live = self.w.live.active()
        self.assertIsNotNone(live, 'the page is not live')
        live.flush()
        self.w._flush_save()
        shown, document = self.w._page_state()[1], live.doc.materialize()[1]
        saved = self.store.get_note(self.note.id).body
        self.assertEqual(document, shown)
        self.assertEqual(saved, shown)
        return shown

    def test_a_page_no_device_shared_yet(self):
        self.open_and_type()
        self.answer()
        self.assertEqual(self.everywhere(), 'abc' + TEXT)

    def test_a_page_saved_while_the_account_was_asked(self):
        self.open_and_type()
        self.w._flush_save()
        self.answer()
        self.assertEqual(self.everywhere(), 'abc' + TEXT)

    def test_a_page_the_account_has_the_same(self):
        doc = notes_crdt.PageDoc.genesis(self.note.id, 'Join', TEXT, ())
        reopen.ACCOUNT.docs[self.note.id] = doc.state()
        self.open_and_type()
        self.answer()
        self.assertEqual(self.everywhere(), 'abc' + TEXT)

    def test_a_page_another_device_changed_meanwhile(self):
        doc = notes_crdt.PageDoc.genesis(self.note.id, 'Join', TEXT, ())
        doc.record_version(local_etag(self.store.get_note(self.note.id)), 'other-device')
        doc.set_content('Join', 'From elsewhere.\n' + TEXT + 'Last line.\n', ())
        reopen.ACCOUNT.docs[self.note.id] = doc.state()
        self.open_and_type('abc', at=len('First line.\n'))
        self.answer()
        self.assertEqual(self.everywhere(), 'From elsewhere.\nFirst line.\nabcSecond line.\nLast line.\n')
        buffer = self.w.buffer
        buffer.insert_interactive_at_cursor('d', 1, True)
        self.assertIn('\nabcdSecond', self.everywhere(), 'the next letter went elsewhere')

    def test_the_same_when_the_account_is_asked_at_once(self):
        doc = notes_crdt.PageDoc.genesis(self.note.id, 'Join', TEXT, ())
        doc.record_version(local_etag(self.store.get_note(self.note.id)), 'other-device')
        doc.set_content('Join', TEXT + 'Last line.\n', ())
        reopen.ACCOUNT.docs[self.note.id] = doc.state()
        self.open_and_type(late=False)
        self.answer()
        self.assertEqual(self.everywhere(), 'abc' + TEXT + 'Last line.\n')

    def test_no_answer_in_time(self):
        with mock.patch.object(notes_live, 'JOIN_WAIT_MS', 300):
            self.open_and_type()
            pump(.6)
        self.answer()
        self.w._flush_save()
        self.assertEqual(self.store.get_note(self.note.id).body, 'abc' + TEXT)


if __name__ == '__main__':
    unittest.main()
