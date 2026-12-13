#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Recently Deleted without a window: its list, its words, what it follows, and what Restore brings back."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_deleted import DeletedView, count_deleted, deleted_day, deleted_line, deleted_pages


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.store = NotesStore(Path(self.tmp.name) / 'notes.sqlite3')

    def tearDown(self):
        self.store.close(); self.tmp.cleanup()

    def page(self, title, body='', *, deleted=None, **place):
        note = self.store.create_note(title=title, body=body, **place)
        if deleted is not None:
            self.store.soft_delete_note(note.id)
            with self.store.connection:
                self.store.connection.execute('UPDATE notes SET deleted_at=? WHERE id=?', (deleted, note.id))
        return note.id


class ListTests(StoreCase):
    def test_newest_deletion_first_and_only_deleted_pages(self):
        self.page('Kept')
        self.page('Older', deleted='2026-12-01T10:00:00.000000+00:00')
        self.page('Newest', deleted='2026-12-03T10:00:00.000000+00:00')
        self.page('Middle', deleted='2026-12-02T10:00:00.000000+00:00')
        self.assertEqual([page.title for page in deleted_pages(self.store)], ['Newest', 'Middle', 'Older'])
        self.assertEqual(count_deleted(self.store), 3)

    def test_the_line_is_the_start_of_the_text_without_objects(self):
        self.page('', '\ufffc\n\n  First  line \nsecond', deleted='2026-12-01T10:00:00.000000+00:00')
        page, = deleted_pages(self.store)
        self.assertEqual(page.text, 'First line second')
        self.assertEqual(page.display_title, 'Untitled page')

    def test_a_long_page_is_not_read_whole(self):
        self.page('Long', 'word ' * 100_000, deleted='2026-12-01T10:00:00.000000+00:00')
        self.assertLess(len(deleted_pages(self.store)[0].text), 500)

    def test_several_hundred_pages_are_read_at_once(self):
        at = '2026-12-01T10:00:00.000000+00:00'
        with self.store.connection:
            self.store.connection.executemany(
                'INSERT INTO notes(id,title,body,created_at,modified_at,sort_order,deleted_at) VALUES(?,?,?,?,?,?,?)',
                [(f'p{n}', f'Page {n}', 'A line of text. ' * 200, at, at, n, at) for n in range(800)])
        started = time.monotonic()
        self.assertEqual(len(deleted_pages(self.store)), 800)
        self.assertLess(time.monotonic() - started, .5)

    def test_deleted_pages_stay_out_of_lists_and_search(self):
        self.page('Ferns', 'A field guide', deleted='2026-12-01T10:00:00.000000+00:00')
        self.assertEqual(self.store.list_notes(), ())
        self.assertEqual(self.store.list_notes(search='guide'), ())
        self.assertEqual(self.store.root_items(), ())


class WordTests(unittest.TestCase):
    now = datetime(2026, 12, 13, 15, 0).astimezone()

    def at(self, **back):
        return (self.now - timedelta(**back)).isoformat()

    def test_days(self):
        self.assertEqual(deleted_day(self.at(hours=1), self.now), 'Today')
        self.assertEqual(deleted_day(self.at(hours=16), self.now), 'Yesterday')
        self.assertEqual(deleted_day(self.at(days=10), self.now), 'Dec 3')
        self.assertEqual(deleted_day(self.at(days=365), self.now), 'Dec 13, 2025')

    def test_the_page_line(self):
        self.assertEqual(deleted_line(self.at(hours=1), self.now), 'Deleted today at 2:00 PM')
        self.assertEqual(deleted_line(self.at(hours=16), self.now), 'Deleted yesterday')
        self.assertEqual(deleted_line(self.at(days=10), self.now), 'Deleted Dec 3')

    def test_a_date_that_cannot_be_read_says_nothing(self):
        self.assertEqual((deleted_day('?', self.now), deleted_line('?', self.now)), ('', 'Deleted'))


class ViewTests(StoreCase):
    def setUp(self):
        super().setUp()
        self.a, self.b, self.c = (self.page(name, deleted=f'2026-12-0{day}T10:00:00.000000+00:00')
                                  for name, day in (('A', 3), ('B', 2), ('C', 1)))
        self.view = DeletedView(self.store)

    def test_nothing_changed(self):
        self.view.open_id = self.b
        self.assertFalse(self.view.refresh())
        self.assertEqual(self.view.open_id, self.b)

    def test_the_next_page_takes_the_place_of_one_that_left(self):
        self.view.open_id = self.b
        self.store.restore_note(self.b)
        self.assertTrue(self.view.refresh())
        self.assertEqual(self.view.open_id, self.c)

    def test_the_last_one_gives_its_place_to_the_one_before(self):
        self.view.open_id = self.c
        self.store.restore_note(self.c)
        self.assertTrue(self.view.refresh())
        self.assertEqual(self.view.open_id, self.b)

    def test_several_left_at_once(self):
        self.view.open_id = self.b
        self.store.restore_note(self.b); self.store.restore_note(self.c)
        self.assertTrue(self.view.refresh())
        self.assertEqual(self.view.open_id, self.a)

    def test_all_left(self):
        self.view.open_id = self.a
        for note_id in (self.a, self.b, self.c):
            self.store.restore_note(note_id)
        self.assertTrue(self.view.refresh())
        self.assertEqual((self.view.pages, self.view.open_id), ((), None))

    def test_another_page_deleted_meanwhile_keeps_the_open_one(self):
        self.view.open_id = self.b
        new = self.page('D', deleted='2026-12-04T10:00:00.000000+00:00')
        self.assertFalse(self.view.refresh())
        self.assertEqual([page.id for page in self.view.pages], [new, self.a, self.b, self.c])

    def test_the_open_page_changed(self):
        self.view.open_id = self.b
        with self.store.connection:
            self.store.connection.execute("UPDATE notes SET body='More' WHERE id=?", (self.b,))
        self.assertTrue(self.view.refresh())
        self.assertEqual(self.view.open_id, self.b)


class RestoreTests(StoreCase):
    def test_back_in_its_folder(self):
        folder = self.store.create_folder('Trips').id
        page = self.page('Hills', folder_id=folder, deleted='2026-12-01T10:00:00.000000+00:00')
        self.assertEqual(self.store.restore_note(page).folder_id, folder)
        self.assertEqual(count_deleted(self.store), 0)

    def test_at_the_top_level_when_the_folder_is_gone(self):
        for remove in (self.store.delete_folder, self.store.trash_folder):
            folder = self.store.create_folder('Trips').id
            page = self.page('Hills', folder_id=folder)
            self.store.soft_delete_note(page)
            remove(folder)
            self.assertIsNone(self.store.restore_note(page).folder_id)
            self.assertIn(page, [item.id for item in self.store.root_items()])

    def test_subpages_stay_and_go_back_under_their_parent(self):
        parent = self.page('Parent')
        child = self.page('Child')
        self.store.move_note(child, None, parent_id=parent)
        self.store.soft_delete_note(parent)
        # Deleting a page deletes only that page: what is inside it shows beside the others meanwhile.
        self.assertEqual([page.id for page in deleted_pages(self.store)], [parent])
        self.assertIsNone(self.store.parent_of(child))
        self.store.restore_note(parent)
        self.assertEqual(self.store.parent_of(child), parent)

    def test_a_subpage_restored_without_its_parent_is_at_the_top_until_it_comes_back(self):
        parent = self.page('Parent')
        child = self.page('Child')
        self.store.move_note(child, None, parent_id=parent)
        self.store.soft_delete_note(child); self.store.soft_delete_note(parent)
        self.store.restore_note(child)
        self.assertIn(child, [item.id for item in self.store.root_items()])
        self.store.restore_note(parent)
        self.assertEqual(self.store.parent_of(child), parent)

    def test_a_page_deleted_elsewhere_comes_back_as_brought_back_here(self):
        page = self.page('Plan')
        record = {'scope': 's', 'rev': 4, 'etag': 'e'}
        self.store.trash_synced_note(page, expected=self.store.get_note(page), deletion=record)
        self.store.restore_note(page)
        # The followed record stays: sync sees a page that is here although it was followed, and sends it.
        self.assertEqual(self.store.account_deletion(page)['rev'], 4)
        self.assertIsNone(self.store.get_note(page).deleted_at)


if __name__ == '__main__':
    unittest.main()
