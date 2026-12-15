# SPDX-License-Identifier: Apache-2.0
"""An app that began anew in its folder while other files stayed: its database is made new (damaged, wiped, a failed update)
beside settings, cookies and logs that are as they were. Decision 43: the database says it by itself."""
from __future__ import annotations

import json
import os
import random
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_shapes as shapes  # noqa: E402
import test_appdata_one_state as one  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402

APP, DB = one.APP, "data/library.db"
OTHERS = {"config/settings.ini": b"[ui]\nsize=3\n", "data/cookies": b"made up cookies" * 9, "data/run.log": b"started\n" * 40}
STAYED = [(), tuple(OTHERS)[:1], tuple(OTHERS)]


class BeganAnew(one.OneStateTests):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(appdata, "MAX_FILE", 1 << 24)
        patch.start()
        self.addCleanup(patch.stop)
        self.rng = random.Random(5)

    def again(self) -> None:
        self.tearDown(); self.doCleanups(); self.setUp()

    def start(self, app: shapes.App, stayed=tuple(OTHERS), uses: int = 4, how: str = "in place", wal: bool = False) -> Path:
        """Both devices have a library with a person's work in it; the second one has used it a few times since."""
        for rel in stayed:
            self.put(self.a, rel, OTHERS[rel])
        at = self.put(self.a, DB, b"")
        shapes.make(at, app, self.rng, True, wal=wal)
        self.sync(self.a, self.b, self.a)
        mine = self.b.target(APP).folder / DB
        self.sync(self.b)
        for _ in range(uses):
            shapes.change(mine, app, self.rng, lambda db: (app.edit(db, self.rng), app.add(db, self.rng, 1)), how)
            self.used(self.b)
            self.sync(self.b, self.a)
        self.assertEqual(self.files(self.a), self.files(self.b))
        self.assertEqual(self.told() if stayed or app.size > 16 else [], [])
        return mine

    def told(self) -> list[dict]:
        return [row for row in self.b.appdata.versions(self.b.target(APP)) if not row["seen"]]

    def after(self) -> tuple[dict, dict]:
        before = self.files(self.a)
        self.used(self.b)
        self.sync(self.b, self.a, self.b, self.a)
        return before, self.files(self.a)

    def comes_back(self, holds: bytes | None = None) -> None:
        before, now = self.after()
        self.assertEqual(now, before, "a reset went to another device")
        self.assertEqual(self.files(self.b), before, "the account's data isn't back")
        self.assertEqual(len(self.told()), 1, "said once")
        if holds is not None:
            place = self.b.appdata.open_version(self.b.target(APP), self.told()[0]["id"])
            self.assertEqual((Path(place) / DB).read_bytes(), holds, "what was here isn't kept")

    def goes_on(self, kept: int | None, told: int) -> None:
        mine = self.files(self.b)
        before, now = self.after()
        self.assertEqual((now, self.files(self.b)), (mine, mine), "the change didn't arrive, or was taken back")
        # 45 f, g: ``kept`` counts the person's versions, and one without a notice is an automatic one now: where it was 1
        # without a notice, the state before is kept automatically. Whatever ``kept`` says, the state before is in a version
        # wherever the change lacks any of it (45 a): checked for every call, also where ``kept`` was None.
        rows = self.b.appdata.versions(self.b.target(APP))
        person = [row for row in rows if not row["automatic"]]
        self.assertEqual((len(person) if kept is not None else None, len(self.told())), (min(kept, told) if kept is not None else None, told))
        if before != mine:
            held = [{rel: (Path(place) / rel).read_bytes() if (Path(place) / rel).is_file() else None for rel in before}
                    for place in (self.b.appdata.open_version(self.b.target(APP), row["id"]) for row in rows)]
            self.assertIn(before, held, "the state before isn't kept (45 a)")

    def test_a_new_database(self) -> None:
        """With nothing in it, the app's own first rows, or a few new ones; whatever else stayed."""
        for name in ("Notes", "Tasks", "Feeds", "Keys", "Queue"):
            for stayed in STAYED:
                for more in (0, 3):
                    with self.subTest(app=name, stayed=len(stayed), more=more):
                        self.again()
                        at, app = self.start(app := shapes.APPS[name](min(shapes.APPS[name].size, 200)), stayed), app
                        at.unlink()
                        shapes.make(at, app, self.rng, False, more=more)
                        self.comes_back(at.read_bytes())

    def test_a_new_database_in_the_same_inode(self) -> None:
        at = self.start(app := shapes.Notes())
        new = at.with_name("new")
        shapes.make(new, app, self.rng, False, more=2)
        inode = at.stat().st_ino
        at.write_bytes(new.read_bytes()); new.unlink()
        self.assertEqual(at.stat().st_ino, inode)
        self.comes_back(at.read_bytes())

    def test_a_new_database_with_a_log(self) -> None:
        at = self.start(app := shapes.Feeds(size=200), wal=True)
        at.unlink()
        shapes.make(at, app, self.rng, False, wal=True, more=2)
        self.comes_back()

    def test_a_new_database_of_an_app_that_always_writes_a_new_file(self) -> None:
        """Its count says nothing, so nearly all has to be gone."""
        at = self.start(app := shapes.Feeds(size=200), how="anew")
        at.unlink()
        shapes.make(at, app, self.rng, False, more=3)
        self.comes_back(at.read_bytes())

    def test_the_damaged_one_lies_beside_it(self) -> None:
        at = self.start(app := shapes.Notes())
        at.rename(at.with_name("library.db.damaged"))
        shapes.make(at, app, self.rng, False)
        self.comes_back()

    def test_used_again_before_the_next_look(self) -> None:
        """It came back and is used: that is a change, and nothing is said again."""
        at = self.start(app := shapes.Notes())
        at.unlink(); shapes.make(at, app, self.rng, False)
        self.comes_back()
        shapes.change(at, app, self.rng, lambda db: app.add(db, self.rng, 1), "in place")
        self.after()
        self.assertEqual(self.files(self.a), self.files(self.b))
        self.assertEqual(len(self.told()), 1)

    def test_use_makes_no_notice(self) -> None:
        for name in shapes.APPS:
            for how in ("in place", "anew", "copy"):
                with self.subTest(app=name, how=how):
                    self.again()
                    at = self.start(app := shapes.APPS[name](min(shapes.APPS[name].size, 200)), how=how)
                    shapes.change(at, app, self.rng, lambda db: app.drop(db, self.rng, .3), how)
                    self.goes_on(0 if how == "in place" else None, 0)      # where another file takes its place, the state before may be kept
                    for _ in range(2):
                        shapes.change(at, app, self.rng, lambda db: app.all_of_them(db, self.rng), how)
                        self.goes_on(0 if how == "in place" else None, 0)

    def test_deleted_in_the_app(self) -> None:
        """The same database goes on, only most or all of what the person had is gone: it goes to the others, and the state
        before is a version that nobody is asked about."""
        for part in (.8, 1):
            with self.subTest(part=part):
                self.again()
                at = self.start(app := shapes.Feeds(size=200))
                shapes.change(at, app, self.rng, lambda db: app.drop(db, self.rng, part), "in place")
                self.goes_on(1, 0)

    def test_most_is_gone_in_an_app_that_writes_a_new_file(self) -> None:
        at = self.start(app := shapes.Feeds(size=200), how="anew")
        shapes.change(at, app, self.rng, lambda db: app.drop(db, self.rng, .7), "anew")
        self.goes_on(1, 1)

    def test_most_of_it_came_with_the_app(self) -> None:
        """A new database has nearly as much in it: a change, but the state before is kept, and said."""
        at = self.start(app := shapes.Cards())
        at.unlink(); shapes.make(at, app, self.rng, False)
        self.goes_on(1, 1)

    def test_a_small_one_with_nothing_else_left(self) -> None:
        """A library that was just started, beside one save: the app is installed again or its data deleted, once and again.
        What it looks like the second time is no habit of the app that writes new files."""
        def deleted(folder: Path) -> None:
            shutil.rmtree(folder / "data")

        def installed_again(folder: Path) -> None:
            aside = folder.rename(folder.with_name("removed"))      # so that the new folder can't get the old one's inode
            folder.mkdir()
            shutil.rmtree(aside)
        for app in (shapes.Tasks(1), shapes.Counter(3), shapes.Prefs(6)):
            for first, second in ((installed_again, deleted), (deleted, deleted), (deleted, installed_again)):
                for more in ((0, 0), (1, 0), (1, 1)):
                    with self.subTest(app=type(app).__name__, first=first.__name__, second=second.__name__, more=more):
                        self.again()
                        self.put(self.a, "data/saves/1", b"level 9")
                        at = self.start(app, (), uses=0)
                        before = self.files(self.a)
                        for turn, (what, rows) in enumerate(zip((first, second), more)):
                            what(at.parents[1])
                            at.parent.mkdir()
                            shapes.make(at, app, self.rng, False, more=rows)
                            if not turn:
                                self.assertEqual(self.after()[1], before, "a reset went to another device")
                                self.assertEqual(self.files(self.b), before, "the account's data isn't back")
                                continue
                            # 45 c: taken back once. The same again, with nothing sent in between, goes out, without
                            # another notice; the account's state it replaces is kept (45 a).
                            mine = self.files(self.b)
                            self.assertEqual((self.after()[1], self.files(self.b)), (mine, mine), "taken back twice")
                            held = [{rel: (Path(place) / rel).read_bytes() if (Path(place) / rel).is_file() else None for rel in before}
                                    for place in (self.b.appdata.open_version(self.b.target(APP), row["id"]) for row in self.b.appdata.versions(self.b.target(APP)))]
                            self.assertIn(before, held, "the account's state isn't kept (45 a)")
                        # the one notice; with more == (0, 0) the state it told of is what went out the second time, so it
                        # is the account's state and listed no more
                        self.assertEqual(len(self.told()), 0 if more == (0, 0) else 1)

    def test_begun_anew_again_after_the_other_one_sent(self) -> None:
        """45 c, k: a state is taken back at most once, and only that state. After a new start here was taken back, the other
        device sends a change; a new start here again would replace that new state, which was never taken back: it comes back,
        with a word (began_anew_histories, the other one ahead: 13 of 450 went out with a second notice)."""
        for more in (0, 1):
            with self.subTest(more=more):
                self.again()
                at = self.start(app := shapes.Notes())
                at.unlink(); shapes.make(at, app, self.rng, False)
                self.comes_back()
                theirs = self.a.target(APP).folder / DB
                shapes.change(theirs, app, self.rng, lambda db: app.add(db, self.rng, 2), "in place")
                self.used(self.a)
                self.sync(self.a)
                at.unlink(); shapes.make(at, app, self.rng, False, more=more)
                told = {row["id"] for row in self.told()}
                before, now = self.after()
                self.assertEqual((now, self.files(self.b)), (before, before), "a second new start over a state sent meanwhile went out")
                self.assertLessEqual(len({row["id"] for row in self.told()} - told), 1)

    def test_a_small_one_never_counts(self) -> None:
        """Beside files that stayed nobody can tell: a change, and the state before is there, without a word."""
        for name in ("Counter", "Prefs"):
            with self.subTest(app=name):
                self.again()
                at = self.start(app := shapes.APPS[name](min(shapes.APPS[name].size, 200)), uses=2)
                at.unlink(); shapes.make(at, app, self.rng, False, more=app.size)
                self.goes_on(1, 0)

    def test_a_small_one_lost_the_little_there_was(self) -> None:
        """Most of its rows are the app's own, so most are in the new one, too: the one note goes, but not without a trace."""
        at = self.start(app := shapes.Tasks(1), uses=0)
        at.unlink(); shapes.make(at, app, self.rng, False)
        self.goes_on(1, 0)

    def test_a_small_one_that_is_always_a_new_file_and_goes_on(self) -> None:
        """Everything that was in it is in the new file, too: no app that begins anew does that, so it is known the first time."""
        at = self.start(app := shapes.Prefs(), (), uses=0)
        for what in (lambda db: app.add(db, self.rng, 1), lambda db: app.all_of_them(db, self.rng), lambda db: app.all_of_them(db, self.rng)):
            shapes.change(at, app, self.rng, what, "anew")
            self.goes_on(0, 0)

    def test_a_part_goes_with_another_file(self) -> None:
        """More than half of it came with the app, and the rest was the person's: a change, and the state before is there."""
        at = self.start(app := shapes.Tasks(8), uses=0)
        at.unlink(); shapes.make(at, app, self.rng, False)
        self.goes_on(1, 0)

    def test_a_small_one_emptied_in_the_app(self) -> None:
        at = self.start(app := shapes.Prefs(), uses=1)
        shapes.change(at, app, self.rng, lambda db: app.drop(db, self.rng, 1), "in place")
        self.goes_on(1, 0)

    def test_settings_were_all_there_was(self) -> None:
        """Installed again, opened, and the app wrote its settings file: the account's settings come back."""
        name = appdata.SETTINGS_KEYFILES[0]
        self.put(self.a, name, b"[ui]\nsize=3\n")
        self.sync(self.a, self.b, self.a)
        before, folder = self.files(self.a), self.b.target(APP).folder
        aside = folder.rename(folder.with_name("removed"))
        self.put(self.b, name, b"[ui]\nsize=1\n")
        shutil.rmtree(aside)
        self.assertEqual((self.after()[1], self.files(self.b)), (before, before))
        self.assertEqual(len(self.told()), 1)
        self.put(self.b, name, b"[ui]\nsize=5\n")
        self.assertEqual(self.after()[1], self.files(self.b))
        self.assertEqual((self.files(self.b)[name], len(self.told())), (b"[ui]\nsize=5\n", 1), "a change of the settings is one")

    def test_a_habit_that_was_none(self) -> None:
        """A new file was taken for the app's way of saving; then the app writes into it."""
        at = self.start(app := shapes.Notes(), uses=1, how="anew")
        renews = lambda: self.b.appdata.info(APP).get("renews") or {}      # noqa: E731
        self.assertIn(DB, renews())
        shapes.change(at, app, self.rng, lambda db: app.add(db, self.rng, 1), "in place")
        self.after()
        self.assertNotIn(DB, renews())

    def test_a_small_one_alone_that_is_always_a_new_file(self) -> None:
        """Nothing else tells, so the first two times it counts as begun anew; from then on it is known to be saved like that."""
        at = self.start(app := shapes.Counter(), (), uses=2, how="anew")
        told = len(self.told())
        for _ in range(3):
            shapes.change(at, app, self.rng, lambda db: app.all_of_them(db, self.rng), "anew")
            self.goes_on(None, told)

    def test_histories(self) -> None:
        """began_anew_histories.py; LUMA_ANEW_SEEDS: how many."""
        from began_anew_histories import run
        for seed in range(int(os.environ.get("LUMA_ANEW_SEEDS", "8"))):
            with self.subTest(seed=seed):
                _seed, faults, log, _count = run(seed)
                self.assertEqual(faults, [], "\n".join(log))

    def test_a_library_that_is_no_database(self) -> None:
        for name in ("data/library.json", "data/library.txt"):
            with self.subTest(name=name):
                self.again()
                self.start(shapes.Counter(), uses=0)
                self.put(self.a, name, json.dumps([shapes.word(self.rng, 40) for _ in range(60)]).encode())
                self.sync(self.a, self.b)
                self.put(self.b, name, b'["welcome"]')
                self.goes_on(1, 1)
                self.put(self.b, "data/run.log", b"started\n")
                self.after()
                self.assertEqual(len([row for row in self.b.appdata.versions(self.b.target(APP)) if not row["automatic"]]), 1, "a log that is begun anew says nothing")    # 45 f


for name in dir(one.OneStateTests):
    if name.startswith("test_"):
        setattr(BeganAnew, name, None)          # they run in their own file

if __name__ == "__main__":
    unittest.main()
