# SPDX-License-Identifier: Apache-2.0
"""Decision 45: nothing the account holds is replaced without being kept, whatever kind of file it is (SQLite or not), wherever it
lies and however large it is. The courses of events of review 44: each one replaces the account's state on one device; what it
held must then be in a version, or the change is taken back. A change taken back once goes out the next time (45 c)."""
from __future__ import annotations

import contextlib
import json
import os
import random
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import began_anew_histories as histories  # noqa: E402
import db_shapes as shapes  # noqa: E402
import test_appdata_began_anew as rig  # noqa: E402

APP = rig.APP


def library_json(n: int, rng: random.Random, pad: int = 40) -> bytes:
    return json.dumps([{"id": i, "title": shapes.word(rng), "body": shapes.word(rng, pad)} for i in range(n)]).encode()


class Trainer(shapes.App):
    """300 cards that came with the app; the person's progress is in them (due, seen), nothing is added."""
    size, table, text, stamp = 0, "cards", "due", "due"

    def start(self, db):
        db.execute("CREATE TABLE cards(question,answer,due,seen)")
        shapes.many(db, "cards", [(f"question {n}", f"answer {n}", 0, 0) for n in range(300)])

    def add(self, db, rng, n):
        db.execute("UPDATE cards SET due=?, seen=seen+1 WHERE rowid IN (SELECT rowid FROM cards ORDER BY random() LIMIT ?)", (rng.getrandbits(20), 10 * max(n, 1)))

    def edit(self, db, rng):
        self.add(db, rng, 1)


class Kept(rig.BeganAnew):
    def setUp(self) -> None:
        super().setUp()
        self.rng = random.Random(7)

    def outcome(self, lib: str, before: dict) -> tuple[str, bool, int]:
        """B changed its folder; it is used, then b a b a sync. Whether B's change went out or was taken back, whether a version
        holds B's state before it, and how many notices there are."""
        account, mine = self.files(self.a), self.files(self.b)
        self.used(self.b)
        self.sync(self.b, self.a, self.b, self.a)
        target = self.b.target(APP)
        rows = self.b.appdata.versions(target)
        kept = any((place := Path(self.b.appdata.open_version(target, row["id"])) / lib).is_file() and place.read_bytes() == before[lib] for row in rows)
        went = "goes out" if self.files(self.a) == mine else "taken back" if self.files(self.b) == account else "other"
        return went, kept, sum(not row["seen"] for row in rows)

    def assertKept(self, lib: str, before: dict, *note) -> tuple[str, bool, int]:
        went, kept, told = out = self.outcome(lib, before)
        self.assertIn(went, ("goes out", "taken back"))
        if went == "goes out":
            self.assertTrue(kept, f"the account's state before was replaced on every device, and is in no version {note}")
        return out

    def given(self, files: dict) -> dict:
        for rel, data in files.items():
            self.put(self.a, rel, data)
        self.sync(self.a, self.b, self.a, self.b)
        return self.files(self.b)

    # -- libraries that are no SQLite database (S1)
    def test_json_small_reset(self):
        lib = "data/todo.json"
        self.given({lib: library_json(3, self.rng, 60), "config/settings.ini": b"[ui]\nsize=3\n"})
        self.put(self.b, lib, library_json(4, self.rng, 60))
        self.used(self.b)
        self.sync(self.b, self.a, self.b, self.a)
        before = self.files(self.b)
        self.put(self.b, lib, b"[]")
        self.assertKept(lib, before)

    def test_json_reset_to_defaults(self):
        lib = "data/notes.json"
        before = self.given({lib: library_json(40, self.rng), "config/settings.ini": b"[ui]\nsize=3\n"})
        self.put(self.b, lib, library_json(6, random.Random(1)))
        self.assertKept(lib, before)

    def test_json_beside_larger_file(self):
        lib = "data/notes.json"
        before = self.given({lib: library_json(20, self.rng), "data/thumbs.bin": self.rng.randbytes(30000), "config/settings.ini": b"[ui]\nsize=3\n"})
        self.put(self.b, lib, b"[]")
        self.assertKept(lib, before)

    def test_note_files_reset(self):
        files = {f"data/notes/{n}.md": shapes.word(self.rng, 300).encode() for n in range(4)}
        files.update({f"data/{n}.json": shapes.word(self.rng, 50).encode() for n in ("ui", "recent", "tags", "sync")})
        before = self.given({**files, "config/settings.ini": b"[ui]\nsize=3\n"})
        shutil.rmtree(self.b.target(APP).folder / "data/notes")
        self.put(self.b, "data/notes/welcome.md", b"# Welcome\n")
        self.assertKept("data/notes/0.md", before)

    def test_non_sqlite_database_reset(self):
        lib = "data/default.realm"
        before = self.given({lib: b"T-DB" + self.rng.randbytes(20000), "config/settings.ini": b"[ui]\nsize=3\n"})
        self.put(self.b, lib, b"T-DB" + self.rng.randbytes(1500))
        self.assertKept(lib, before)

    # -- SQLite resets that come back with about as many rows (S1)
    def progress(self, same_inode: bool) -> None:
        app = Trainer(1)
        at = self.start(app, tuple(rig.OTHERS)[:1], 3)
        for _ in range(4):
            shapes.change(at, app, self.rng, lambda db: app.add(db, self.rng, 3), "in place")
            self.used(self.b)
            self.sync(self.b, self.a)
        before = self.files(self.b)
        new = at.with_name("new")
        shapes.make(new, app, self.rng, False)
        at.write_bytes(new.read_bytes()) if same_inode else new.replace(at)
        new.unlink(missing_ok=True)
        self.assertKept(rig.DB, before)

    def test_preseeded_progress_reset(self):
        self.progress(False)

    def test_preseeded_progress_reset_same_inode(self):
        self.progress(True)

    def test_renewing_app_reset_with_sample_content(self):
        app = shapes.Notes(30)
        at = self.start(app, tuple(rig.OTHERS)[:1], 4, "anew")
        before = self.files(self.b)
        at.unlink()
        shapes.make(at, app, random.Random(9), False, more=40)
        self.assertKept(rig.DB, before)

    def test_notes_reset_with_sample_content(self):
        app = shapes.Notes(40)
        at = self.start(app, tuple(rig.OTHERS)[:1], 3)
        before = self.files(self.b)
        at.unlink()
        shapes.make(at, app, random.Random(9), False, more=45)
        self.assertKept(rig.DB, before)

    def test_small_library_the_person_empties(self):
        app = shapes.Tasks(3)
        at = self.start(app, tuple(rig.OTHERS)[:1], 3)
        before = self.files(self.b)
        shapes.change(at, app, self.rng, lambda db: db.execute(f"DELETE FROM {app.table}"), "in place")
        self.assertKept(rig.DB, before)

    def test_small_library_reset_in_the_same_inode(self):
        app = shapes.Tasks(3)
        at = self.start(app, tuple(rig.OTHERS)[:1], 3)
        before = self.files(self.b)
        new = at.with_name("new")
        shapes.make(new, app, self.rng, False)
        at.write_bytes(new.read_bytes())
        new.unlink()
        self.assertKept(rig.DB, before)

    def test_seeds_of_review_44(self):
        """The generator's own histories where rows went with no version: 46 (23 -> 12 rows, the same size, WAL), Cards 227, 279
        and 344 (300 cards made anew), 8 and 9 (3 rows or fewer, another file, other files stayed)."""
        for seed in (46, 227, 279, 344, 8, 9):
            with self.subTest(seed=seed):
                world = histories.World()
                world.setUp()
                try:
                    faults, log, _count = world.history(seed)
                finally:
                    world.tearDown()
                    world.doCleanups()
                self.assertEqual(faults, [], "\n".join(log))

    # -- ordinary use that a take-back would hold for ever (S2, 45 c)
    def migrate(self, at: Path) -> None:
        new = Path(f"{at}.new")
        with contextlib.closing(sqlite3.connect(at)) as old, contextlib.closing(sqlite3.connect(new, isolation_level=None)) as db:
            db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, title, body, at, tags)")
            for nid, title, body, t in old.execute("SELECT id,title,body,at FROM notes"):
                tags = ",".join(tag for (tag,) in old.execute("SELECT tag FROM tags WHERE note=?", (nid,)))
                db.execute("INSERT INTO notes VALUES(?,?,?,?,?)", (nid, title, body, t, tags))
            db.execute("CREATE TABLE version(n)")
            db.execute("INSERT INTO version VALUES(8)")
        os.replace(new, at)

    def tagged(self) -> Path:
        app = shapes.Notes(40)
        at = self.start(app, tuple(rig.OTHERS)[:1], 3)
        with contextlib.closing(sqlite3.connect(at, isolation_level=None)) as db:
            db.execute("CREATE TABLE tags(note, tag)")
            shapes.many(db, "tags", [(n, shapes.word(self.rng, 5)) for n in range(1, 41) for _ in range(2)])
        self.used(self.b)
        self.sync(self.b, self.a, self.b, self.a)
        return at

    def test_migration_goes_out_at_the_latest_the_second_time(self):
        at, went = self.tagged(), []
        while not went or went[-1][0] != "goes out" and len(went) < 2:      # the app migrates at each start until it is done
            before = self.files(self.b)
            self.migrate(at)
            went.append(self.assertKept(rig.DB, before))
        self.assertEqual(went[-1][0], "goes out", went)
        self.assertLessEqual(went[-1][2], 1, went)

    def test_vacuum_into_goes_out_at_the_latest_the_second_time(self):
        app = shapes.History(3000)
        at, went = self.start(app, tuple(rig.OTHERS)[:1], 3), []
        for _round in range(2):
            before = self.files(self.b)
            with contextlib.closing(sqlite3.connect(at, isolation_level=None)) as db:
                db.execute("DELETE FROM visits WHERE id IN (SELECT id FROM visits ORDER BY id LIMIT (SELECT count(*) * 6 / 10 FROM visits))")
                db.execute(f"VACUUM INTO '{at}.new'")
            os.replace(f"{at}.new", at)
            went.append(self.assertKept(rig.DB, before, _round))
        self.assertEqual(went[-1][0], "goes out", went)
        self.assertLessEqual(went[-1][2], 1, went)


for _name in [name for name in dir(rig.BeganAnew) if name.startswith("test") and name not in vars(Kept)]:
    setattr(Kept, _name, None)          # the rig's own tests run in their own file


if __name__ == "__main__":
    unittest.main()
