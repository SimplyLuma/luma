# SPDX-License-Identifier: Apache-2.0
"""What another device sends never takes this device's data without a version of it kept first, and the state of an app
that a version before this one installed again isn't applied: that device gets the data back."""
from __future__ import annotations

import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_gone  # noqa: E402
import test_appdata_installed_again as again  # noqa: E402
from luma_connect_sync import appdata  # noqa: E402
from luma_connect_sync.sync import Sync  # noqa: E402

APP, NOTE, OTHER, WORK, OLD = again.test_appdata_gone.APP, again.NOTE, again.OTHER, again.WORK, again.OLD
CONFIG = "config/settings.ini"
ALL = {**OLD, CONFIG: "size=12"}


def database(path: Path, rows: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS n(t TEXT)")
    for number in range(rows):
        db.execute("INSERT INTO n VALUES(?)", (f"row {number}",))
    db.close()


def count(path: Path) -> int:
    db = sqlite3.connect(path)
    try:
        return db.execute("SELECT COUNT(*) FROM n").fetchone()[0]
    finally:
        db.close()


class Tests(test_appdata_gone.GoneTests):
    """``a`` runs a version that sends what is in an app's new folder, ``b`` this one."""

    def setUp(self) -> None:
        super().setUp()
        self.put(self.a, CONFIG, ALL[CONFIG])
        self.put(self.a, WORK, "first work")
        self.sync(self.a, self.b, self.a)
        self.old(self.a)
        self.put(self.b, WORK, OLD[WORK])           # a change that leaves the other files as they are
        self.sync(self.b, self.a)
        self.assertEqual((self.files(self.a), self.files(self.b)), (ALL, ALL))

    def old(self, device) -> None:
        data, save = device.appdata, device.engine.save

        def publish(label, name, value, **more):
            if name == "head":
                value = {key: one for key, one in value.items() if key not in ("own", "again")}
            return save(label, name, value, **more)
        for what, name, with_ in ((data, "_installed_again", lambda *_a: False), (data, "_away", lambda *_a: False),
                                  (data, "compare", lambda *_a: appdata.Compared()), (device.engine, "save", publish)):
            patch = mock.patch.object(what, name, with_)
            patch.start()
            self.addCleanup(patch.stop)

    def again(self, files: dict[str, str]) -> None:
        self.folder.rename(self.folder.with_name(f"gone{time.monotonic_ns()}"))
        self.folder.mkdir()
        for name, text in files.items():
            self.put(self.a, name, text)

    def head(self) -> str:
        self.b.engine.fetch(self.b.target(APP).zone)
        return self.b.engine.get(self.b.target(APP).zone, "head")[1]["snapshot"]

    def settled(self) -> None:
        self.sync(self.a, self.b, self.a, self.b)
        head = self.head()
        self.sync(self.a, self.b, self.a, self.b)
        self.assertEqual(self.head(), head, "they go on sending")

    def cards(self) -> list[dict]:
        return self.b.local.get("conflicts", [])

    # -- started over
    def test_installed_again_on_an_earlier_version(self) -> None:
        for files in ({}, {NOTE: "", WORK: ""}, {"data/first-start": "x"}, {CONFIG: "size=10"}, {CONFIG: "size=10", WORK: "new"},
                      {NOTE: "", OTHER: "", WORK: "", CONFIG: "size=10", "data/more": "x"}):
            with self.subTest(files):
                self.b.local.put("conflicts", [])
                self.again(files)
                self.sync(self.a)
                self.settled()
                self.assertEqual((self.files(self.a), self.files(self.b)), (ALL, ALL))
                kept = self.kept(self.b)
                for text in filter(None, files.values()):
                    self.assertIn(text, kept, "what the other device had isn't kept")
                card, = self.cards()
                self.assertEqual((card["app"], card["from"], card["lost"]), (APP, "Desktop", True))

    def test_both_changed(self) -> None:
        self.again({CONFIG: "size=10"})
        self.sync(self.a)
        self.put(self.b, NOTE, "note 2")
        self.settled()
        self.assertEqual((self.files(self.a), self.files(self.b)), ({**ALL, NOTE: "note 2"},) * 2)

    def test_the_app_is_used_again_before_its_data_is_back(self) -> None:
        """The earlier version merges: its newer files stay beside the ones it gets. What they replace is kept."""
        self.again({CONFIG: "size=10", WORK: "none"})
        self.sync(self.a, self.b)
        self.put(self.a, WORK, "begun")
        self.settled()
        self.assertEqual((self.files(self.a), self.files(self.b)), ({**ALL, WORK: "begun"},) * 2)
        self.assertIn(ALL[WORK], self.kept(self.b))

    def test_it_is_used_with_its_data_back(self) -> None:
        self.again({CONFIG: "size=10", WORK: "none"})
        self.sync(self.a, self.b, self.a)
        for number in range(3):
            self.put(self.a, WORK, f"years of work and {number}")
            (self.folder / OTHER).unlink(missing_ok=True)
            self.settled()
            want = {CONFIG: ALL[CONFIG], NOTE: ALL[NOTE], WORK: f"years of work and {number}"}
            self.assertEqual((self.files(self.a), self.files(self.b)), (want, want))
        self.assertEqual(len(self.cards()), 1)

    def test_deleted_by_an_earlier_version(self) -> None:
        """It took a folder that is empty for deletions and merged them with a change from here."""
        self.put(self.b, WORK, "more work")
        self.sync(self.b)
        self.again({})
        self.settled()
        self.assertEqual((self.files(self.a), self.files(self.b)), ({**ALL, WORK: "more work"},) * 2)
        self.put(self.b, WORK, "still more")
        self.sync(self.b)
        (self.folder / NOTE).unlink()               # one file, by the person: that is no such merge, but what goes is kept
        self.settled()
        want = {name: text for name, text in {**ALL, WORK: "still more"}.items() if name != NOTE}
        self.assertEqual((self.files(self.a), self.files(self.b)), (want, want))
        self.assertIn(ALL[NOTE], self.kept(self.b))

    def test_one_database(self) -> None:
        """Its name stays and it may be as large: the header says that it is another one. Used again meanwhile, it stays."""
        path = "data/lib.db"
        for device in (self.a, self.b):
            for name in ALL:
                (device.target(APP).folder / name).unlink()
        database(self.b.target(APP).folder / path, 9)
        self.sync(self.b, self.a, self.b)
        here, there = (one.target(APP).folder / path for one in (self.b, self.a))
        for used in (False, True):
            with self.subTest(used=used):
                self.again({})
                database(there, 2)
                self.assertEqual(there.stat().st_size, here.stat().st_size)
                self.sync(self.a, self.b)
                self.assertEqual(count(here), 9)
                if used:                        # at once: the data comes back; later, it is what this device's person uses
                    time.sleep(.01)
                    database(there, 1)
                    self.sync(self.a, self.b, self.a)
                    self.assertEqual((count(here), count(there)), (9, 9))
                    self.again({})
                    database(there, 2)
                    self.sync(self.a, self.b)
                    database(there, 1)
                    info = self.b.appdata.info(APP)
                    self.b.appdata.set_info(APP, sent_back={**info["sent_back"], "at": time.time() - 4000})
                self.settled()
                self.assertEqual((count(here), count(there)), (3, 3) if used else (9, 9))
        kept = [count(one) for one in self.b.appdata.versions_root.rglob("lib.db")]
        self.assertIn(9, kept)
        label = next(v["label"] for v in self.b.appdata.kept_versions(APP) if count(self.b.appdata.versions_root / APP / v["label"] / path) == 9)
        self.b.appdata.use_version(self.b.target(APP), label)
        self.settled()
        self.assertEqual((count(here), count(there)), (9, 9))

    def tree(self, device) -> dict[str, bytes]:
        return {path.relative_to(device.target(APP).folder).as_posix(): path.read_bytes() for path in device.target(APP).folder.rglob("*") if path.is_file()}

    def keys(self, device, made: bytes, rows: int = 1) -> None:
        """A small database written once, as an app makes it at its first start: as many changes each time, not the same content."""
        path = device.target(APP).folder / "data/key4.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        db = sqlite3.connect(path, isolation_level=None)
        db.execute("CREATE TABLE k(t BLOB)")
        for _number in range(rows):
            db.execute("INSERT INTO k VALUES(?)", (made,))
        db.close()

    def test_most_files_come_with_the_app(self) -> None:
        """A browser engine's folder: what it writes first is the same each time, and the person's data are in a few files without a database."""
        same = {f"data/engine/{number}": f"engine {number}" for number in range(9)}
        for name, text in {**same, "data/leveldb/3.log": "years of work" * 9, "data/leveldb/LOG": "opened on Monday"}.items():
            self.put(self.a, name, text)
        for name in (NOTE, OTHER):
            (self.folder / name).unlink()
        self.keys(self.a, b"a" * 32)
        self.settled()
        want = self.tree(self.b)
        for number in range(2):
            with self.subTest(number):
                self.again({**same, CONFIG: ALL[CONFIG], "data/leveldb/3.log": "welcome", "data/leveldb/LOG": f"opened on Tuesday {number}"})
                self.keys(self.a, b"b%d" % number * 16)
                self.settled()
                self.assertEqual((self.tree(self.a), self.tree(self.b)), (want, want))
                self.assertEqual(len(self.cards()), 1 + number)

    def test_its_empty_database_is_the_same_each_time(self) -> None:
        self.keys(self.a, b"empty")
        self.settled()
        want = self.tree(self.b)
        self.b.appdata.set_info(APP, lasting=False)     # an app that writes all of its files at each use
        time.sleep(.01)
        self.again({})
        self.keys(self.a, b"empty")
        self.settled()
        self.assertEqual((self.tree(self.a), self.tree(self.b), len(self.cards())), (want, want, 1))

    def test_one_of_its_databases_went_on(self) -> None:
        """Used for an hour with what it began: a database that is written once doesn't hold it back."""
        self.keys(self.a, b"a" * 32)
        there, here = (one.target(APP).folder / "data/lib.db" for one in (self.a, self.b))
        database(there, 9)
        self.settled()
        self.again({})
        self.keys(self.a, b"b" * 32)
        database(there, 2)
        self.sync(self.a, self.b)
        self.assertEqual(count(here), 9)
        info = self.b.appdata.info(APP)
        self.b.appdata.set_info(APP, sent_back={**info["sent_back"], "at": time.time() - 4000})
        self.again({})
        self.keys(self.a, b"b" * 32)
        database(there, 2)
        database(there, 1)
        self.sync(self.a, self.b)
        self.settled()
        self.assertEqual((count(here), count(there)), (3, 3))

    def test_one_database_with_as_many_changes(self) -> None:
        """An app whose database keeps a log: its number of changes hardly grows."""
        here, there = (one.target(APP).folder / "data/lib.db" for one in (self.b, self.a))

        def write(path: Path, texts: list[str]) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(path, isolation_level=None)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS n(t TEXT)")
            db.execute("BEGIN")
            db.executemany("INSERT INTO n VALUES(?)", [(text,) for text in texts])
            db.execute("COMMIT")
            db.close()
            data = bytearray(path.read_bytes())
            data[24:28] = (2).to_bytes(4, "big")
            path.write_bytes(data)
        for device in (self.a, self.b):
            for name in ALL:
                (device.target(APP).folder / name).unlink()
        write(there, [f"years of work {number}" * 50 for number in range(200)])
        self.settled()
        time.sleep(.01)
        write(there, ["one more"])
        self.settled()
        self.assertEqual((count(here), self.cards()), (201, []))
        self.again({})
        write(there, ["welcome"])
        self.settled()
        self.assertEqual((count(here), count(there), len(self.cards())), (201, 201, 1))

    def test_an_ordinary_change_of_a_database(self) -> None:
        for device in (self.b, self.a):
            database(device.target(APP).folder / "data/lib.db", 3)
            self.settled()
        self.assertEqual([count(one.target(APP).folder / "data/lib.db") for one in (self.a, self.b)], [6, 6])
        self.assertEqual(self.cards(), [])

    def test_stopped_anywhere(self) -> None:
        """Whatever the pass that refuses the state is stopped at, the next one ends the same."""
        for name in ("_keep_state", "snapshot", "publish", "_keep_base"):
            for after in (False, True):
                with self.subTest(name, after=after):
                    self.b.local.put("conflicts", [])
                    self.again({CONFIG: f"size={name}{after}"})
                    self.sync(self.a)
                    real = getattr(self.b.appdata, name)

                    def stopped(*args, real=real, after=after, **more):
                        if after:
                            real(*args, **more)
                        raise KeyboardInterrupt
                    with mock.patch.object(self.b.appdata, name, stopped), self.assertRaises(KeyboardInterrupt):
                        self.b.appdata.sync_app(self.b.target(APP), quiet=True)
                    self.assertEqual(self.files(self.b), ALL)
                    self.settled()
                    self.assertEqual((self.files(self.a), self.files(self.b)), (ALL, ALL))
                    self.assertEqual(len(self.cards()), 1)

    # -- what isn't
    def test_deletions_and_changes_arrive(self) -> None:
        for changes in ({NOTE: None}, {OTHER: None, WORK: "more work"}, {WORK: "x"}, {"data/new": "new", CONFIG: "size=14"}):
            with self.subTest(changes):
                want = self.files(self.b)
                for name, text in changes.items():
                    if text is None:
                        (self.folder / name).unlink()
                        del want[name]
                    else:
                        self.put(self.a, name, text)
                        want[name] = text
                self.settled()
                self.assertEqual((self.files(self.a), self.files(self.b)), (want, want))
                self.assertEqual(self.cards(), [])

    def test_most_of_it_deleted(self) -> None:
        """Applied, but what goes is kept first, also when the update is stopped."""
        for name in (NOTE, OTHER, WORK):
            (self.folder / name).unlink()
        self.sync(self.a)
        order = []
        keep, sync = self.b.appdata._keep_state, appdata.os.rename

        def rename(old, new):
            order.append("swap" if Path(new) == self.b.target(APP).folder else "other")
            return sync(old, new)
        with mock.patch.object(self.b.appdata, "_keep_state", lambda *args: (keep(*args), order.append("kept"))), \
                mock.patch.object(appdata.os, "rename", rename):
            self.sync(self.b)
        self.assertLess(order.index("kept"), order.index("swap"))
        self.assertEqual(self.files(self.b), {CONFIG: ALL[CONFIG]})
        self.assertEqual(self.kept(self.b), sorted(OLD.values()))
        label = self.b.appdata.kept_versions(APP)[0]["label"]
        self.b.appdata.use_version(self.b.target(APP), label)
        self.settled()
        self.assertEqual((self.files(self.a), self.files(self.b)), (ALL, ALL))

    def test_no_room_to_keep_it(self) -> None:
        for name in (NOTE, OTHER, WORK):
            (self.folder / name).unlink()
        self.sync(self.a)
        with mock.patch.object(appdata.shutil, "copy2", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            self.b.appdata.sync_app(self.b.target(APP), quiet=True)
        self.assertEqual(self.files(self.b), ALL)
        self.sync(self.b)
        self.assertEqual((self.files(self.b), self.kept(self.b)), ({CONFIG: ALL[CONFIG]}, sorted(OLD.values())))

    def test_an_app_that_writes_all_its_files_each_time(self) -> None:
        """Also with new names: nothing tells a change from a new start, so it is applied, and what goes is kept."""
        for device in (self.a, self.b):
            for name in ALL:
                (device.target(APP).folder / name).unlink()
        for number in range(4):
            user = (self.a, self.b)[number % 2]
            for path in (user.target(APP).folder / "data").glob("log*"):
                path.unlink()
            self.put(user, "data/save", f"save {number}")
            self.put(user, f"data/log{number}", "log" * 100)
            self.settled()
            self.assertEqual(self.files(self.a), {"data/save": f"save {number}", f"data/log{number}": "log" * 100})
            self.assertEqual(self.files(self.b), self.files(self.a))
        self.assertEqual(self.cards(), [])

    def test_how_many_of_them_stay(self) -> None:
        """The five newest and the largest, and no more than the app may take in the account."""
        for device in (self.a, self.b):
            for name in ALL:
                (device.target(APP).folder / name).unlink()
        self.settled()
        texts = [f"save {number}" + "x" * (500 if number == 2 else 50) for number in range(10)]

        def saved() -> list[str]:
            for text in texts:
                self.put(self.a, "data/save", text)
                self.settled()
            return [text for text in texts if text in self.kept(self.b)]
        self.assertEqual(saved(), [texts[2], *texts[4:9]])
        with mock.patch.object(appdata, "BUDGET", 700):
            self.assertEqual(saved()[-2:], texts[7:9])
            self.assertLessEqual(sum(map(len, saved())), 700)
            self.assertIn(texts[2], self.kept(self.b))

    def test_files_that_came_with_the_app_dont_count(self) -> None:
        for device in (self.a, self.b):
            for number in range(9):
                self.put(device, f"data/template{number}", "as installed")
                appdata.os.utime(device.target(APP).folder / f"data/template{number}", ns=(10 ** 9, 10 ** 9))
        self.settled()
        before = self.files(self.b)
        self.again({f"data/template{number}": "as installed" for number in range(9)})
        for number in range(9):
            appdata.os.utime(self.folder / f"data/template{number}", ns=(10 ** 9, 10 ** 9))
        self.sync(self.a)
        self.settled()
        self.assertEqual((self.files(self.a), self.files(self.b)), (before, before))

    def test_this_device_was_away(self) -> None:
        """Every file was changed on the other one since, one after the other: that is work, not a new start."""
        for number, name in enumerate(ALL):
            self.put(self.a, name, f"later {number}")
            self.sync(self.a)
        self.settled()
        want = {name: f"later {number}" for number, name in enumerate(ALL)}
        self.assertEqual((self.files(self.a), self.files(self.b), self.cards()), (want, want, []))
        self.assertEqual(self.kept(self.b), sorted(ALL.values()))

    def test_the_older_files_are_deleted(self) -> None:
        for number in range(20):
            self.put(self.b, f"data/n{number}", f"n {number}")
        self.settled()
        for name in ALL:
            (self.folder / name).unlink()
        self.settled()
        want = {f"data/n{number}": f"n {number}" for number in range(20)}
        self.assertEqual((self.files(self.a), self.files(self.b), self.cards()), (want, want, []))
        self.assertEqual(self.kept(self.b), sorted(ALL.values()))

    def test_both_changed_a_database(self) -> None:
        here, there = (one.target(APP).folder / "data/lib.db" for one in (self.b, self.a))
        database(there, 4)
        self.settled()
        for name in ALL:
            (self.folder / name).unlink()
            self.settled()
        database(here, 5)
        time.sleep(.01)
        database(there, 3)
        self.sync(self.a)
        self.settled()
        self.assertEqual((count(here), count(there), self.cards()), (7, 7, []))
        self.assertIn(9, [count(one) for one in self.b.appdata.versions_root.rglob("lib.db")])

    def test_a_smaller_file_with_the_data_back(self) -> None:
        self.again({CONFIG: "size=10"})
        self.settled()
        self.put(self.a, NOTE, "note written since")
        self.put(self.a, CONFIG, "s")
        self.settled()
        want = {**ALL, NOTE: "note written since", CONFIG: "s"}
        self.assertEqual((self.files(self.a), self.files(self.b)), (want, want))

    def test_moved_or_only_touched(self) -> None:
        (self.folder / "data").rename(self.folder / "vault")
        self.settled()
        want = {name.replace("data/", "vault/"): text for name, text in ALL.items()}
        self.assertEqual((self.files(self.a), self.files(self.b), self.cards()), (want, want, []))
        for name in want:
            appdata.os.utime(self.folder / name)
        self.settled()
        self.assertEqual((self.files(self.a), self.files(self.b), self.cards()), (want, want, []))

    def test_copied_and_then_changed(self) -> None:
        """The folder put back from a copy without its dates, a database in it, and one file edited: nobody began anew."""
        self.keys(self.a, b"a" * 32)
        self.settled()
        time.sleep(.01)
        for name in (*ALL, "data/key4.db"):
            appdata.os.utime(self.folder / name)
        self.put(self.a, NOTE, "written since")
        self.settled()
        got = self.tree(self.b)
        self.assertEqual((got[NOTE], self.tree(self.a), self.cards()), (b"written since", got, []))

    def test_a_log_begins_anew(self) -> None:
        for name in (NOTE, OTHER, WORK):
            (self.folder / name).unlink()
        self.put(self.a, "data/log", "log" * 1000)
        self.settled()
        self.put(self.a, CONFIG, "size=14")
        self.put(self.a, "data/log", "log")
        self.settled()
        want = {CONFIG: "size=14", "data/log": "log"}
        self.assertEqual((self.files(self.a), self.files(self.b), self.cards()), (want, want, []))

    def test_again_a_day_later(self) -> None:
        for _ in range(2):
            self.again({CONFIG: "size=10", WORK: "none"})
            self.settled()
            self.assertEqual((self.files(self.a), self.files(self.b)), (ALL, ALL))
            self.b.appdata.set_info(APP, sent_back={**self.b.appdata.info(APP)["sent_back"], "at": time.time() - 86400})

    def test_this_cpus_own_files(self) -> None:
        """The other one's manifest carries them along: without any other file it is empty all the same."""
        plugin = self.b.target(APP).folder / "data/plugin.so"
        plugin.write_bytes(b"\x7fELF\x02\x01\x01" + bytes(11) + b"\x3e\x00" + bytes(100))
        with mock.patch.object(self.b.appdata, "arch", "x86_64"), mock.patch.object(self.a.appdata, "arch", "aarch64"):
            self.settled()
            self.put(self.b, WORK, "more work")
            self.settled()
            self.assertFalse((self.folder / "data/plugin.so").exists())
            self.again({})
            self.settled()
        self.assertTrue(plugin.exists())
        self.assertEqual({name: text for name, text in self.files(self.b).items() if name != "data/plugin.so"}, {**ALL, WORK: "more work"})
        self.assertEqual(self.files(self.a), {**ALL, WORK: "more work"})

    def test_a_long_name(self) -> None:
        self.b.appdata.device_name = "\U0001f9ca" * 90
        self.again({CONFIG: "size=10"})
        self.sync(self.a)
        _version, head = self.b.engine.get(self.b.target(APP).zone, "head")
        self.settled()
        self.assertEqual(self.files(self.b), ALL)
        self.assertEqual(appdata.short_name("\U0001f9ca" * 90), "\U0001f9ca" * 30)
        (self.folder / NOTE).unlink()
        self.settled()
        self.assertIn(ALL[NOTE], self.kept(self.b))

    def test_the_only_copy_stays(self) -> None:
        """Whatever is kept later: files that are in no newer version and not in the folder are there for 30 days."""
        for number in range(20):
            self.put(self.a, f"data/n{number}", f"n {number}")
        self.settled()
        for number in range(20):
            (self.folder / f"data/n{number}").unlink()
        for name in (NOTE, OTHER, WORK):
            (self.folder / name).unlink()
        self.settled()
        for number in range(8):
            self.put(self.a, CONFIG, f"size={number}" * 99)
            self.settled()
        for number in range(20):
            self.assertIn(f"n {number}", self.kept(self.b))

    # -- more devices
    def test_deleted_before_a_device_was_back(self) -> None:
        """The data sent again lacks what was deleted before: that doesn't come back from a device that was away."""
        c = self.device("Studio")
        self.joined(self.b, c)
        self.sync(c, self.b)
        (self.b.target(APP).folder / NOTE).unlink()
        self.sync(self.b, self.a)
        self.again({CONFIG: "size=10"})
        self.settled()
        self.sync(c, self.a, self.b, c)
        want = {name: text for name, text in ALL.items() if name != NOTE}
        self.assertEqual([self.files(one) for one in (self.a, self.b, c)], [want] * 3)

    def test_a_device_was_away_for_long(self) -> None:
        c = self.device("Studio")
        self.joined(self.b, c)
        self.sync(c, self.b)
        for number in range(40):
            self.put(self.b, (NOTE, OTHER, WORK, CONFIG)[number % 4], f"later {number}")
            self.sync(self.b)
        self.sync(c, self.b, c)
        self.assertEqual(self.files(c), self.files(self.b))
        self.assertEqual(sorted(self.files(c).values()), [f"later {number}" for number in range(36, 40)])
        self.assertEqual(self.cards(), [])

    def test_the_person_emptied_it_on_this_version(self) -> None:
        c, d = (self.device(name) for name in ("Studio", "Tablet"))
        for device in (c, d):
            self.joined(self.b, device)
            self.sync(device)
        self.sync(self.b)
        for name in ALL:
            (c.target(APP).folder / name).unlink()
        self.sync(c, self.b)
        self.assertEqual(self.files(self.b), {})
        self.put(c, "data/new", "begun anew")
        self.sync(c, d, self.b)                     # d was away for the first of the two
        self.assertEqual((self.files(d), self.files(self.b)), ({"data/new": "begun anew"},) * 2)
        self.assertEqual(sorted(self.kept(d)), sorted(ALL.values()))
        self.assertEqual(self.cards(), [])

    def test_two_devices_refuse_it(self) -> None:
        c = self.device("Studio")
        self.joined(self.b, c)
        self.sync(c)
        self.put(c, WORK, "more work")
        self.sync(c, self.b, self.a)
        self.again({CONFIG: "size=10"})
        self.sync(self.a)
        for device in (self.b, c):
            device.engine.fetch(device.target(APP).zone)
        with mock.patch.object(c.engine, "fetch"):      # it saw the state before the other one answered
            self.sync(self.b)
            with self.assertRaises(appdata.SnapshotAborted):
                c.appdata.sync_app(c.target(APP), quiet=True)
        self.sync(c, self.b, self.a, c)
        self.settled()
        self.assertEqual([self.files(one) for one in (self.a, self.b, c)], [{**ALL, WORK: "more work"}] * 3)

    def test_the_one_that_refuses_it_was_away(self) -> None:
        """It sends an older state again: what a third device did since stays."""
        c = self.device("Studio")
        self.joined(self.b, c)
        self.sync(c, self.b)
        self.put(c, NOTE, "note 2")
        self.put(c, "data/new", "new")
        self.sync(c, self.a)
        self.again({CONFIG: "size=10"})
        self.sync(self.a)
        self.sync(self.b)                           # away since before the change of c
        self.sync(c, self.b, self.a, c)
        self.settled()
        self.assertEqual([self.files(one) for one in (self.a, self.b, c)], [{**ALL, NOTE: "note 2", "data/new": "new"}] * 3)

    # -- settings
    def test_settings_only(self) -> None:
        path, dumps = "/org/example/Kiln/", {}
        mine = dict.fromkeys(("Desktop", "Laptop"), "[/]\nfont='Serif'\nsize=12\n")
        appdata.shutil.rmtree(self.b.target(APP).folder / "data")
        appdata.shutil.rmtree(self.b.target(APP).folder / "config")
        self.sync(self.b, self.a)
        self.assertEqual(self.files(self.a), {})
        dumps.update(mine)
        for wanted in ("[/]\n", ""):
            with self.subTest(wanted):
                self.settings(dumps, path, self.a, self.b)
                self.settings(dumps, path, self.a, self.b)
                dumps["Desktop"] = wanted
                with mock.patch.object(appdata, "dconf_paths", lambda _app: [path]):
                    self.settings(dumps, path, self.a, all_paths=True)
                self.settings(dumps, path, self.b, self.a, self.b, self.a)
                self.assertEqual(dumps, mine)
                self.assertTrue(self.cards())

    def settings(self, dumps, path, *devices, all_paths=False) -> None:
        for device in devices:
            def load(_path, dump, device=device):
                dumps[device.name] = dump
            with mock.patch.object(appdata, "dconf_dump", lambda _path, device=device: dumps[device.name]), mock.patch.object(appdata, "dconf_load", load), \
                    mock.patch.object(appdata, "dconf_paths", lambda _app, device=device: [path] if dumps[device.name] or all_paths else []):
                self.sync(device)

    def test_settings_only_with_a_first_start(self) -> None:
        path, dumps = "/org/example/Kiln/", {}
        mine = dict.fromkeys(("Desktop", "Laptop"), "[/]\nfont='Serif'\nsize=12\nlast='2'\n")
        for name in ("data", "config"):
            appdata.shutil.rmtree(self.b.target(APP).folder / name)
        self.sync(self.b, self.a)
        dumps.update(mine)
        for _ in range(2):
            self.settings(dumps, path, self.a, self.b)
        dumps["Desktop"] = "[/]\nlast='3'\n"
        self.settings(dumps, path, self.a, self.b, self.a, self.b)
        self.assertEqual(dumps, mine)
        dumps["Desktop"] = "[/]\nfont='Sans'\nsize=13\nlast='3'\n"
        self.settings(dumps, path, self.a, self.b, self.a, self.b)
        self.assertEqual(dumps["Laptop"], dumps["Desktop"])
        self.assertIn("Sans", dumps["Laptop"])

    def test_most_settings_go(self) -> None:
        path, dumps = "/org/example/Kiln/", dict.fromkeys(("Desktop", "Laptop"), "[/]\na=1\nb=2\nc=3\n")
        self.settings(dumps, path, self.a, self.b, self.a)
        dumps["Desktop"] = "[/]\na=1\n"
        self.settings(dumps, path, self.a, self.b)
        self.assertEqual(dumps["Laptop"], "[/]\na=1\n")
        version, = self.b.appdata.kept_versions(APP)
        self.assertEqual(version["files"], ["settings"])
        with mock.patch.object(appdata, "dconf_dump", lambda _path: dumps["Laptop"]), mock.patch.object(appdata, "dconf_paths", lambda _app: [path]), \
                mock.patch.object(appdata, "dconf_load", lambda _path, dump: dumps.update({"Laptop": dump})):
            self.b.appdata.use_version(self.b.target(APP), version["label"])
        self.assertEqual((dumps["Laptop"], self.files(self.b)), ("[/]\na=1\nb=2\nc=3\n", ALL))

    def test_what_settings_says(self) -> None:
        self.again({})
        self.sync(self.a, self.b)
        self.assertEqual(Sync.recent_conflicts(mock.Mock(local=self.b.local, settings=lambda: {"categories": {}}))[0]["from"], "Desktop")


for inherited in [name for name in dir(test_appdata_gone.GoneTests) if name.startswith("test_")]:
    setattr(Tests, inherited, None)       # they run in their own file


if __name__ == "__main__":
    unittest.main()
