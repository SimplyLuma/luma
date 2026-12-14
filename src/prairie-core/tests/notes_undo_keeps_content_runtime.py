# SPDX-License-Identifier: Apache-2.0
"""Undo on a page no other device is on (signed out, or Sync away) brings back all of an edit: the pictures and
styles too, in the editor and in what is saved (notes_live.PageHistory; GTK's undo keeps characters only)."""
import gc
import os
import tempfile
import unittest
import weakref
from pathlib import Path

import cairo
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gdk, Gio

from notes_reopen_keeps_content_runtime import pump
from prairie_apps.notes import NotesApplication
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_lumaui import NotesLumaWindow

BODY = 'A heading\nSome bold words.\n￼\nThe end.\n'


class UndoKeepsContent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.UndoKeeps')
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        directory = Path(self.temporary.name)
        old = os.environ.get('LUMA_NOTES_DATA_DIR')
        os.environ['LUMA_NOTES_DATA_DIR'] = str(directory)
        self.addCleanup(lambda: os.environ.pop('LUMA_NOTES_DATA_DIR') if old is None
                        else os.environ.__setitem__('LUMA_NOTES_DATA_DIR', old))
        (directory / 'attachments').mkdir()
        cairo.ImageSurface(cairo.FORMAT_RGB24, 80, 60).write_to_png(str(directory / 'attachments' / ('a' * 64 + '.png')))
        self.store = NotesStore(directory / 'notes.sqlite3')
        note = self.store.create_note(title='Undo')
        at = BODY.index('￼')
        self.store.update_note(note.id, title='Undo', body=BODY, runs=(
            {'start': 0, 'end': 9, 'style': 'heading'}, {'start': 15, 'end': 19, 'style': 'bold'},
            {'start': at, 'end': at + 1, 'style': 'image', 'src': 'a' * 64 + '.png', 'width': 80}))
        self.w = NotesLumaWindow(self.app)
        self.addCleanup(self.w.destroy)
        self.w.present()
        pump(.6)
        self.w._open_note(self.store.get_note(note.id))
        self.w.editor.grab_focus()
        pump(.3)

    def saved(self):
        self.w._flush_save()
        note = NotesStore(Path(self.temporary.name) / 'notes.sqlite3').get_note(self.w.current.id)
        # the words each style covers (a heading may be saved with its line break or without)
        return note.body, sorted((r['style'], r['start'], note.body[r['start']:r['end']].rstrip('\n'), r.get('src'))
                                 for r in note.runs if r['style'] != 'ink')

    def key(self, name, state=Gdk.ModifierType.CONTROL_MASK):
        self.w._key_pressed(None, Gdk.keyval_from_name(name), 0, state)
        pump(.2)

    def test_undo_of_a_deletion_brings_the_picture_and_the_styles_back(self):
        before = self.saved()
        self.assertEqual(len(before[1]), 3, before)
        buffer = self.w.buffer
        buffer.select_range(*buffer.get_bounds())
        buffer.delete_selection(True, True)
        pump(.5)
        self.assertEqual(self.saved()[0].strip(), '')
        self.key('z')
        self.assertEqual(self.saved(), before)
        self.assertEqual(len(self.w.page.pictures), 1)
        self.key('z', Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        self.assertEqual(self.saved()[0].strip(), '')
        self.key('z')
        self.assertEqual(self.saved(), before)

    def test_a_closed_note_lets_its_pictures_go(self):
        # Each open decoded every picture anew and kept it: ~45 MB a note switch, until the app was stopped.
        other = self.store.create_note(title='Other')
        note_id = self.w.current.id
        gone = []
        for _ in range(4):
            gone += [weakref.ref(picture) for picture in self.w.page.pictures]
            gone += [weakref.ref(picture.texture) for picture in self.w.page.pictures]
            self.w._open_note(self.store.get_note(other.id))
            pump(.3)
            self.w._open_note(self.store.get_note(note_id))
            pump(.3)
        self.w._open_note(self.store.get_note(other.id))
        pump(.5)
        gc.collect()
        self.assertEqual(len(gone), 8)
        self.assertEqual([ref() for ref in gone if ref() is not None], [])

    def test_undo_stops_at_the_note_as_it_was_opened(self):
        before = self.saved()
        buffer = self.w.buffer
        for _ in range(3):
            buffer.insert_interactive_at_cursor('x', 1, True)
            pump(.6)
        for _ in range(12):
            self.key('z')
        self.assertEqual(self.saved(), before)

    def test_the_note_follows_the_typing_and_nothing_else(self):
        w, buffer = self.w, self.w.buffer
        v = w.body_scroll.get_vadjustment()
        buffer.insert(buffer.get_end_iter(), 'line\n' * 120)
        buffer.place_cursor(buffer.get_end_iter())
        pump(.5)
        self.assertEqual(v.get_value(), 0, 'another edit moved the view')
        buffer.insert_interactive_at_cursor('typed', 5, True)
        pump(.5)
        _x, top, low = w._caret_at()
        self.assertGreater(v.get_value(), 0)
        self.assertTrue(0 <= top and low <= w.body_scroll.get_height(), (top, low))


if __name__ == '__main__':
    unittest.main()
