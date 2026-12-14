#!/usr/bin/python3
"""Deleted means gone from the disk: the library, its journal, the safety copies beside it. Made-up content only."""
from __future__ import annotations

from contextlib import redirect_stderr
import io
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notes_clearing_unit as base
from prairie_apps.notes_backend import NotesStore

WORDS = b"Zebrawords"


class Disk(base.Library):
    def holding(self):
        """The library's files that still have the words."""
        return {path.name.split("-", 2)[1] if ".before-" in path.name else path.name
                for path in self.path.parent.glob("notes.sqlite3*") if WORDS in path.read_bytes()}

    def journal(self):
        return self.path.with_name(self.path.name + "-wal").stat()

    def files_now(self):
        """What a watcher of the directory goes by."""
        return {path.name: (path.stat().st_size, path.stat().st_ctime_ns) for path in self.path.parent.iterdir()
                if not path.name.endswith("-shm")}

    def clear(self, *ids):
        stamps = self.store.deleted_stamps()
        with redirect_stderr(io.StringIO()):
            return self.store.clear_deleted({i: stamps[i] for i in ids})

    def copy(self, kind):
        self.store._backup_before_v70_write(kind)
        return next(name for name in self.store.copies() if f".before-{kind}-" in name)


class RemnantTests(Disk):
    def test_what_is_edited_away_is_overwritten(self):
        others = [self.store.create_note(title="Other", body="filler " * (40 * i)).id for i in range(1, 12)]
        note = self.store.create_note(title="Page", body="Zebrawords " * 900)
        for i, other in enumerate(others):
            self.store.update_note(note.id, title="Page", body="Zebrawords " * (800 - 70 * i))
            self.store.update_note(other, title="Other", body="filler " * (300 - 20 * i))
        self.store.update_note(note.id, title="Page", body="nothing")
        self.store.tidy()
        self.assertEqual(self.holding(), set())

    def test_the_journal_takes_no_more_room_than_what_was_cleared(self):
        """A nearly full disk: the library is never written anew for one page."""
        self.store.create_note(title="Large", body="Quaggawords " * 400_000)
        page = self.page(body="Zebrawords " * 2000)
        self.look()
        reader = sqlite3.connect(self.path, isolation_level=None)       # so the journal stays to be looked at
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM notes").fetchone()
        self.store.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        before = self.journal().st_size
        self.clear(page)
        self.assertLess(self.journal().st_size - before, 200_000)
        reader.execute("COMMIT")
        self.look()
        self.assertEqual((self.holding(), self.store.untidy()), (set(), False))

    def test_the_journal_is_emptied_when_a_copy_cannot_be_cleared(self):
        page = self.page(body="Zebrawords")
        self.copy("v70")
        with base.mock.patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError("database or disk is full")):
            self.clear(page)
        self.assertEqual((self.holding(), self.store.untidy()), ({"v70"}, True))
        self.look()
        self.assertEqual((self.holding(), self.store.untidy()), (set(), False))

    def test_the_journal_goes_at_the_next_look_when_another_process_reads(self):
        page = self.page(body="Zebrawords")
        self.look()
        self.store.connection.execute("PRAGMA busy_timeout=50")
        reader = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM notes").fetchone()
        self.clear(page)
        self.assertNotEqual(self.holding(), set())
        reader.execute("COMMIT")
        self.computer.passes(.1)
        self.look()
        self.assertEqual(self.holding(), set())


class QuietTests(Disk):
    def quiet(self):
        before = self.files_now()
        for _ in range(24 * 12):
            self.computer.passes(1 / 24)
            self.look()
            self.assertEqual(self.files_now(), before)
        self.computer.off(1)                # and after a restart
        self.look()
        self.assertEqual(self.files_now(), before)

    def test_nothing_deleted_nothing_written(self):
        self.store.create_note(title="Page")
        self.look()
        self.quiet()

    def test_after_the_last_one_went_or_came_back(self):
        back, gone = self.page(), self.page()
        self.look()
        self.computer.passes(1)
        self.look()
        self.store.restore_note(back)
        self.clear(gone)
        self.look()
        self.assertEqual(self.store.untidy(), False)
        self.quiet()

    def test_with_a_copy_beside_the_library(self):
        """It still goes after its 30 days."""
        self.store.create_note(title="Page")
        name = self.copy("v70")
        self.look()
        self.quiet()
        self.assertEqual(self.store.copies(), [name])
        self.each_day(16)
        self.assertEqual(self.store.copies(), [name])
        self.each_day(1)
        self.assertEqual(self.store.copies(), [])
        self.look()
        self.quiet()

    def test_with_a_copy_that_is_no_library(self):
        """Nothing can be taken out of it: not tried for ever, and it goes after its days."""
        page = self.page()
        name = self.path.name + ".before-ink-x"
        (self.path.parent / name).write_bytes(b"not a library" * 999)
        self.look()
        self.clear(page)
        self.look()
        self.quiet()
        with redirect_stderr(io.StringIO()):
            self.each_day(17)
        self.assertEqual(self.store.copies(), [])


class CopyTests(Disk):
    def test_a_cleared_page_leaves_the_copies_too(self):
        page, stays = self.page(body="Zebrawords"), self.page(title="Stays", body="Quaggawords")
        copies = [self.copy("v70"), self.copy("ink")]
        self.assertLess({"v70", "ink"}, self.holding())
        self.clear(page)
        self.assertEqual(self.holding(), set())
        for name in copies:
            copy = sqlite3.connect(self.path.parent / name)
            self.assertEqual(copy.execute("SELECT id,body FROM notes").fetchall(), [(stays, "Quaggawords")])
            copy.close()

    def test_what_stopped_there_is_done_at_the_next_look(self):
        page = self.page(body="Zebrawords")
        self.look()
        name = self.copy("v70")
        other = sqlite3.connect(self.path.parent / name, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        real = sqlite3.connect
        with base.mock.patch.object(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": .05})):
            self.clear(page)
        self.assertEqual(self.holding(), {"v70"})
        other.execute("ROLLBACK")
        other.close()
        self.computer.passes(.1)
        self.look()
        self.assertEqual(self.holding(), set())

    def test_a_copy_is_removed_after_thirty_days_and_not_earlier(self):
        self.look()
        self.each_day(5)
        name = self.copy("files")
        self.look()
        self.each_day(29)
        self.assertEqual(self.store.copies(), [name])
        self.each_day(1)
        self.assertEqual(self.store.copies(), [])
        self.store._backup_before_v70_write("files")
        self.assertEqual(self.store.copies(), [], "made once, before the first such change")

    def test_a_clock_set_wrong_removes_no_copy(self):
        name = self.copy("deletions")
        self.look()
        self.computer.network = False
        self.computer.off(400)
        self.look()
        self.assertEqual(self.store.copies(), [name])


class IndexTests(Disk):
    def test_an_older_library_gets_it(self):
        with self.store.connection:
            self.store.connection.execute("DROP INDEX note_hierarchy_parent")
        above = self.store.create_note(title="Above").id
        below = self.store.create_note(title="Below", parent_id=above).id
        self.store.close()
        self.store = NotesStore(self.path)
        plan = " ".join(row[3] for row in self.store.connection.execute(
            "EXPLAIN QUERY PLAN DELETE FROM note_hierarchy WHERE parent_id=?", (above,)))
        self.assertIn("note_hierarchy_parent", plan)
        self.assertEqual(self.store.note_parents(), {below: above})


if __name__ == "__main__":
    unittest.main()
