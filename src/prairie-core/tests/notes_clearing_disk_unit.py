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

    def test_remnants_from_before_go_once(self):
        self.store.connection.execute("PRAGMA secure_delete=OFF")       # as the library was kept until now
        note = self.store.create_note(title="Page", body="Zebrawords " * 2000)
        self.store.update_note(note.id, title="Page", body="short")
        self.store.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        self.assertEqual(self.holding(), {"notes.sqlite3"})
        self.look()
        self.assertEqual(self.holding(), set())
        self.assertEqual(self.store.get_note(note.id).body, "short")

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
