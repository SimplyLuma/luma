#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Clearing Recently Deleted: the count of the 30 days on any clock, what goes and what stays, a crash on the way."""
import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

_home = tempfile.mkdtemp(prefix='notes-clearing-')
os.environ['HOME'] = os.environ['XDG_DATA_HOME'] = _home

from prairie_apps import notes_clearing as clearing  # noqa: E402
from prairie_apps.notes_backend import NotesStore  # noqa: E402
from prairie_apps.notes_clearing import DAY, Clock  # noqa: E402
from prairie_apps.notes_deleted import deleted_line  # noqa: E402

PICTURE, INK, SOUND, OTHER = ('attachments/' + 'a' * 64 + '.png', 'attachments/' + 'b' * 64 + '.ink',
                              'files/' + 'c' * 64 + '.wav', 'attachments/' + 'd' * 64 + '.png')


class Computer:
    """A computer whose clocks the test moves: time really passing, a restart, a date set by hand."""

    def __init__(self):
        self.boot, self.running, self.date, self.network = 1, 100.0, 1_800_000_000.0, True

    def passes(self, days):
        self.running += days * DAY
        self.date += days * DAY

    def off(self, days):
        self.boot, self.running = self.boot + 1, 60.0
        self.date += days * DAY

    @property
    def now(self):
        return Clock(f'boot-{self.boot}', self.running, self.date if self.network else None)


class Library(unittest.TestCase):
    on = True

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=_home)
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'notes.sqlite3'
        self.store = NotesStore(self.path)
        self.addCleanup(lambda: self.store.close())
        switch = mock.patch.object(clearing, 'CLEARING', self.on)
        switch.start()
        self.addCleanup(switch.stop)
        self.computer = Computer()

    def page(self, title='Page', body='Some words', files=(), deleted=True):
        note = self.store.create_note(title=title, body=body)
        if files:
            styles = {'.png': 'image', '.ink': 'ink', '.wav': 'file'}
            runs = json.dumps([{'start': 0, 'end': 0, 'style': styles[name[-4:]], 'src': name.split('/')[1]}
                               for name in files])
            with self.store.connection:
                self.store.connection.execute('UPDATE notes SET runs_json=? WHERE id=?', (runs, note.id))
            for name in files:
                (self.path.parent / name).parent.mkdir(exist_ok=True)
                (self.path.parent / name).write_bytes(b'x')
        if deleted:
            self.store.soft_delete_note(note.id)
        return note.id

    def look(self):
        with redirect_stderr(io.StringIO()):
            return clearing.clear_due(self.store, self.computer.now)

    def each_day(self, days):
        """Look every day; the ids cleared."""
        gone = []
        for _ in range(days):
            self.computer.passes(1)
            gone += self.look()
        return gone

    def left(self, note_id):
        return clearing.days_left(self.store, self.computer.now).get(note_id)

    def exists(self, note_id):
        return note_id in {note.id for note in self.store.list_notes(deleted=True)}

    def files(self):
        return {f'{path.parent.name}/{path.name}' for path in self.path.parent.glob('*/*')}

    def edit(self, note_id):
        """The page gets other words where it lies."""
        with self.store.connection:
            self.store.connection.execute("UPDATE notes SET body='New words',modified_at=modified_at||'+' WHERE id=?",
                                          (note_id,))


class CountTests(Library):
    def test_thirty_days_from_the_first_look(self):
        note = self.page()
        with self.store.connection:             # deleted long ago on another device; this one learns it now
            self.store.connection.execute("UPDATE notes SET deleted_at='2020-01-01T00:00:00+00:00'")
        self.assertEqual(self.look(), [])
        self.assertEqual(self.left(note), 30)
        self.assertEqual(self.each_day(29), [])
        self.assertEqual(self.left(note), 1)
        self.assertEqual(self.each_day(1), [note])
        self.assertFalse(self.exists(note))

    def test_an_edit_and_another_deletion_start_again(self):
        edited, again = self.page('Edited'), self.page('Again')
        self.look()
        self.each_day(20)
        self.edit(edited)
        self.store.restore_note(again)
        self.store.soft_delete_note(again)
        self.look()
        self.assertEqual((self.left(edited), self.left(again)), (30, 30))
        self.assertEqual(self.each_day(29), [])
        self.assertEqual(set(self.each_day(1)), {edited, again})

    def test_a_restored_page_is_never_cleared(self):
        note = self.page()
        self.look()
        self.each_day(20)
        self.store.restore_note(note)
        self.assertEqual(self.each_day(40), [])
        self.assertIsNone(self.store.get_note(note).deleted_at)

    def noticed(self):
        """A page deleted elsewhere with words the account never got."""
        note = self.page(deleted=False)
        self.store.trash_synced_note(note, expected=self.store.get_note(note), notice='edited',
                                     deletion={'scope': 's', 'rev': 1, 'etag': 'e'})
        self.look()
        return note

    def shown(self, note):
        clearing.notice_shown(self.store, [note], self.computer.now)

    def test_a_notice_gives_a_week_more_from_when_it_was_shown(self):
        for day, total in ((0, 37), (3, 37), (29, 37), (30, 37), (50, 57), (70, 77), (84, 90), (89, 90), (None, 90)):
            for answered in (False, True):
                with self.subTest(shown=day, answered=answered):
                    note = self.noticed()
                    if day is not None:
                        self.assertEqual(self.each_day(day), [])
                        self.shown(note)
                        self.assertEqual(self.left(note), total - day)
                        if answered:
                            self.store.answer_deletion_notices([note])
                    self.assertEqual(self.each_day(total - (day or 0) - 1), [])
                    self.assertEqual(self.left(note), 1)
                    self.assertEqual(self.each_day(1), [note])

    def test_shown_again_at_every_start_gives_no_more(self):
        note = self.noticed()
        for _ in range(36):
            self.shown(note)
            self.assertEqual(self.each_day(1), [])
        self.assertEqual(self.each_day(1), [note])

    def test_shown_after_a_long_time_off_does_not_hide_that_from_the_next_look(self):
        note, other = self.noticed(), self.page('Other')
        self.look()
        self.computer.off(60)
        self.shown(note)            # the window says it first, then it looks
        self.store.answer_deletion_notices([note])
        self.assertEqual(self.look(), [])
        self.assertEqual((self.left(note), self.left(other)), (7, 7))
        self.assertEqual(self.each_day(6), [])
        self.assertEqual(set(self.each_day(1)), {note, other})

    def test_off_for_long_before_the_notice_was_shown(self):
        note = self.noticed()
        self.computer.off(200)
        self.assertEqual(self.look(), [])
        self.assertEqual(self.left(note), 7)

    def test_notes_opened_rarely_clears_too(self):
        for every in (6, 8, 10, 29, 40):
            with self.subTest(every=every):
                page = self.page()
                self.look()
                days = held = 0
                while self.exists(page):
                    self.computer.off(every)
                    days += every
                    held += self.left(page) == 7 and days > 23      # held from this look on
                    self.assertLessEqual(self.left(page), max(30 - days, 7))
                    self.look()
                    self.assertLess(days, 37 + 3 * every)
                self.assertLessEqual(held, 2, "and moved once, when it ran out with nobody looking")

    def test_the_days_shown_are_the_days_it_has(self):
        for away in (0, 10, 25, 60):
            with self.subTest(away=away):
                page = self.page()
                self.look()
                self.computer.off(away)
                self.look()
                shown = self.left(page)
                self.assertEqual(shown, max(30 - away, 7))
                self.assertEqual(self.each_day(shown - 1), [])
                self.assertEqual(self.left(page), 1)
                self.assertEqual(self.each_day(1), [page])

    def test_hourly_looks_write_once_an_hour(self):
        self.page()
        self.look()
        other = NotesStore(self.path)
        self.addCleanup(other.close)
        version = other.data_version()
        self.computer.passes(.02)
        self.look()
        self.assertEqual(other.data_version(), version)
        self.computer.passes(.05)
        self.look()
        self.assertNotEqual(other.data_version(), version)


class ClockTests(Library):
    def setUp(self):
        super().setUp()
        self.note = self.page()
        self.look()

    def test_a_date_years_ahead_by_hand_or_network(self):
        for network in (False, True):
            self.computer.network = network
            self.computer.date += 900 * DAY
            self.assertEqual(self.look(), [])
            self.assertEqual(self.left(self.note), 30)
        self.assertEqual(self.each_day(29), [])
        self.assertEqual(self.each_day(1), [self.note])

    def test_a_date_years_back(self):
        self.computer.date -= 4000 * DAY
        self.assertEqual(self.each_day(29), [])
        self.assertEqual(self.each_day(1), [self.note])

    def test_a_restart_with_the_right_date_counts_the_time_off(self):
        for _ in range(6):
            self.computer.off(4)
            self.assertEqual(self.look(), [])
        self.assertEqual(self.left(self.note), 6)
        self.computer.off(6)
        self.assertEqual(self.look(), [self.note])

    def test_a_restart_with_a_wrong_date_counts_only_this_boot(self):
        self.computer.network = False
        self.computer.off(3000)
        self.assertEqual(self.look(), [])
        self.assertEqual(self.left(self.note), 30)
        self.computer.network = True            # the network sets it back: three days really passed
        self.computer.date -= 2997 * DAY
        self.computer.off(0)
        self.look()
        self.assertEqual(self.left(self.note), 27)

    def test_the_date_goes_back_across_a_restart(self):
        self.each_day(10)
        self.computer.off(-400)
        self.look()
        self.assertEqual(self.left(self.note), 20)

    def test_a_long_absence_gives_a_week(self):
        self.computer.off(200)
        self.assertEqual(self.look(), [])
        self.assertEqual(self.left(self.note), 7)
        self.assertEqual(self.each_day(6), [])
        self.assertTrue(self.exists(self.note))
        self.assertEqual(self.each_day(1), [self.note])

    def test_a_long_sleep_gives_a_week_too(self):
        self.computer.passes(60)
        self.assertEqual(self.look(), [])
        self.assertEqual(self.left(self.note), 7)

    def test_a_library_put_back_from_a_backup(self):
        saved = {name: value for name, value in self.store.connection.execute('SELECT key,value FROM metadata')}
        self.each_day(29)
        with self.store.connection:             # the file as it was 29 days ago
            self.store.connection.execute('DELETE FROM metadata')
            self.store.connection.executemany('INSERT INTO metadata VALUES(?,?)', saved.items())
        self.computer.passes(2)
        self.assertEqual(self.look(), [])
        self.assertEqual(self.left(self.note), 7)

    def test_a_library_put_back_from_a_hold(self):
        """The page has the time it had left when the copy was made, at least a day, and that once."""
        self.each_day(24)
        self.computer.off(8)
        self.look()                             # held for 7 days
        for used, has in ((2, 5), (4, 1)):
            self.assertEqual(self.each_day(used), [])
            self.computer.passes(.5 if has == 1 else 0)
            self.assertEqual(self.look(), [])
            saved = self.store.connection.execute('SELECT key,value FROM metadata').fetchall()
            self.computer.passes(20)            # and then the library as it was 20 days ago
            with self.store.connection:
                self.store.connection.execute('DELETE FROM metadata')
                self.store.connection.executemany('INSERT INTO metadata VALUES(?,?)', map(tuple, saved))
            self.assertEqual(self.look(), [])
            self.assertEqual(self.left(self.note), has)
            if has > 1:                         # back to the hold, as if nothing had been put back
                with self.store.connection:
                    self.store.connection.executemany('UPDATE metadata SET value=? WHERE key=?',
                                                      [(value, key) for key, value in saved])
                self.computer.running -= 20 * DAY
                self.computer.date -= 20 * DAY
        self.assertEqual(self.each_day(1), [self.note])

    def test_a_clock_row_that_cannot_be_read(self):
        with self.store.connection:
            self.store.connection.execute("UPDATE metadata SET value='{' WHERE key='deletion-clock'")
        self.assertEqual(self.look(), [])
        self.assertTrue(self.exists(self.note))

    def test_the_clock_of_this_computer(self):
        now = clearing.clock_now()
        self.assertTrue(now.wall is None or abs(now.wall - time.time()) < 5)
        self.assertGreaterEqual(now.running, 0)


class WhatGoesTests(Library):
    def clear(self, *ids):
        stamps = self.store.deleted_stamps()
        return self.store.clear_deleted({i: stamps[i] for i in ids}, by_person=True)

    def test_files_a_page_still_uses_stay(self):
        gone = self.page(files=(PICTURE, INK, SOUND, OTHER))
        self.page('Open', files=(PICTURE,), deleted=False)
        also = self.page('Deleted too', files=(OTHER,))
        self.clear(gone)
        self.assertEqual(self.files(), {PICTURE, OTHER})
        self.clear(also)
        self.assertEqual(self.files(), {PICTURE})

    def test_the_record_stays_without_text(self):
        note = self.page('Secret title', 'secret words', files=(PICTURE,))
        at = self.store.get_note(note).deleted_at
        self.assertEqual(self.clear(note), [note])
        self.assertRaises(KeyError, self.store.restore_note, note)
        self.assertEqual({i: {key: row[key] for key in ("at", "folder", "favorite", "now")} for i, row in self.store.cleared_pages().items()}, {note: {'at': at, 'folder': None, 'favorite': False, 'now': True}})
        for path in self.path.parent.glob('notes.sqlite3*'):
            data = path.read_bytes().lower()
            self.assertNotIn(b'secret', data, path.name)

    def test_a_page_changed_since_stays(self):
        note = self.page()
        stamps = self.store.deleted_stamps()
        self.edit(note)
        self.assertEqual(self.store.clear_deleted(stamps), [])
        self.store.restore_note(note)
        self.assertEqual(self.store.clear_deleted(self.store.deleted_stamps() | stamps), [])
        self.assertEqual(self.store.get_note(note).body, 'New words')

    def test_a_crash_before_the_files_went(self):
        note = self.page(files=(PICTURE, INK))
        with mock.patch.object(NotesStore, 'remove_cleared_files', side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt, self.clear, note)
        self.assertEqual(self.files(), {PICTURE, INK})
        self.store.close()
        self.store = NotesStore(self.path)      # the next start
        self.assertFalse(self.exists(note))
        self.page('Pasted meanwhile', files=(INK,), deleted=False)
        self.look()
        self.assertEqual(self.files(), {INK})
        self.look()
        self.assertEqual(self.files(), {INK})

    def test_a_crash_in_the_middle_of_the_clearing(self):
        note = self.page(files=(PICTURE,))
        with mock.patch('prairie_apps.notes_backend.json.dumps', side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt, self.clear, note)
        self.assertTrue(self.exists(note))
        self.assertEqual((self.files(), self.store.cleared_pages()), ({PICTURE}, {}))

    def test_a_file_that_cannot_go_is_tried_again(self):
        note = self.page(files=(PICTURE,))
        with mock.patch.object(Path, 'unlink', side_effect=PermissionError):
            self.clear(note)
        self.assertEqual(self.files(), {PICTURE})
        self.look()
        self.computer.passes(1)
        self.look()
        self.assertEqual(self.files(), set())

    def test_three_thousand_pages(self):
        with self.store.connection:
            self.store.connection.executemany(
                "INSERT INTO notes VALUES(?,?,?,'[]','x','x',NULL,0,?,'2026-01-01T00:00:00+00:00')",
                [(f'n{n}', f'Page {n}', 'words ' * 200, n) for n in range(3000)])
        self.look()
        self.each_day(30 - 1)
        started = time.monotonic()
        self.assertEqual(len(self.each_day(1)), 3000)
        self.assertLess(time.monotonic() - started, 2)


class OffTests(Library):
    on = False

    def test_nothing_is_counted_cleared_or_said(self):
        note = self.page(files=(PICTURE,))
        self.assertEqual(self.each_day(90), [])
        self.assertTrue(self.exists(note))
        self.assertEqual(clearing.days_left(self.store, self.computer.now), {})
        self.assertEqual(self.store.connection.execute('SELECT COUNT(*) FROM metadata WHERE key LIKE ?',
                                                       ('delet%',)).fetchone()[0], 0)
        self.assertNotIn('left', deleted_line(self.store.get_note(note).deleted_at))
        with mock.patch.object(clearing, 'CLEARING', True):     # turned on: the 30 days begin now
            self.look()
            self.assertEqual(self.left(note), 30)


class LineTests(unittest.TestCase):
    def test_days(self):
        self.assertEqual(clearing.days_left_line(1), '1 day left')
        self.assertEqual(clearing.days_left_line(21), '21 days left')
        self.assertTrue(deleted_line('2026-12-03T12:00:00+00:00', days=21).endswith(' · 21 days left'))


if __name__ == '__main__':
    unittest.main()
