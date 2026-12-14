# SPDX-License-Identifier: Apache-2.0
"""Reading an app's folder without reading anything twice, and without the app being able to stall or mislead the reader.

Folders here belong to an app that may be hostile and may be running. So: a path is opened one name at a time below the
folder's descriptor and no link is followed; nothing recurses; a folder may be MAX_LEVELS deep and hold MAX_ENTRIES
entries (``TooMuch``); at most a handful of descriptors are open at a time; a database is read by another process with
limits (``python3 -I digests.py``: this file, so it imports nothing but the standard library).

* ``Digests(path)``        what is known about files, by device, inode, size, mtime and ctime. ``file()``, ``database()``
* ``walk()``, ``everything()``, ``remove()``, ``remove_at()``
* ``copy_tree()``          files that stay as they are, cloned where the file system can, else copied once

Errors: ``Changed`` (it isn't what was looked at any more: try again later), ``Unreadable``, ``TooMuch`` (.reason is
"levels" or "entries"), ``NameRefused``, and OSError for a full or broken disk.
"""
from __future__ import annotations

import contextlib
import errno
import fnmatch
import hashlib
import itertools
import json
import os
import secrets
import shutil
import sqlite3
import stat
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

MAX_ENTRIES, MAX_LEVELS = 200_000, 64           # as appdata_records.py
MAX_FILE = 1024 ** 3
BLOCK = 1024 * 1024
DATABASE_SUFFIXES = ("-wal", "-shm", "-journal")
DATABASE_NAMES = (".db", ".db3", ".sqlite", ".sqlite3", ".realm", ".mdb", ".ldb", ".kdbx")

# A database is "too costly" by what reading it takes, counted, so every device says the same of the same file. The clock
# only ends what the counts let through.
COST_BYTES = 64 * 1024 * 1024                   # values read, above twice the file's size
COST_STEPS = 10_000_000                         # SQLite's own steps, above 16 for each byte of the file
COST_VALUE = 64 * 1024 * 1024                   # one value or row
COST_TABLES = 20_000
CHILD_SECONDS, CHILD_MEMORY = 120, 768 * 1024 * 1024
SAMPLE = 64
HEAD = 28                       # a SQLite database's says how often it was changed

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
FICLONE = 0x40049409
JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")


class Changed(Exception):
    """What is there now isn't what was looked at."""


class Unreadable(Exception):
    """A file or folder that can't be opened here. ``remembered``: known from before, nothing was tried."""

    def __init__(self, rel: str, code: int | None = None, remembered: bool = False) -> None:
        super().__init__(f"can't be read: {os.strerror(code) if code else 'unknown'}")
        self.rel, self.errno, self.remembered = rel, code, remembered


class TooMuch(Exception):
    """``reason``: "levels" | "entries"."""

    def __init__(self, reason: str) -> None:
        super().__init__({"levels": f"more than {MAX_LEVELS} folders inside each other", "entries": "more files than can be synced"}[reason])
        self.reason = reason


class NameRefused(Exception):
    """The file system here can't have a file of that name (not UTF-8, or too long for it): hold the app, never go on
    without the file."""

    def __init__(self, rel: str) -> None:
        super().__init__("the file system here refuses a file's name")
        self.rel = rel


_REFUSED = (errno.EILSEQ, errno.EINVAL, errno.ENAMETOOLONG)


def refused_name(folder: Path, rels: Iterable[str]) -> str | None:
    """The first of these paths that ``folder``'s file system has no name for, tried out in a folder of its own there. Ask
    before anything is downloaded. Only names that some file system refuses cost anything."""
    odd = {}
    for rel in rels:
        for part in rel.split("/"):
            if not part.isascii() or len(part) > 140:
                data = part.encode("utf-8", "surrogateescape")
                if len(data) > 140 or data.decode("utf-8", "replace") != part:
                    odd.setdefault(data, rel)
    if not odd:
        return None
    place = Path(folder) / f".luma-sync-names-{secrets.token_hex(4)}"
    os.mkdir(place, 0o700)
    try:
        fd = open_folder(place)
        try:
            for data, rel in odd.items():
                try:
                    os.close(os.open(data, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd))
                    os.unlink(data, dir_fd=fd)
                except OSError as error:
                    if error.errno in _REFUSED:
                        return rel
                    raise
        finally:
            os.close(fd)
        return None
    finally:
        remove(place)


# ---------------------------------------------------------------- opening below a folder

def open_folder(folder: Path | str) -> int:
    return os.open(folder, DIRECTORY)


def _open_below(root: int, parts: list[str], flags: int) -> int:
    current = root
    try:
        for part in parts[:-1]:
            deeper = os.open(part, DIRECTORY, dir_fd=current)
            if current != root:
                os.close(current)
            current = deeper
        return os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=current)
    finally:
        if current != root:
            os.close(current)


def _key(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def open_as_seen(root: int, rel: str, info: os.stat_result) -> int:
    """A regular file below the folder, the very one ``info`` describes. Changed or Unreadable where it isn't or can't."""
    try:
        fd = _open_below(root, rel.split("/"), os.O_RDONLY)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EMLINK):
            raise Changed("a file isn't there any more") from None
        if error.errno in (errno.EMFILE, errno.ENFILE, errno.ENOMEM):
            raise
        raise Unreadable(rel, error.errno) from None
    now = os.fstat(fd)
    if not stat.S_ISREG(now.st_mode) or (now.st_dev, *_key(now)) != (info.st_dev, *_key(info)):
        os.close(fd)
        raise Changed("a file changed while the folder was read")
    return fd


# ---------------------------------------------------------------- walking

class _Budget:
    def __init__(self, entries: int) -> None:
        self.left = entries

    def take(self) -> None:
        self.left -= 1
        if self.left < 0:
            raise TooMuch("entries")


def _scan(root: int, rel: str, budget: _Budget) -> list[tuple[str, os.stat_result]]:
    """(name, lstat) of a folder's entries by name. One descriptor while it runs, none after."""
    fd = _open_below(root, rel.split("/") if rel else ["."], DIRECTORY)
    try:
        out = []
        with os.scandir(fd) as entries:
            for entry in entries:
                budget.take()
                try:
                    out.append((entry.name, entry.stat(follow_symlinks=False)))
                except FileNotFoundError:
                    continue
        out.sort(key=lambda row: row[0])
        return out
    finally:
        os.close(fd)


def walk(folder: Path, skip: Callable[[list[str]], bool], link_ok: Callable[[str, str], bool], left: dict[str, str] | None = None,
         beside: list[str] | None = None, *, largest: int = MAX_FILE, entries: int = MAX_ENTRIES) -> Iterator[tuple[str, os.stat_result]]:
    """(relative path, lstat) of everything that may sync, in a stable order; as appdata.walk, for which
    ``skip`` = _matcher(patterns).one and ``link_ok`` = safe_link.

    A name that isn't UTF-8 comes as os.fsdecode has it. ``left``: what can't be taken along: {path: "large" |
    "unreadable" | "link"} (a folder stands for all in it). ``beside``: the folders that never sync. Raises TooMuch; an entry counts
    whether it syncs or not, what is in a folder that never syncs doesn't."""
    left = {} if left is None else left
    try:
        root = open_folder(folder)
    except OSError:
        return
    try:
        budget, stack = _Budget(entries), [("", [])]        # type: ignore[var-annotated]
        while stack:
            relative, above = stack.pop()
            try:
                rows = _scan(root, relative, budget)
            except OSError as error:
                if error.errno in (errno.EMFILE, errno.ENFILE, errno.ENOMEM):
                    raise
                if relative:
                    left[relative] = "unreadable"
                continue
            for name, info in rows:
                parts, rel = [*above, name], f"{relative}/{name}" if relative else name
                folder_here = stat.S_ISDIR(info.st_mode)
                if skip(parts):
                    if beside is not None and folder_here:
                        beside.append(rel)
                    continue
                if not (folder_here or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                    continue
                if len(parts) > MAX_LEVELS:
                    raise TooMuch("levels")
                if folder_here:
                    yield rel, info
                    stack.append((rel, parts))
                elif stat.S_ISREG(info.st_mode):
                    if info.st_size > largest:
                        left[rel] = "large"
                    else:
                        yield rel, info
                else:
                    try:
                        target = read_link(root, rel)
                    except OSError:
                        continue
                    if not link_ok(rel, target):
                        left[rel] = "link"
                    else:
                        yield rel, info
    finally:
        os.close(root)


def read_link(root: int, rel: str) -> str:
    """A link's target, the link found below the folder's descriptor."""
    above, _, name = rel.rpartition("/")
    if not above:
        return os.readlink(name, dir_fd=root)
    fd = _open_below(root, above.split("/"), DIRECTORY)
    try:
        return os.readlink(name, dir_fd=fd)
    finally:
        os.close(fd)


def everything(folder: Path, closed: Callable[[str], bool] = lambda _rel: False, *, entries: int = MAX_ENTRIES) -> Iterator[tuple[str, os.stat_result]]:
    """(path, lstat) of all there is, a folder before what is in it. ``closed``: folders it doesn't go into. Raises
    Unreadable where it can't look, and TooMuch."""
    budget, at = _Budget(entries), ""
    try:
        root = open_folder(folder)
    except OSError as error:
        raise Unreadable("", error.errno) from None
    try:
        stack = [("", iter(_scan(root, "", budget)))]
        while stack:
            above, rows = stack[-1]
            row = next(rows, None)
            if row is None:
                stack.pop()
                continue
            rel = f"{above}/{row[0]}" if above else row[0]
            yield rel, row[1]
            if stat.S_ISDIR(row[1].st_mode) and not closed(rel):
                if len(stack) >= MAX_LEVELS:
                    raise TooMuch("levels")
                at = rel
                stack.append((rel, iter(_scan(root, rel, budget))))
    except OSError as error:
        if error.errno in (errno.EMFILE, errno.ENFILE, errno.ENOMEM):
            raise
        raise Unreadable(at, error.errno) from None
    finally:
        os.close(root)


# ---------------------------------------------------------------- removing

def _open_up(name: str, dir_fd: int) -> None:
    """Let the folder be read, emptied and moved. Never what a link points at."""
    if sys.platform == "linux":
        fd = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
        try:
            os.chmod(f"/proc/self/fd/{fd}", 0o700)
        finally:
            os.close(fd)
    else:
        os.chmod(name, 0o700, dir_fd=dir_fd, follow_symlinks=False)


def remove(folder: Path | str, *, entries: int | None = None) -> bool:
    """remove_at() for a path whose parent is this service's own."""
    folder = Path(folder)
    try:
        above = os.open(folder.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except FileNotFoundError:
        return True
    try:
        return remove_at(above, folder.name, entries=entries)
    finally:
        os.close(above)


def remove_at(dir_fd: int, name: str, *, entries: int | None = None) -> bool:
    """Remove a file, a link (never followed) or a tree, read-only folders in it too. Whether all of it is gone.

    However deep it is: what is below moves up to the top folder first, so it takes three descriptors and no recursion.
    ``entries``: raise TooMuch after that many, for a folder somebody may be filling at the same time; what is removed
    until then is gone, so the next call gets further."""
    budget = _Budget(entries) if entries is not None else None
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            os.unlink(name, dir_fd=dir_fd)
            return True
        _open_up(name, dir_fd)
        top = os.open(name, DIRECTORY, dir_fd=dir_fd)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    number, mark, waiting = 0, f".{secrets.token_hex(6)}-", [None]        # type: ignore[var-annotated]
    try:
        while waiting:
            below = waiting.pop()
            try:
                fd = top if below is None else os.open(below, DIRECTORY, dir_fd=top)
            except OSError:
                continue
            try:
                while True:
                    with os.scandir(fd) as rows:            # the top folder in one go: what moves up into it is in ``waiting``
                        some = [(row.name, row.is_dir(follow_symlinks=False)) for row in itertools.islice(rows, None if fd == top else 4096)]
                    moved = 0
                    for child, is_folder in some:
                        if budget and not (is_folder and fd == top):
                            budget.take()
                        try:
                            if not is_folder:
                                os.unlink(child, dir_fd=fd)
                            else:
                                _open_up(child, fd)
                                if fd != top:
                                    number += 1
                                    os.rename(child, f"{mark}{number}", src_dir_fd=fd, dst_dir_fd=top)
                                    child = f"{mark}{number}"
                                waiting.append(child)
                            moved += 1
                        except FileNotFoundError:
                            moved += 1
                        except OSError:
                            pass                            # it stays, and so does the folder
                    if fd == top or not moved:
                        break
            finally:
                if fd != top:
                    os.close(fd)
            if below is not None:
                if budget:
                    budget.take()
                with contextlib.suppress(OSError):
                    os.rmdir(below, dir_fd=top)
        os.close(top)
        top = -1
        with contextlib.suppress(OSError):
            os.rmdir(name, dir_fd=dir_fd)
            return True
        return False
    finally:
        if top >= 0:
            os.close(top)


# ---------------------------------------------------------------- what is known

@dataclass(frozen=True)
class Digest:
    """A file's contents. ``head``: its first HEAD bytes (ELF, SQLite, LMDB)."""
    h: str
    size: int
    head: bytes = b""


TOO_COSTLY, NO_DATABASE, NO_ROOM = "too-costly", "no-database", "no-room"


@dataclass(frozen=True)
class Database:
    """``digest``: what is in it, not how the file holds it; "" with ``why`` = TOO_COSTLY (the limits above), NO_DATABASE
    (another kind, damaged or encrypted) or NO_ROOM (none to copy one with an open log; not remembered). ``sample``: the
    SAMPLE smallest hashes of its rows, without their rowids: a database that comes from another one shares most of them."""
    digest: str
    why: str = ""
    sample: tuple[str, ...] = ()
    rows: int = 0


def _signed(value: int) -> int:
    value &= 2 ** 64 - 1
    return value - 2 ** 64 if value >= 2 ** 63 else value


def resolution(info: os.stat_result) -> int:
    """How far apart (ns) two changes have to be for the file's times to tell them apart, with room to spare."""
    return 100_000_000 if info.st_mtime_ns % 1_000_000_000 or info.st_ctime_ns % 1_000_000_000 else 2_000_000_000


class Digests:
    """Kept in one SQLite file for all apps. Written as digests are made, so a pass that is stopped loses seconds. It can
    go at any time: everything is read again then. Any trouble with it counts as "not known".

    A digest is trusted while device, inode, size, mtime and ctime are the same. One made within the resolution of the
    file's ctime isn't kept: another write could follow that leaves the same times. What a program writes through a
    mapping it has had open since before the digest shows only once the kernel notes it: read closed apps."""
    KEEP_DAYS = 60

    def __init__(self, path: Path) -> None:
        self._lock, self._pending, self._bytes, self._last = threading.RLock(), 0, 0, time.monotonic()
        self._systems: dict[int, int] = {}
        self.scratch = Path(path).parent
        self.read_bytes = 0                     # read from apps' files since the start: for tests and the log
        self._db = self._opened(Path(path))

    def _opened(self, path: Path) -> sqlite3.Connection:
        for again in (False, True, None):
            db = None
            try:
                if again:
                    for suffix in ("", "-wal", "-shm"):
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(f"{path}{suffix}")
                if again is not None:
                    os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
                db = sqlite3.connect(":memory:" if again is None else path, check_same_thread=False, isolation_level=None, timeout=5)
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.execute("CREATE TABLE IF NOT EXISTS known1 (system INTEGER, inode INTEGER, kind TEXT, size INTEGER, mtime INTEGER, ctime INTEGER,"
                           " beside TEXT, value TEXT, day INTEGER, PRIMARY KEY (system, inode, kind)) WITHOUT ROWID")
                db.execute("DELETE FROM known1 WHERE day < ?", (self._day() - self.KEEP_DAYS,))
                return db
            except (sqlite3.Error, OSError):
                if db is not None:
                    db.close()
        raise sqlite3.OperationalError("no SQLite here")

    @staticmethod
    def _day() -> int:
        return int(time.time() // 86400)

    def close(self) -> None:
        with self._lock:
            self.flush()
            self._db.close()

    def flush(self) -> None:
        with self._lock:
            if self._db.in_transaction:
                with contextlib.suppress(sqlite3.Error):
                    self._db.execute("COMMIT")
            self._pending, self._bytes, self._last = 0, 0, time.monotonic()

    def system(self, fd: int) -> None:
        """Learn the file system of an open file or folder. st_dev can be another number after each start (btrfs), the file
        system's own id isn't."""
        device = os.fstat(fd).st_dev
        if device not in self._systems:
            self._systems[device] = _signed(getattr(os.fstatvfs(fd), "f_fsid", 0) or device)

    def get(self, info: os.stat_result, kind: str, beside: str = "") -> dict | None:
        with self._lock:
            try:
                row = self._db.execute("SELECT size, mtime, ctime, beside, value, day FROM known1 WHERE system=? AND inode=? AND kind=?",
                                       (self._systems.get(info.st_dev, _signed(info.st_dev)), _signed(info.st_ino), kind)).fetchone()
                if row is None or row[:4] != (info.st_size, info.st_mtime_ns, info.st_ctime_ns, beside):
                    return None
                if row[5] < self._day() - 7:
                    self._write("UPDATE known1 SET day=? WHERE system=? AND inode=? AND kind=?",
                                (self._day(), self._systems.get(info.st_dev, _signed(info.st_dev)), _signed(info.st_ino), kind))
                return json.loads(row[4])
            except (sqlite3.Error, ValueError, OverflowError):
                return None

    def put(self, info: os.stat_result, kind: str, value: dict, beside: str = "", *, began: int | None = None) -> bool:
        """``began``: time.time_ns() before the file was opened; None for a file nobody else writes (one just made here)."""
        if began is not None and abs(began - info.st_ctime_ns) < resolution(info):
            return False
        with self._lock:
            try:
                self._write("INSERT OR REPLACE INTO known1 VALUES (?,?,?,?,?,?,?,?,?)",
                            (self._systems.get(info.st_dev, _signed(info.st_dev)), _signed(info.st_ino), kind, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                             beside, json.dumps(value, separators=(",", ":")), self._day()))
                return True
            except (sqlite3.Error, OverflowError):
                return False

    def _write(self, sql: str, values: tuple) -> None:
        if not self._db.in_transaction:
            self._db.execute("BEGIN IMMEDIATE")
        self._db.execute(sql, values)
        self._pending += 1
        if self._pending >= 2000 or self._bytes >= 64 * BLOCK or time.monotonic() - self._last > 2:
            self.flush()

    def moved(self, before: os.stat_result, after: os.stat_result) -> None:
        """A link to or a rename of a file made here gives it a new ctime: what was known of ``before`` holds for ``after``."""
        if (before.st_dev, *_key(before)[:3]) != (after.st_dev, *_key(after)[:3]):
            return
        for kind in ("file", "settings"):
            if (value := self.get(before, kind)) is not None:
                self.put(after, kind, value)

    def made(self, fd: int, digest: str, head: bytes = b"") -> None:
        """A file just written here (downloaded), with its final mode and times: the next look doesn't read it."""
        self.system(fd)
        info = os.fstat(fd)
        self.put(info, "file", {"h": digest, "s": info.st_size, "head": (head or os.pread(fd, HEAD, 0)).hex()})

    def file(self, root: int, rel: str, info: os.stat_result, *, change: Callable[[bytes], bytes] | None = None) -> Digest:
        """The digest of a file below the folder open as ``root``, as ``walk`` found it. Reads it only where it isn't known.

        ``change``: digest (and size) of what this makes of the contents, kept apart (settings without window sizes).
        Unreadable: it can't be opened; remembered until its inode data changes. Changed: it is another file now."""
        self.system(root)
        kind = "settings" if change else "file"
        if (known := self.get(info, kind)) is not None and known.get("s") is not None:
            return Digest(known["h"], known["s"], bytes.fromhex(known["head"]))
        if (closed := self.get(info, "closed")) is not None:
            raise Unreadable(rel, closed.get("errno"), remembered=True)
        began = time.time_ns()
        try:
            fd = open_as_seen(root, rel, info)
        except Unreadable as error:
            if error.errno in (errno.EACCES, errno.EPERM):
                self.put(info, "closed", {"errno": error.errno}, began=began)
                self.flush()
            raise
        try:
            digest, size, head = hashlib.sha256(), 0, b""
            if change:
                with os.fdopen(os.dup(fd), "rb") as stream:
                    data = change(stream.read(info.st_size + 1))
                digest.update(data)
                size, head = len(data), data[:HEAD]
            else:
                buffer = memoryview(bytearray(min(BLOCK, info.st_size + 1)))
                while got := os.readv(fd, [buffer]):
                    head = head or bytes(buffer[:HEAD])[:got]
                    digest.update(buffer[:got])
                    size += got
                    if size > info.st_size:
                        break
            self.read_bytes += info.st_size
            self._bytes += info.st_size
            if _key(os.fstat(fd)) != _key(info) or not change and size != info.st_size:
                raise Changed("a file changed while it was read")
        except OSError as error:
            raise Unreadable(rel, error.errno) from None
        finally:
            os.close(fd)
        self.put(info, kind, {"h": digest.hexdigest(), "s": size, "head": head.hex()}, began=began)
        return Digest(digest.hexdigest(), size, head)

    def database(self, root: int, rel: str, members: Mapping[str, os.stat_result]) -> Database:
        """What is in the SQLite database ``rel``. ``members``: it, and its -wal, -shm and -journal where they are there.

        Another process reads it, read-only, with the limits at the top of this file, and runs nothing of the app's: no
        triggers, views, functions, virtual tables or generated columns. It is read where it lies; only one with an open
        log is read from a copy (cloned where the file system can), since SQLite would write beside it. TOO_COSTLY and
        NO_DATABASE are remembered like a digest. Raises Changed and Unreadable."""
        self.system(root)
        info = members[rel]
        beside = "|".join(f"{name[len(rel):]}:{':'.join(map(str, _key(one)))}" for name, one in sorted(members.items()) if name != rel and not name.endswith("-shm"))
        if (known := self.get(info, "db3", beside)) is not None:
            return Database(known["digest"], known["why"], tuple(known["sample"]), known["rows"])
        began, opened = time.time_ns(), {}              # type: ignore[var-annotated]
        try:
            for name, one in members.items():
                if not name.endswith("-shm"):
                    opened[name] = open_as_seen(root, name, one)
            found = self._database(opened[rel], info, {name[len(rel):]: fd for name, fd in opened.items() if name != rel})
            for name, fd in opened.items():
                if _key(os.fstat(fd)) != _key(members[name]):
                    raise Changed("a database changed while it was read")
        finally:
            for fd in opened.values():
                os.close(fd)
        if found.why != NO_ROOM and all(abs(began - one.st_ctime_ns) >= resolution(one) for name, one in members.items() if not name.endswith("-shm")):
            self.put(info, "db3", {"digest": found.digest, "why": found.why, "sample": found.sample, "rows": found.rows}, beside, began=began)
            self.flush()
        return found

    def _database(self, main: int, info: os.stat_result, logs: dict[str, int]) -> Database:
        if os.pread(main, 16, 0) != b"SQLite format 3\0":
            return Database("", NO_DATABASE)
        open_logs = {}
        for suffix, fd in logs.items():
            size = os.fstat(fd).st_size
            if suffix == "-journal" and os.pread(fd, 8, 0) == JOURNAL_MAGIC:
                # One that belongs to a change over several databases names another file, which SQLite would delete.
                if size >= 16 and os.pread(fd, 8, size - 8) == JOURNAL_MAGIC:
                    return Database("", NO_DATABASE)
                open_logs[suffix] = size
            elif suffix == "-wal" and size > 32:
                open_logs[suffix] = size
        if not open_logs:
            return _read_apart(_path_of(main), [info.st_dev, info.st_ino], info.st_size, immutable=True)
        place = self.scratch / f".db-{secrets.token_hex(6)}"
        place.mkdir(mode=0o700)
        try:
            total = info.st_size + sum(open_logs.values())
            for suffix, fd in [("", main), *((suffix, logs[suffix]) for suffix in open_logs)]:
                new = os.open(place / f"db{suffix}", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                try:
                    if not _clone(fd, new):
                        if shutil.disk_usage(place).free < total * 1.1 + 64 * BLOCK:
                            return Database("", NO_ROOM)
                        _copy(fd, new, None)
                        self.read_bytes += os.fstat(fd).st_size
                except OSError as error:
                    if error.errno in (errno.ENOSPC, errno.EDQUOT):
                        return Database("", NO_ROOM)
                    raise
                finally:
                    os.close(new)
            own = os.stat(place / "db")
            return _read_apart(str(place / "db"), [own.st_dev, own.st_ino], total, immutable=False)
        finally:
            remove(place)


def database_files(heads: Mapping[str, bytes]) -> set[str]:
    """Which of these files are databases, or parts of one: {path: its first bytes} (Digest.head), so nothing is opened."""
    stores = {rel.rpartition("/")[0] for rel in heads if fnmatch.fnmatchcase(rel.rpartition("/")[2], "MANIFEST-*")} & \
        {rel.rpartition("/")[0] for rel in heads if rel.rpartition("/")[2] == "CURRENT"}
    return {rel for rel, head in heads.items() if rel.lower().endswith((*DATABASE_NAMES, *DATABASE_SUFFIXES)) or rel.rpartition("/")[0] in stores
            or head.startswith(b"SQLite format 3\0") or head[16:20] == b"\xde\xc0\xef\xbe"}


# ---------------------------------------------------------------- copies

def _clone(source: int, new: int) -> bool:
    """The same blocks under another file, where the file system can."""
    if sys.platform != "linux":
        return False
    import fcntl
    try:
        fcntl.ioctl(new, FICLONE, source)
        return True
    except OSError as error:
        if error.errno in (errno.ENOSPC, errno.EDQUOT, errno.EIO):
            raise
        return False


def _copy(source: int, new: int, digest: hashlib._Hash | None) -> int:
    os.lseek(source, 0, os.SEEK_SET)
    size, buffer = 0, memoryview(bytearray(BLOCK))
    while got := os.readv(source, [buffer]):
        if digest:
            digest.update(buffer[:got])
        at = 0
        while at < got:
            at += os.write(new, buffer[at:got])
        size += got
    return size


def copy_open(source: int, new: int, digest: str) -> None:
    """One file's contents in another, where they are those of ``digest``."""
    if not _clone(source, new):
        found = hashlib.sha256()
        _copy(source, new, found)
        if found.hexdigest() != digest:
            raise Changed("a file")


@dataclass(frozen=True)
class Same:
    """A file that stays. ``info``: as ``walk`` found it. ``mode``, ``mtime``: what the copy gets, where that differs."""
    info: os.stat_result
    mode: int | None = None
    mtime: int | None = None


@dataclass
class Copied:
    files: dict[str, str] = field(default_factory=dict)         # path -> SHA-256; "" for one that was cloned and isn't known
    cloned: int = 0                                             # files
    copied: int = 0                                             # bytes read and written


def copy_tree(old: Path, new: Path, unchanged: Mapping[str, Same], digests: Digests | None = None, progress: Callable[[int], None] | None = None) -> Copied:
    """Put these files of ``old`` into ``new``, a folder that is there and is this service's own, with the folders they are
    in (0o700; the caller gives them their modes last). Nothing in ``new`` is replaced.

    A clone reads nothing. Where there is none, a file is read once, and hashed while it is copied unless its digest is
    known. The copies keep mode (no setuid), mtime and user.* attributes, and their digests are known from then on.
    Raises Changed where a file isn't the one in ``info``, Unreadable, OSError (a full disk); ``new`` is the caller's to
    remove then. ``progress`` gets each file's size."""
    out, above = Copied(), None
    source, target = open_folder(old), -1
    here = there = -1
    try:
        target = open_folder(new)
        if digests:
            digests.system(source)
            digests.system(target)
        for rel, same in sorted(unchanged.items(), key=lambda row: row[0].rpartition("/")[::2]):
            folder, _, name = rel.rpartition("/")
            if folder != above:
                for fd in (here, there):
                    if fd >= 0:
                        os.close(fd)
                here = there = -1
                try:
                    here = _open_below(source, folder.split("/") if folder else ["."], DIRECTORY)
                except OSError:
                    raise Changed("a folder isn't there any more") from None
                try:
                    there = _make_below(target, folder)
                except OSError as error:
                    if error.errno in _REFUSED:
                        raise NameRefused(rel) from None
                    raise
                above = folder
            known = digests.get(same.info, "file") if digests else None
            _one(here, there, name, same, known, digests, out, rel)
            if progress:
                progress(same.info.st_size)
        return out
    finally:
        for fd in (source, target, here, there):
            if fd >= 0:
                os.close(fd)


def _make_below(root: int, rel: str) -> int:
    current = os.open(".", DIRECTORY, dir_fd=root)
    try:
        for part in rel.split("/") if rel else ():
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, 0o700, dir_fd=current)
            deeper = os.open(part, DIRECTORY, dir_fd=current)
            os.close(current)
            current = deeper
        return current
    except BaseException:
        os.close(current)
        raise


def _one(here: int, there: int, name: str, same: Same, known: dict | None, digests: Digests | None, out: Copied, rel: str) -> None:
    info = same.info
    reader = open_as_seen(here, name, info)
    try:
        try:
            writer = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=there)
        except OSError as error:
            if error.errno in _REFUSED:
                raise NameRefused(rel) from None
            raise
        try:
            digest = known["h"] if known else ""
            if info.st_size and not _clone(reader, writer):
                counted = None if known else hashlib.sha256()
                if _copy(reader, writer, counted) != info.st_size:
                    raise Changed("a file changed while it was copied")
                out.copied += info.st_size
                digest = digest or counted.hexdigest()          # type: ignore[union-attr]
                if digests:
                    digests.read_bytes += info.st_size
            elif info.st_size:
                out.cloned += 1
            else:
                digest = hashlib.sha256().hexdigest()
            if _key(os.fstat(reader)) != _key(info) or os.fstat(writer).st_size != info.st_size:
                raise Changed("a file changed while it was copied")
            if hasattr(os, "listxattr"):
                with contextlib.suppress(OSError):
                    for attribute in os.listxattr(reader):
                        if attribute.startswith("user."):
                            os.setxattr(writer, attribute, os.getxattr(reader, attribute))
            os.fchmod(writer, (stat.S_IMODE(info.st_mode) if same.mode is None else same.mode) & 0o777)
            moment = info.st_mtime_ns if same.mtime is None else same.mtime
            os.utime(writer, ns=(moment, moment))
            if digests and digest:
                digests.put(os.fstat(writer), "file", known or {"h": digest, "s": info.st_size, "head": os.pread(writer, HEAD, 0).hex()})
            out.files[rel] = digest
        finally:
            os.close(writer)
    finally:
        os.close(reader)


# ---------------------------------------------------------------- a database, read by another process

def _path_of(fd: int) -> str:
    if sys.platform == "linux":
        return os.readlink(f"/proc/self/fd/{fd}")
    import fcntl
    return os.fsdecode(fcntl.fcntl(fd, 50, bytes(1024)).split(b"\0", 1)[0])      # F_GETPATH


def _read_apart(path: str, inode: list[int], size: int, *, immutable: bool) -> Database:
    import signal
    import subprocess
    ask = json.dumps({"path": os.fsencode(path).hex(), "inode": inode, "size": size, "immutable": immutable})
    process = subprocess.Popen([sys.executable or "/usr/bin/python3", "-I", "-S", "-B", os.path.abspath(__file__), "--database"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/", env={}, start_new_session=True)
    try:
        answer, _ = process.communicate(ask.encode(), timeout=CHILD_SECONDS)
    except subprocess.TimeoutExpired:
        return Database("", TOO_COSTLY)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    if process.returncode in (-signal.SIGXCPU, -signal.SIGKILL):
        return Database("", TOO_COSTLY)
    try:
        found = json.loads(answer[:65536])
        if found["why"] == "changed":
            raise Changed("a database was replaced while it was read")
        return Database(str(found["digest"]), str(found["why"]), tuple(map(str, found["sample"]))[:SAMPLE], int(found["rows"]))
    except (ValueError, KeyError, TypeError):
        return Database("", NO_DATABASE)                        # it broke the reader


class _Costly(Exception):
    pass


def _limited(seconds: int, memory: int) -> None:
    import resource
    for limit, value in ((resource.RLIMIT_CPU, seconds), (resource.RLIMIT_AS, memory), (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 32)):
        with contextlib.suppress(OSError, ValueError):
            resource.setrlimit(limit, (value, value))
    with contextlib.suppress(OSError):
        os.nice(10)


def _child() -> int:
    """Asked on stdin, answers on stdout: {"digest", "why", "sample", "rows"}."""
    ask = json.loads(sys.stdin.buffer.read())
    _limited(CHILD_SECONDS, CHILD_MEMORY)
    found: dict = {"digest": "", "why": NO_DATABASE, "sample": [], "rows": 0}
    try:
        found.update(_contents(bytes.fromhex(ask["path"]), ask["inode"], ask["size"], ask["immutable"]), why="")
    except (_Costly, MemoryError, sqlite3.DataError):
        found["why"] = TOO_COSTLY                               # DataError: a value over the limit
    except sqlite3.Error as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xff in (7, 9, 18):          # NOMEM, INTERRUPT, TOOBIG
            found["why"] = TOO_COSTLY
    except Changed:
        found["why"] = "changed"
    except Exception:                                           # a name that is no text, a schema no SQLite would write
        pass
    sys.stdout.write(json.dumps(found))
    sys.stdout.flush()
    os._exit(0)                                                 # closing would write the log into the copy


def _open_files() -> dict[int, tuple[int, int]]:
    out = {}
    for fd in range(3, 32):
        with contextlib.suppress(OSError):
            info = os.fstat(fd)
            out[fd] = (info.st_dev, info.st_ino)
    return out


def _contents(path: bytes, inode: list[int], size: int, immutable: bool) -> dict:
    """Its tables and rows with their rowids, incl. what is in its log. Views, virtual tables (the tables they keep their
    data in are ordinary ones) and generated columns follow from the rest and aren't read."""
    from bisect import insort
    from urllib.parse import quote
    before = _open_files()
    db = sqlite3.connect(f"file:{quote(path)}?mode={'ro&immutable=1' if immutable else 'rw'}", uri=True, isolation_level=None)
    steps, most_steps, most_bytes = 0, COST_STEPS + 16 * size, COST_BYTES + 2 * size

    def count() -> int:
        nonlocal steps
        steps += 10_000
        return steps > most_steps
    db.set_progress_handler(count, 10_000)
    for name, value in (("SQLITE_LIMIT_LENGTH", COST_VALUE), ("SQLITE_LIMIT_SQL_LENGTH", BLOCK), ("SQLITE_LIMIT_EXPR_DEPTH", 100), ("SQLITE_LIMIT_ATTACHED", 0),
                        ("SQLITE_LIMIT_TRIGGER_DEPTH", 0), ("SQLITE_LIMIT_WORKER_THREADS", 0), ("SQLITE_LIMIT_FUNCTION_ARG", 8), ("SQLITE_LIMIT_VDBE_OP", 250_000)):
        db.setlimit(getattr(sqlite3, name), value)
    if hasattr(db, "setconfig"):
        for name, on in (("SQLITE_DBCONFIG_DEFENSIVE", True), ("SQLITE_DBCONFIG_TRUSTED_SCHEMA", False), ("SQLITE_DBCONFIG_ENABLE_TRIGGER", False),
                         ("SQLITE_DBCONFIG_ENABLE_VIEW", False)):
            with contextlib.suppress(AttributeError, sqlite3.Error):
                db.setconfig(getattr(sqlite3, name), on)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA mmap_size=0")
    db.execute("PRAGMA temp_store=MEMORY")
    if not immutable:
        db.execute("PRAGMA locking_mode=EXCLUSIVE")             # its -shm in memory
    allowed = {"user_version", "application_id", "encoding", "table_xinfo"}

    def allow(action: int, one: str | None, _two: str | None, _where: str | None, _by: str | None) -> int:
        fine = action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ) or action == sqlite3.SQLITE_PRAGMA and one in allowed
        return sqlite3.SQLITE_OK if fine else sqlite3.SQLITE_DENY
    db.set_authorizer(allow)
    db.text_factory = bytes
    total, read, rows, low = hashlib.sha256(), 0, 0, []         # type: ignore[var-annotated]

    def packed(values: tuple) -> bytes:
        parts = []
        for value in values:
            kind = type(value)
            if kind is int:
                parts.append(b"i%d;" % value)
            elif kind is bytearray:                             # a text
                parts.append(b"t%d:" % len(value))
                parts.append(value)
            elif kind is bytes:
                parts.append(b"b%d:" % len(value))
                parts.append(value)
            elif value is None:
                parts.append(b"n")
            else:
                parts.append(b"f%s;" % repr(value).encode())
        return b"".join(parts)
    for pragma in ("user_version", "application_id", "encoding"):
        total.update(packed(db.execute(f"PRAGMA {pragma}").fetchone()))
    tables = []
    for kind, name, table, sql, page in db.execute("SELECT type,name,tbl_name,sql,rootpage FROM sqlite_master ORDER BY type,name"):
        data = packed((kind, name, table, sql))
        read += len(data)
        if len(tables) > COST_TABLES or read > most_bytes:
            raise _Costly
        total.update(b"s%d:" % len(data) + data)
        if kind == b"table" and page:
            tables.append(name)
    # SQLite opens by name. By now it has everything open: nothing but the file that was looked at may be among it.
    opened = [found for fd, found in _open_files().items() if before.get(fd) != found]
    if not opened or immutable and any(found != tuple(inode) for found in opened):
        raise Changed
    db.text_factory = bytearray
    for name in tables:
        quoted = name.decode().replace('"', '""')
        columns = [(bytes(row[1]).decode(), row[6]) for row in db.execute(f'PRAGMA table_xinfo("{quoted}")')]
        chosen = ['"' + column.replace('"', '""') + '"' for column, hidden in columns if not hidden]
        alias = next((one for one in ("rowid", "_rowid_", "oid") if one not in {column.lower() for column, _hidden in columns}), None)
        cursor = None
        if alias:
            try:
                cursor = db.execute(f'SELECT {alias},{",".join(chosen)} FROM "{quoted}" NOT INDEXED')
            except sqlite3.OperationalError:
                alias = None                                    # WITHOUT ROWID
        if cursor is None:
            cursor = db.execute(f'SELECT NULL,{",".join(chosen)} FROM "{quoted}" NOT INDEXED')
        start = b"r%d:" % len(name) + name
        total.update(start)
        inner = not name.lower().startswith(b"sqlite_")
        for row in cursor:
            data = start + packed(row[1:])
            read += len(data)
            if read > most_bytes:
                raise _Costly
            rows += 1
            one = hashlib.sha256(data).digest()
            total.update(b"%d:" % row[0] + one if row[0] is not None else one)
            if inner and (len(low) < SAMPLE or one < low[-1]) and one not in low:
                insort(low, one)
                del low[SAMPLE:]
    return {"digest": total.hexdigest(), "sample": [one.hex()[:16] for one in low], "rows": rows}


if __name__ == "__main__" and sys.argv[1:] == ["--database"]:
    sys.exit(_child())
