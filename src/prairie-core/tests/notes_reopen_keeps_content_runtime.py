# SPDX-License-Identifier: Apache-2.0
"""Opening a note never empties it (a real Notes window, a real library).

The fixture is a generated Canvas note (tests/fixtures/notes-canvas-pages, written by
generate_notes_canvas_pages.py): two pictures of one page, the block places after them, handwriting, a title
and no typed text; note_crdt.bin is its live document as a build kept it that dropped the fields of an empty
run at the end of the page.

An account copy made from the page as it was created (empty), merged as edits by a device whose saved copy
was that version, deletes the title and every picture from the document, and the next save writes the empty
page. So:

- a document never takes in a saved version that would empty it or take pictures out of it (notes_live),
- a save never drops pictures, files or recordings, or blanks the title, unless the person removed them here
  (NotesWindow._save, the editor's record of removals),
- an empty block run at the end of the page keeps its place through the document (notes_crdt).
"""
import base64
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gio, GLib  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / 'tests/fixtures/notes-canvas-pages'

from prairie_apps import notes_crdt, notes_live  # noqa: E402
from prairie_apps.notes import NotesApplication  # noqa: E402
from prairie_apps.notes_backend import NotesStore  # noqa: E402
from prairie_apps.notes_lumaui import NotesLumaWindow  # noqa: E402

DEVICE = '8862a3d8-618b-5d76-aa81-878f577d73b8'


def pump(seconds=.1):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


def media(runs):
    return [r for r in runs if r.get('style') in ('image', 'file', 'recording')]


def places(runs):
    return [r for r in runs if r.get('style') == 'place']


class Account:
    """The account's copy of each page's document, as luma-coeditd hands it out on Join and Commit."""

    def __init__(self):
        self.docs, self.commits = {}, []

    def commit(self, note_id, state):
        self.commits.append(note_id)
        if note_id in self.docs:
            doc = notes_crdt.PageDoc(self.docs[note_id])
            doc.apply_update(state)
            self.docs[note_id] = doc.state()
        else:
            self.docs[note_id] = bytes(state)

    def page(self, note_id):
        return notes_crdt.PageDoc(self.docs[note_id]).materialize()


ACCOUNT = Account()


class FakeChannel:
    def __init__(self, on_signal):
        self.on_signal = on_signal

    def call(self, method, values, reply, done=None, timeout=15000):
        args = values.unpack() if values is not None else ()
        answer = None
        if method == 'Join':
            state = ACCOUNT.docs.get(args[0])
            answer = json.dumps({'device': DEVICE, 'name': 'Test device', 'fetched': True, 'peers': [],
                                 'state': base64.urlsafe_b64encode(state).decode().rstrip('=') if state else ''})
        elif method == 'Commit':
            ACCOUNT.commit(args[0], bytes(args[1]))
            answer = json.dumps({'saved': True})
        if done is not None:
            GLib.timeout_add(5, lambda: (done(answer, None), GLib.SOURCE_REMOVE)[1])

    def call_sync(self, method, values, timeout=3000):
        if method == 'Commit':
            args = values.unpack()
            ACCOUNT.commit(args[0], bytes(args[1]))

    def close(self):
        pass


class Base(unittest.TestCase):
    LIVE = '0'

    @classmethod
    def setUpClass(cls):
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.ReopenKeeps' + cls.__name__)
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    @classmethod
    def tearDownClass(cls):
        cls.app.run_dispose()

    def setUp(self):
        ACCOUNT.docs.clear()
        ACCOUNT.commits.clear()
        self.data = Path(tempfile.mkdtemp(prefix='notes-reopen-'))
        self.env = mock.patch.dict(os.environ, {
            'LUMA_NOTES_DATA_DIR': str(self.data),
            'LUMA_NOTES_STYLE_PATH': str(ROOT / 'src/prairie-core/style/notes.css'),
            'LUMA_NOTES_PEN_TOOLS': str(self.data / 'pen-tools.json'),
            'LUMA_NOTES_LIVE': self.LIVE,
        })
        self.env.start()
        os.environ.pop('LUMA_NOTES_FIXTURE', None)
        self.channel = mock.patch.object(notes_live, 'Channel', FakeChannel)
        self.channel.start()
        shutil.copytree(FIXTURE / 'attachments', self.data / 'attachments')
        self.row = json.loads((FIXTURE / 'note.json').read_text())
        self.w = None

    def tearDown(self):
        if self.w is not None:
            self.w.destroy()
            pump(.2)
        self.channel.stop()
        self.env.stop()
        shutil.rmtree(self.data, ignore_errors=True)

    def make(self, title=None, body=None, runs=None, crdt=False):
        """The page in a fresh library, optionally with its live document as the library kept it."""
        store = NotesStore()
        folder = store.create_folder('Test')
        self.note_id = store.create_note(
            folder_id=folder.id, title=self.row['title'] if title is None else title,
            body=self.row['body'] if body is None else body,
            runs=tuple(self.row['runs'] if runs is None else runs)).id
        store.connection.close()
        if crdt:
            doc = notes_crdt.PageDoc((FIXTURE / 'note_crdt.bin').read_bytes())
            db = sqlite3.connect(self.data / 'notes.sqlite3')
            with db:
                db.execute('INSERT INTO note_crdt(note_id,state,sv,versions,updated_at) VALUES (?,?,?,?,?)',
                           (self.note_id, doc.state(), doc.state_vector(),
                            json.dumps(doc.version_index()), '2026-01-01T00:00:00+00:00'))
            db.close()

    def start(self, size=(1180, 740)):
        with mock.patch.object(NotesLumaWindow, '_watch_store', lambda _self: None):
            self.w = NotesLumaWindow(self.app)
        self.w.set_default_size(*size)
        self.w.present()

    def assert_kept(self, why):
        note = self.w.store.get_note(self.note_id)
        self.assertEqual(note.title, self.row['title'], f'{why}: the title went')
        self.assertEqual(note.body, self.row['body'], f'{why}: the text went')
        self.assertEqual(media(note.runs), media(self.row['runs']), f'{why}: a picture went')
        self.assertEqual(len(places(note.runs)), len(places(self.row['runs'])), f'{why}: block places ran together')
        self.assertTrue(any(r.get('style') == 'ink' for r in note.runs), f'{why}: the handwriting went')


class ReopenKeepsContent(Base):
    def setUp(self):
        super().setUp()
        self.make()

    def test_opening_at_start_and_autosave_keep_the_note(self):
        self.start()
        self.assertEqual(self.w.current.id, self.note_id)
        for step in range(4):
            pump(2.0)
            self.assert_kept(f'after {2 * (step + 1)} s')
        self.w._flush_save()
        self.assert_kept('after a flush')
        self.assertEqual(len(self.w.page.pictures), 2, 'the editor shows both pictures')

    def test_a_save_that_would_empty_the_page_is_refused(self):
        """Another device's change takes the title and every
        character out of the editor (pictures included). The save is refused and the row stays."""
        self.start()
        pump(2.0)
        self.w._flush_save()
        page = self.w.page
        self.w.live_title('')
        page.apply_remote_edits([('delete', 0, len(page.serialize()[0]))])
        self.w.live_changed_here()
        self.assertEqual(self.w._page_state()[:2], ('', ''))
        pump(1.5)
        self.w._flush_save()
        self.assert_kept('after the change from elsewhere')

    def test_the_persons_own_removals_are_saved(self):
        self.start()
        pump(2.0)
        self.w._flush_save()
        page = self.w.page
        page.delete_picture(page.pictures[0])
        self.w.title_entry.set_text('')
        pump(1.5)
        self.w._flush_save()
        note = self.w.store.get_note(self.note_id)
        self.assertEqual(note.title, '')
        self.assertEqual(len(media(note.runs)), 1)

    def test_deleting_everything_here_is_saved(self):
        self.start()
        pump(2.0)
        self.w._flush_save()
        buffer = self.w.page.buffer
        buffer.begin_user_action()
        buffer.delete(*buffer.get_bounds())
        buffer.end_user_action()
        self.w.title_entry.set_text('')
        pump(1.5)
        self.w._flush_save()
        note = self.w.store.get_note(self.note_id)
        self.assertEqual((note.title, note.body.strip()), ('', ''))
        self.assertEqual(media(note.runs), [])

    def test_undoing_a_picture_added_here_is_saved(self):
        self.start()
        pump(2.0)
        self.w._flush_save()
        page = self.w.page
        page.buffer.place_cursor(page.buffer.get_end_iter())
        page.insert_picture(media(self.row['runs'])[0]['src'])
        pump(1.5)
        self.w._flush_save()
        self.assertEqual(len(media(self.w.store.get_note(self.note_id).runs)), 3)
        self.assertTrue(page.ink.undo())
        pump(1.5)
        self.w._flush_save()
        self.assertEqual(len(media(self.w.store.get_note(self.note_id).runs)), 2, 'the undo was not saved')


@unittest.skipUnless(notes_crdt.available(), 'pycrdt is not installed')
class ReopenKeepsContentLive(ReopenKeepsContent):
    """The same with live co-editing on, as Notes runs on a signed-in device."""
    LIVE = '1'


@unittest.skipUnless(notes_crdt.available(), 'pycrdt is not installed')
class LiveDocument(Base):
    LIVE = '1'

    def test_the_account_copy_from_an_empty_version_never_empties_the_page(self):
        """The account holds the document with the page as created merged into it."""
        self.make(crdt=True)
        account = notes_crdt.PageDoc((FIXTURE / 'note_crdt.bin').read_bytes())
        account.set_content('', '', (), origin=notes_crdt.IMPORT)
        ACCOUNT.docs[self.note_id] = account.state()
        self.start()
        for step in range(4):
            pump(2.0)
            self.assert_kept(f'live, after {2 * (step + 1)} s')
        self.w._flush_save()
        self.assert_kept('live, after a flush')

    def test_a_saved_version_from_before_the_document_never_empties_it(self):
        """A device whose saved copy is the page as created opens it: the document stays, and the account's
        copy is never emptied by it."""
        self.make(title='', body='', runs=[])
        ACCOUNT.docs[self.note_id] = (FIXTURE / 'note_crdt.bin').read_bytes()
        self.start()
        pump(4.0)
        self.w._flush_save()
        self.w.live.close_page(wait=True)
        title, body, runs = ACCOUNT.page(self.note_id)
        self.assertEqual((title, body), (self.row['title'], self.row['body']), 'the account copy was emptied')
        self.assertEqual(media(runs), media(self.row['runs']))
        note = self.w.store.get_note(self.note_id)
        self.assertEqual((note.title, media(note.runs)), (self.row['title'], media(self.row['runs'])))


@unittest.skipUnless(notes_crdt.available(), 'pycrdt is not installed')
class DocumentRoundTrip(unittest.TestCase):
    def test_every_run_survives_the_document(self):
        """Pictures are characters of the body; an empty block run at the end keeps its place."""
        row = json.loads((FIXTURE / 'note.json').read_text())
        runs = tuple(r for r in row['runs'])
        doc = notes_crdt.PageDoc.genesis(row['id'], row['title'], row['body'], runs)
        title, body, back = doc.materialize()
        self.assertEqual((title, body), (row['title'], row['body']))
        key = lambda r: json.dumps(r, sort_keys=True)  # noqa: E731
        self.assertEqual(sorted(map(key, back)), sorted(map(key, runs)))
        doc.set_content(row['title'], row['body'], runs)
        self.assertEqual(sorted(map(key, doc.materialize()[2])), sorted(map(key, runs)))
        # A document kept before the place's fields were: its trailing place comes back once it is saved.
        old = notes_crdt.PageDoc((FIXTURE / 'note_crdt.bin').read_bytes())
        self.assertNotIn('x', places(old.materialize()[2])[-1])
        old.set_content(row['title'], row['body'], runs)
        self.assertEqual(places(old.materialize()[2])[-1], places(runs)[-1])


if __name__ == '__main__':
    unittest.main()
