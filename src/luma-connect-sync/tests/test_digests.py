# SPDX-License-Identifier: Apache-2.0
"""Reading an app's folder (digests.py): nothing twice, nothing outside it, and no app can stall or mislead it."""
from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import random
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luma_connect_sync import appdata, appdata_records, digests  # noqa: E402
from luma_connect_sync.digests import NO_DATABASE, NO_ROOM, TOO_COSTLY, Changed, Digests, Same, TooMuch, Unreadable  # noqa: E402

LINUX = sys.platform == "linux"


def descriptors() -> int:
    return len(os.listdir("/proc/self/fd" if LINUX else "/dev/fd"))


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.folder = self.root / "app"
        self.folder.mkdir()
        self.store = Digests(self.root / "digests.db")
        self.open = descriptors()

    def tearDown(self) -> None:
        self.assertLessEqual(descriptors(), self.open)
        self.store.close()
        digests.remove(self.root)
        self.assertFalse(self.root.exists())

    def write(self, rel: str, text: str | bytes = "text", old: bool = True) -> Path:
        path = self.folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    def settle(self) -> None:
        time.sleep(0.12)

    def digest(self, rel: str, info=None, **more):
        root = digests.open_folder(self.folder)
        try:
            return self.store.file(root, rel, info or os.lstat(self.folder / rel), **more)
        finally:
            os.close(root)

    def database(self, rel: str, infos=None):
        root = digests.open_folder(self.folder)
        members = infos or {name: os.lstat(self.folder / name) for name in (rel, f"{rel}-wal", f"{rel}-shm", f"{rel}-journal") if (self.folder / name).exists()}
        try:
            return self.store.database(root, rel, members)
        finally:
            os.close(root)

    def sql(self, rel: str, *statements: str, keep: bool = False):
        (self.folder / rel).parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.folder / rel)
        for statement in statements:
            db.execute(statement)
        db.commit()
        if keep:
            return db
        db.close()


class Files(Base):
    def test_read_once(self) -> None:
        self.write("a/b", "x" * 3_000_000)
        self.settle()
        first = self.digest("a/b")
        self.assertEqual((first.h, first.size, first.head), (hashlib.sha256(b"x" * 3_000_000).hexdigest(), 3_000_000, b"x" * digests.HEAD))
        self.assertEqual((self.digest("a/b"), self.store.read_bytes), (first, 3_000_000))
        self.store.close()
        self.store = Digests(self.root / "digests.db")
        self.assertEqual((self.digest("a/b"), self.store.read_bytes), (first, 0))

    def test_changed_within_the_resolution_is_read_again(self) -> None:
        path = self.write("a", "one")
        info = os.lstat(path)
        self.digest("a")
        self.assertIsNone(self.store.get(info, "file"))
        self.settle()
        self.digest("a")
        self.assertIsNotNone(self.store.get(info, "file"))

    def test_same_size_and_time_but_changed(self) -> None:
        path = self.write("a", "one")
        info = os.lstat(path)
        self.settle()
        self.digest("a")
        path.write_text("two")
        os.utime(path, ns=(info.st_mtime_ns, info.st_mtime_ns))
        self.assertEqual(self.digest("a").h, hashlib.sha256(b"two").hexdigest())

    def test_a_link_in_its_place_is_never_followed(self) -> None:
        path, secret = self.write("sub/a", "mine"), self.root / "secret"
        info = os.lstat(path)
        secret.write_text("mine")
        path.unlink()
        path.symlink_to(secret)
        self.assertRaises(Changed, self.digest, "sub/a", info)
        shutil.rmtree(self.folder / "sub")
        (self.folder / "sub").symlink_to(self.root)
        self.assertRaises(Changed, self.digest, "sub/a", info)
        os.mkfifo(self.folder / "pipe")
        self.assertRaises(Changed, self.digest, "pipe", info)

    def test_settings_are_kept_apart(self) -> None:
        self.write("keyfile", "width=5\nkey=1\n")
        self.settle()
        changed = self.digest("keyfile", change=lambda data: data[8:])
        self.assertEqual((changed.h, changed.size), (hashlib.sha256(b"key=1\n").hexdigest(), 6))
        self.assertEqual(self.digest("keyfile").size, 14)
        self.assertEqual(self.digest("keyfile", change=lambda data: self.fail("read again")), changed)

    @unittest.skipIf(os.getuid() == 0, "root opens everything")
    def test_one_that_cant_be_opened_costs_nothing_again(self) -> None:
        path = self.write("a")
        path.chmod(0)
        self.settle()
        with self.assertRaises(Unreadable) as first:
            self.digest("a")
        self.assertFalse(first.exception.remembered)
        with mock.patch.object(digests, "open_as_seen", side_effect=AssertionError("opened")), self.assertRaises(Unreadable) as again:
            self.digest("a")
        self.assertTrue(again.exception.remembered)
        path.chmod(0o600)
        self.assertEqual(self.digest("a").size, 4)

    def test_a_broken_store_is_made_again(self) -> None:
        self.store.close()
        (self.root / "digests.db").write_bytes(b"junk" * 5000)
        self.store = Digests(self.root / "digests.db")
        self.write("a")
        self.settle()
        self.digest("a"), self.digest("a")
        self.assertEqual(self.store.read_bytes, 4)
        self.assertEqual(stat.S_IMODE((self.root / "digests.db").stat().st_mode), 0o600)

    def test_a_link_to_a_file_made_here_isnt_read_again(self) -> None:
        path = self.write("a")
        self.settle()
        self.digest("a")
        before = os.lstat(path)
        os.link(path, self.root / "kept")
        self.store.moved(before, os.lstat(path))
        self.digest("a")
        self.assertEqual(self.store.read_bytes, 4)


class Databases(Base):
    def test_the_rows_count_not_the_file(self) -> None:
        self.sql("a.db", "CREATE TABLE t(id INTEGER PRIMARY KEY, x)", *(f"INSERT INTO t(x) VALUES('{i}')" for i in range(50)), "CREATE TABLE gone(x)", "DROP TABLE gone")
        shutil.copy(self.folder / "a.db", self.folder / "b.db")
        self.sql("b.db", "VACUUM")
        one, two = self.database("a.db"), self.database("b.db")
        self.assertNotEqual((self.folder / "a.db").read_bytes(), (self.folder / "b.db").read_bytes())
        self.assertEqual((one, one.why, one.rows, len(one.sample)), (two, "", 50, 50))
        self.sql("b.db", "UPDATE t SET x='y' WHERE id=3")
        self.assertNotEqual(self.database("b.db").digest, one.digest)
        self.assertGreaterEqual(len(set(self.database("b.db").sample) & set(one.sample)), 49)

    def test_types_count(self) -> None:
        found = set()
        for number, value in enumerate(("1", "1.0", "'1'", "x'31'", "NULL", "''", "x''")):
            self.sql(f"{number}.db", "CREATE TABLE t(x)", f"INSERT INTO t VALUES({value})")
            found.add(self.database(f"{number}.db").digest)
        self.assertEqual(len(found), 7)

    def test_rowids_count(self) -> None:
        for name, rowid in (("a.db", 1), ("b.db", 7)):
            self.sql(name, "CREATE TABLE t(x)", f"INSERT INTO t(rowid, x) VALUES({rowid}, 'a')", "CREATE TABLE w(k PRIMARY KEY) WITHOUT ROWID", "INSERT INTO w VALUES(1)",
                     "CREATE TABLE hidden(rowid, _rowid_, oid)", "INSERT INTO hidden VALUES(1,2,3)")
        one, two = self.database("a.db"), self.database("b.db")
        self.assertEqual((one.rows, one.why, two.why), (3, "", ""))
        self.assertNotEqual(one.digest, two.digest)
        self.assertEqual(one.sample, two.sample)

    def test_what_is_in_the_log_counts(self) -> None:
        db = self.sql("a.db", "PRAGMA journal_mode=WAL", "CREATE TABLE t(x)", "INSERT INTO t VALUES(1)", keep=True)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = self.database("a.db")
        db.execute("INSERT INTO t VALUES(2)")
        db.commit()
        names = sorted(os.listdir(self.folder))
        log = (self.folder / "a.db-wal").read_bytes()
        after = self.database("a.db")
        self.assertEqual((before.rows, after.rows), (1, 2))
        self.assertEqual((sorted(os.listdir(self.folder)), (self.folder / "a.db-wal").read_bytes()), (names, log))
        db.close()

    def test_a_write_that_was_stopped_is_taken_back(self) -> None:
        db = self.sql("a.db", "CREATE TABLE t(x)", *(f"INSERT INTO t VALUES('{i:0500}')" for i in range(3000)), keep=True)
        whole = self.database("a.db")
        db.execute("PRAGMA cache_size=1")
        db.execute("UPDATE t SET x=x||'broken'")
        (self.folder / "copy").mkdir()
        for name in ("a.db", "a.db-journal"):
            shutil.copy(self.folder / name, self.folder / "copy" / name)
        db.rollback()
        db.close()
        self.assertNotEqual((self.folder / "copy/a.db").read_bytes(), (self.folder / "a.db").read_bytes())
        self.assertEqual(self.database("copy/a.db"), whole)

    def test_a_journal_cant_name_a_file_to_delete(self) -> None:
        victim = self.root / "victim"
        victim.write_text("precious")
        self.sql("a.db", "CREATE TABLE t(x)")
        name = os.fsencode(victim)
        journal = digests.JOURNAL_MAGIC + bytes(504) + (0).to_bytes(4, "big") + name + len(name).to_bytes(4, "big") + (sum(name) & 0xffffffff).to_bytes(4, "big") + digests.JOURNAL_MAGIC
        self.write("a.db-journal", journal)
        self.assertEqual(self.database("a.db").why, NO_DATABASE)
        self.assertEqual(victim.read_text(), "precious")

    def test_hostile_ones(self) -> None:
        many = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<%d) INSERT INTO t SELECT %s FROM n"
        cases = {
            "generated": (["CREATE TABLE t(a, b AS (zeroblob(1000000000)), c AS (hex(zeroblob(400000000))))", many.replace("INTO t", "INTO t(a)") % (3000, "i")], ""),
            "default": (["CREATE TABLE t(a)", many % (2000, "i"), f"ALTER TABLE t ADD COLUMN b DEFAULT '{'x' * 500_000}'"], TOO_COSTLY),
            "view and trigger": (["CREATE TABLE t(a)", "CREATE VIEW v AS WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) SELECT i FROM n",
                                  "CREATE TRIGGER r AFTER INSERT ON t BEGIN SELECT randomblob(1000000000); END"], ""),
        }
        for name, (statements, why) in cases.items():
            with self.subTest(name):
                self.sql(f"{name}.db", *statements)
                started = time.monotonic()
                self.assertEqual(self.database(f"{name}.db").why, why)
                self.assertLess(time.monotonic() - started, 5)
                with mock.patch.object(digests, "_read_apart", side_effect=AssertionError("read again")):
                    self.settle()
        with contextlib.suppress(sqlite3.OperationalError):
            self.sql("search.db", "CREATE VIRTUAL TABLE s USING fts5(x)", "INSERT INTO s VALUES('word')")
            self.assertEqual(self.database("search.db").why, "")

    def test_too_costly_is_remembered(self) -> None:
        self.sql("a.db", "CREATE TABLE t(a)", "INSERT INTO t VALUES('a')")
        self.settle()
        with mock.patch.object(digests, "_read_apart", return_value=digests.Database("", TOO_COSTLY)) as read:
            self.assertEqual([self.database("a.db").why for _ in range(3)], [TOO_COSTLY] * 3)
        self.assertEqual(read.call_count, 1)

    def test_one_that_hangs_is_ended(self) -> None:
        self.sql("a.db", "CREATE TABLE t(a)", "INSERT INTO t VALUES('a')")
        with mock.patch.object(digests, "CHILD_SECONDS", 0.001):
            self.assertEqual(self.database("a.db").why, TOO_COSTLY)

    def test_anything_for_a_database(self) -> None:
        rng = random.Random(3)
        self.sql("a.db", "CREATE TABLE t(a, b)", *(f"INSERT INTO t VALUES({i}, '{'x' * i}')" for i in range(100)), "CREATE INDEX i ON t(a)")
        whole = (self.folder / "a.db").read_bytes()
        for _ in range(40):
            broken = bytearray(whole)
            for _ in range(rng.choice((1, 5, 50))):
                broken[rng.randrange(16, len(broken))] = rng.randrange(256)
            self.write("b.db", bytes(broken[:rng.choice((len(broken), rng.randrange(100, len(broken))))]))
            self.assertIn(self.database("b.db").why, ("", NO_DATABASE, TOO_COSTLY))
        self.write("c.db", b"x" * 200)
        self.assertEqual(self.database("c.db").why, NO_DATABASE)

    def test_swapped_for_a_link(self) -> None:
        self.sql("a.db", "CREATE TABLE t(x)", "INSERT INTO t VALUES('mine')")
        shutil.copy(self.folder / "a.db", self.root / "other.db")
        infos = {"a.db": os.lstat(self.folder / "a.db")}
        real = digests._path_of

        def swap(fd: int) -> str:
            path = real(fd)
            (self.folder / "a.db").unlink()
            (self.folder / "a.db").symlink_to(self.root / "other.db")
            return path
        with mock.patch.object(digests, "_path_of", swap):
            self.assertRaises(Changed, self.database, "a.db", infos)
        self.assertRaises(Changed, self.database, "a.db", infos)

    def test_no_room_for_the_copy(self) -> None:
        db = self.sql("a.db", "PRAGMA journal_mode=WAL", "CREATE TABLE t(x)", keep=True)
        with mock.patch.object(digests, "_clone", return_value=False), mock.patch.object(digests.shutil, "disk_usage", return_value=mock.Mock(free=5)):
            self.assertEqual(self.database("a.db").why, NO_ROOM)
        self.assertEqual(self.database("a.db").why, "")
        db.close()
        self.assertEqual([name for name in os.listdir(self.root) if name.startswith(".db-")], [])

    def test_which_are_databases(self) -> None:
        sqlite = b"SQLite format 3\0" + bytes(4)
        self.assertEqual(digests.database_files({"a": sqlite, "b.txt": b"", "c.DB": b"", "d": b"x", "d-wal": b"", "l/CURRENT": b"", "l/MANIFEST-1": b"", "l/000.log": b"",
                                                 "m/CURRENT": b"", "m/x": b"", "e": bytes(16) + b"\xde\xc0\xef\xbe"}), {"a", "c.DB", "d-wal", "l/CURRENT", "l/MANIFEST-1", "l/000.log", "e"})


class Folders(Base):
    def deep(self, levels: int, name: str = "d") -> None:
        fd = os.open(self.folder, os.O_RDONLY)
        for _ in range(levels):
            os.mkdir(name, dir_fd=fd)
            deeper = os.open(name, os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = deeper
        os.close(os.open("file", os.O_CREAT | os.O_WRONLY, dir_fd=fd))
        os.close(fd)

    def test_as_before(self) -> None:
        rng = random.Random(5)
        for number in range(300):
            self.write("/".join(rng.choice(("a", "b", "cache", "ü", "x y")) for _ in range(rng.randrange(1, 5))) + f"/f{number}", "x" * number)
        (self.folder / "in").symlink_to("a")
        (self.folder / "out").symlink_to("../x")
        os.mkfifo(self.folder / "pipe")
        patterns = ["f1*", "x y"]
        was_left, was_beside, left, beside = {}, [], {}, []
        with mock.patch.object(appdata, "MAX_FILE", 250):
            was = list(appdata.walk(self.folder, patterns, was_left, was_beside))
        now = list(digests.walk(self.folder, appdata._matcher(patterns).one, appdata.safe_link, left, beside, largest=250))
        def plain(rows) -> list:
            return [(rel, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns) for rel, info in rows]
        self.assertEqual((plain(now), left, beside), (plain(was), was_left, was_beside))
        self.assertIn("large", left.values())
        for closed in (lambda _rel: False, lambda rel: rel.endswith("b")):
            self.assertEqual(plain(digests.everything(self.folder, closed)), plain(appdata.everything(self.folder, closed=closed)))

    def test_limits(self) -> None:
        self.deep(64)
        with self.assertRaises(TooMuch) as caught:
            list(digests.walk(self.folder, lambda _parts: False, lambda *_a: True))
        self.assertEqual(caught.exception.reason, "levels")
        self.assertRaises(TooMuch, list, digests.everything(self.folder))
        for number in range(20):
            self.write(f"f{number}")
        with self.assertRaises(TooMuch) as caught:
            list(digests.walk(self.folder, lambda parts: parts[0] == "d", lambda *_a: True, entries=20))
        self.assertEqual(caught.exception.reason, "entries")
        self.assertEqual(len(list(digests.walk(self.folder, lambda parts: parts[0] == "d", lambda *_a: True, entries=21))), 20)

    def test_63_levels_are_fine(self) -> None:
        self.deep(63)
        self.assertEqual(len(list(digests.walk(self.folder, lambda _parts: False, lambda *_a: True))), 64)
        self.assertEqual(len(list(digests.everything(self.folder))), 64)

    @unittest.skipUnless(LINUX, "names are UTF-8 there")
    def test_names_that_are_no_text(self) -> None:
        """Two that differ only in bytes that aren't UTF-8, a folder and a link: from a folder into a record and back."""
        top, names = os.fsencode(self.folder), [b"data/a\xff", b"data/a\xfe", b"d\xc3/%FF", b"data/a%FF", "data/ü".encode()]
        for name in names:
            path = top + b"/" + name
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as stream:
                stream.write(name)
        os.symlink(b"a\xff", top + b"/data/link\xfe")
        left: dict = {}
        found = dict(digests.walk(self.folder, lambda _parts: False, appdata.safe_link, left))
        self.assertEqual((sorted(os.fsencode(rel) for rel, info in found.items() if stat.S_ISREG(info.st_mode)), left), (sorted(names), {}))
        root, files = digests.open_folder(self.folder), {}
        for rel, info in found.items():
            if stat.S_ISREG(info.st_mode):
                files[rel] = {"t": "f", "s": info.st_size, "h": self.store.file(root, rel, info).h, "m": 0o600, "mt": 5, "p": [["a" * 64, 1, 0, info.st_size]]}
            else:
                files[rel] = {"t": "l", "to": digests.read_link(root, rel)} if stat.S_ISLNK(info.st_mode) else {"t": "d", "m": 0o700}
        os.close(root)
        state = {"v": 3, "app": "org.example.Editor", "owner": "o", "files": files}
        state["state"] = appdata.state_of(state, None).id
        back = appdata_records.read_state(appdata_records.write_state(state), app="org.example.Editor", owner="o")["files"]
        self.assertEqual(back, files)
        self.assertIsNone(digests.refused_name(self.root, back))
        (self.root / "new").mkdir()
        digests.copy_tree(self.folder, self.root / "new", {rel: Same(found[rel]) for rel, entry in back.items() if entry["t"] == "f"}, self.store)
        for name in names:
            with open(os.fsencode(self.root) + b"/new/" + name, "rb") as stream:
                self.assertEqual(stream.read(), name)
        self.assertTrue(digests.remove(self.root / "new"))

    def test_a_name_this_file_system_refuses(self) -> None:
        self.write("a")
        info, real = os.lstat(self.folder / "a"), os.open

        def refuse(name, flags, *args, **more):
            if flags & os.O_CREAT and b"\xff" in os.fsencode(name):
                raise OSError(errno.EILSEQ, "no such name here")
            return real(name, flags, *args, **more)
        with mock.patch.object(digests.os, "open", refuse):
            self.assertEqual(digests.refused_name(self.root, ["a", "b/c\udcff", "ü"]), "b/c\udcff")
            self.assertIsNone(digests.refused_name(self.root, ["a", "ü", "%FF"]))
            (self.root / "new").mkdir()
            with mock.patch.object(digests, "open_as_seen", lambda *_args: real(self.folder / "a", os.O_RDONLY)), self.assertRaises(digests.NameRefused):
                digests.copy_tree(self.folder, self.root / "new", {"c\udcff": Same(info)}, self.store)
        self.assertEqual(digests.refused_name(self.root, ["x" * 256]), "x" * 256)
        self.assertEqual(digests.refused_name(self.root, ["c\udcff"]), None if LINUX else "c\udcff")        # APFS really refuses it
        self.assertEqual([name for name in os.listdir(self.root) if name.startswith(".luma")], [])

    def test_removing_thousands_of_levels_with_few_descriptors(self) -> None:
        import resource
        self.deep(3000 if LINUX else 1100)
        self.write("x/y/z")
        (self.folder / "x/y").chmod(0)
        (self.folder / "x").chmod(0)
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "kept").write_text("kept")
        (self.folder / "link").symlink_to(outside)
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(os.dup(0) for _ in (0,)) + 12, limits[1]))
        try:
            self.assertTrue(digests.remove(self.folder))
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, limits)
        self.open += 1
        self.assertFalse(self.folder.exists())
        self.assertEqual((outside / "kept").read_text(), "kept")
        self.assertTrue(digests.remove(self.folder))
        (self.root / "link").symlink_to(outside)
        self.assertTrue(digests.remove(self.root / "link"))
        self.assertTrue((outside / "kept").exists())

    def test_removing_in_steps(self) -> None:
        for number in range(30):
            self.write(f"{number % 4}/{number}")
        self.assertRaises(TooMuch, digests.remove, self.folder, entries=10)
        for _ in range(5):
            with contextlib.suppress(TooMuch):
                if digests.remove(self.folder, entries=12):
                    break
        self.assertFalse(self.folder.exists())


class Copies(Base):
    def copy(self, *rels: str, **more):
        new = self.root / "new"
        new.mkdir(exist_ok=True)
        return digests.copy_tree(self.folder, new, {rel: Same(os.lstat(self.folder / rel), **more) for rel in rels}, self.store)

    def test_once_and_then_known(self) -> None:
        for number in range(5):
            path = self.write(f"a/{number}/f", str(number) * 1000)
            os.utime(path, ns=(1_600_000_000_000_000_000 + number,) * 2)
            path.chmod(0o640)
        out = self.copy(*(f"a/{number}/f" for number in range(5)))
        self.assertEqual(out.cloned * 1000 + out.copied, 5000)
        read = self.store.read_bytes
        for number in range(5):
            path = self.root / f"new/a/{number}/f"
            info = os.lstat(path)
            self.assertEqual((path.read_text(), stat.S_IMODE(info.st_mode), info.st_mtime_ns), (str(number) * 1000, 0o640, 1_600_000_000_000_000_000 + number))
            if not out.cloned:
                self.assertEqual(out.files[f"a/{number}/f"], hashlib.sha256(path.read_bytes()).hexdigest())
                self.assertEqual(self.store.get(info, "file")["h"], out.files[f"a/{number}/f"])
        self.assertEqual(self.store.read_bytes, read)

    def test_a_known_digest_is_passed_on(self) -> None:
        self.write("a", b"\x7fELF" + b"x" * 100)
        self.settle()
        known = self.digest("a")
        out = self.copy("a", mode=0o4700, mtime=5)
        info = os.lstat(self.root / "new/a")
        self.assertEqual((out.files["a"], stat.S_IMODE(info.st_mode), info.st_mtime_ns), (known.h, 0o700, 5))
        self.assertEqual(self.store.get(info, "file"), {"h": known.h, "s": 104, "head": known.head.hex()})

    def test_one_that_changed(self) -> None:
        self.write("a/b")
        info = os.lstat(self.folder / "a/b")
        self.write("a/b", "other")
        (self.root / "new").mkdir()
        self.assertRaises(Changed, digests.copy_tree, self.folder, self.root / "new", {"a/b": Same(info)}, self.store)
        self.assertRaises(Changed, digests.copy_tree, self.folder, self.root / "new", {"gone/b": Same(info)}, self.store)

    def test_never_through_a_link_in_the_new_folder(self) -> None:
        self.write("a/b")
        (self.root / "new").mkdir()
        (self.root / "new/a").symlink_to(self.root)
        with self.assertRaises(OSError):
            self.copy("a/b")
        self.assertFalse((self.root / "b").exists())


if __name__ == "__main__":
    unittest.main()
