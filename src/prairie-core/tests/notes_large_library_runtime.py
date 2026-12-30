#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A library of some hundred notes: rows are made as they come on screen, and nothing notices."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gio, GLib  # noqa: E402

from luma_appkit.rows_navigation import SidebarRow, rows  # noqa: E402
from prairie_apps.notes import NotesApplication  # noqa: E402
from prairie_apps.notes_backend import NotesStore  # noqa: E402
from prairie_apps.notes_lumaui import NotesLumaWindow  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
COUNT = 300


def pump(seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.005)


class LargeLibraryTests(unittest.TestCase):
    width = 1180

    @classmethod
    def setUpClass(cls):
        cls.app = NotesApplication()
        cls.app.set_application_id('org.projectluma.Notes.' + cls.__name__)
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    @classmethod
    def tearDownClass(cls):
        cls.app.run_dispose()

    def setUp(self):
        self.data = tempfile.TemporaryDirectory(prefix='notes-large-library-')
        self.env = mock.patch.dict(os.environ, {
            'LUMA_NOTES_DATA_DIR': self.data.name, 'LUMA_NOTES_LIVE': '0',
            'LUMA_NOTES_STYLE_PATH': str(ROOT / 'src/prairie-core/style/notes.css'),
        })
        self.env.start()
        os.environ.pop('LUMA_NOTES_FIXTURE', None)
        store = NotesStore()
        folder = store.create_folder('Trips')
        store.set_folder_expanded(folder.id, True)
        self.notes = [store.create_note(title=f'Note {n}', folder_id=folder.id if n % 3 == 0 else None)
                      for n in range(COUNT)]
        self.parent = self.notes[1]
        store.create_note(title='Child', parent_id=self.parent.id)
        store.connection.close()
        with mock.patch.object(NotesLumaWindow, '_watch_store', lambda _self: None):
            self.w = NotesLumaWindow(self.app)
        self.w.set_default_size(self.width, 740)
        self.w.present()
        pump(.6)

    def tearDown(self):
        self.w._flush_save()
        self.w.destroy()
        pump(.1)
        self.env.stop()
        self.data.cleanup()

    def shown(self):
        return [row.note.title for row in rows(self.w.sidebar) if hasattr(row, "note")]

    def test_only_the_rows_near_the_screen_are_made(self):
        self.assertTrue(self.w._tree_fill.waiting)
        self.assertLess(len(self.shown()), 150)

    def test_scrolling_to_the_end_makes_the_rest_in_order(self):
        adjustment = self.w.sidebar_scroll.get_vadjustment()
        for _ in range(60):
            adjustment.set_value(adjustment.get_upper())
            pump(.05)
        self.assertFalse(self.w._tree_fill.waiting)
        scrolled = self.shown()
        self.w._reload_sidebar()
        self.w._finish_tree()
        self.assertEqual(scrolled, self.shown())
        self.assertEqual({note.title for note in self.notes} - set(scrolled), set())
        self.assertEqual(scrolled[scrolled.index(self.parent.title) + 1], "Child")

    def test_a_reload_keeps_the_place(self):
        adjustment = self.w.sidebar_scroll.get_vadjustment()
        adjustment.set_value(adjustment.get_upper() / 2)
        pump(.3)
        self.w._sidebar_seen = None
        at, made = adjustment.get_value(), len(self.shown())
        self.w._refresh_sidebar_in_place()
        pump(.3)
        self.assertGreaterEqual(len(self.shown()), made)
        self.assertAlmostEqual(adjustment.get_value(), at, delta=2)

    def last_waiting(self):
        waiting = [note for note in self.w._tree_notes if note not in self.w._note_rows]
        return self.w.store.get_note(waiting[-1])

    def test_the_open_note_is_selected_when_its_row_is_made(self):
        note = self.last_waiting()
        self.w._open_note(note)
        pump(.1)
        self.assertTrue(self.w._tree_fill.waiting, "opening a note doesn't make every row")
        self.assertIsNone(self.w.sidebar_list.get_selected_row())
        row = self.w.note_rows[note.id]
        self.assertIs(self.w.sidebar_list.get_selected_row(), row)

    def test_a_new_title_reaches_a_row_made_later(self):
        note = self.last_waiting()
        self.assertTrue(self.w._update_row(self.w.store.update_note(note.id, title="Renamed", body="", runs=())))
        self.assertTrue(self.w._tree_fill.waiting)
        row = self.w.note_rows[note.id]
        self.assertIsInstance(row, SidebarRow)
        self.assertEqual(row.title_label.get_text(), "Renamed")

    def test_a_new_note_is_in_the_list_at_once(self):
        self.w.create_note()
        pump(.1)
        self.assertIn(self.w.current.id, self.w._note_rows)
        self.assertIs(self.w.sidebar_list.get_selected_row(), self.w._note_rows[self.w.current.id])


class PhoneLibraryTests(LargeLibraryTests):
    width = 402

    def test_cards_follow_the_thumb(self):
        cards = lambda: len(list(self.w.phone_cards))  # noqa: E731
        self.assertTrue(self.w.phone)
        self.assertLess(cards(), 100)
        adjustment = self.w.phone_list_scroll.get_vadjustment()
        for _ in range(60):
            adjustment.set_value(adjustment.get_upper())
            pump(.05)
        self.assertEqual(cards(), COUNT + 1)


# The sidebar isn't on screen at phone width.
for name in [name for name in vars(LargeLibraryTests) if name.startswith('test_')]:
    setattr(PhoneLibraryTests, name, None)


if __name__ == "__main__":
    unittest.main()
