# SPDX-License-Identifier: Apache-2.0
"""The files of one app's folder: opening them safely, their names, databases and the state they make."""
from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import random
import shutil
import sqlite3
import stat
import time
from pathlib import Path

from .appstate import Entry, LARGE as TOO_LARGE, State, content_id, covered
from .apptargets import SETTINGS_KEYFILES, SQLITE_SUFFIXES, safe_relative
from .appuse import Use, parse as parse_use
from .engine import Engine, LocalState

BLOCK = 1024 * 1024              # large files are cut into blocks of exactly this size
LARGE = 1024 * 1024              # files above this are blocks; smaller ones are packed
PACK_LIMIT = 3 * 1024 * 1024 + 512 * 1024   # a pack is flushed before it would pass this (its Padmé length stays under 4 MiB)
MANIFEST_PIECE = 1024 * 1024
AHEAD = 600                      # a time this much ahead of now is no time (s)


class SnapshotAborted(Exception):
    """A file changed while it was read, the app opened, or a manifest broke a rule; nothing was changed."""


# ELF e_machine -> the CPU names Flatpak uses.
ELF_MACHINES = {3: "i386", 40: "arm", 62: "x86_64", 183: "aarch64", 243: "riscv64"}


def maybe_binary(rel: str, mode: int) -> bool:
    """Files worth a look at their first bytes: executable, or named like a library or a native module."""
    name = rel.rsplit("/", 1)[-1]
    return bool(mode & 0o111) or name.endswith((".so", ".node")) or ".so." in name


def elf_arch(head: bytes) -> str | None:
    """The CPU an ELF file is built for (from its header), or None when it isn't ELF."""
    if len(head) < 20 or head[:4] != b"\x7fELF":
        return None
    machine = int.from_bytes(head[18:20], "big" if head[5] == 2 else "little")
    return ELF_MACHINES.get(machine, f"elf-{machine}")


def view(manifest: dict | None, arch: str) -> dict[str, dict]:
    """The files of a manifest as a device of ``arch`` has them: native binaries of other CPUs are left out and this
    CPU's own come from ``arch_files`` (an x86 and an ARM device keep their own build of a plugin at the same path)."""
    files = dict((manifest or {}).get("files") or {})
    out = {rel: entry for rel, entry in files.items() if not entry.get("arch") or entry["arch"] == arch}
    out.update(((manifest or {}).get("arch_files") or {}).get(arch) or {})
    return out


def unit_of(relative: str) -> str:
    for suffix in SQLITE_SUFFIXES:
        if relative.endswith(suffix):
            return relative[: -len(suffix)]
    return relative


def _part_ok(part: object) -> bool:
    return (isinstance(part, list) and len(part) == 4 and isinstance(part[0], str) and len(part[0]) == 64
            and all(c in "0123456789abcdef" for c in part[0]) and all(isinstance(x, int) and x >= 0 for x in part[1:])
            and part[1] >= 1)


def open_folder(folder: Path) -> int:
    return os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)


def open_beneath(root: int, rel: str, flags: int = os.O_RDONLY) -> int:
    """Open rel beneath the folder fd one component at a time, never following a symlink (like openat2
    RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS). Raises OSError on a symlink anywhere in the path."""
    if not safe_relative(rel):
        raise OSError("unsafe path")
    parts = rel.split("/")
    current = os.dup(root)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=current)
            os.close(current)
            current = nxt
        return os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=current)
    finally:
        os.close(current)


def open_verified(root: int, rel: str, info: os.stat_result) -> int:
    """A regular file that is the same inode, size and mtime the walk saw."""
    fd = open_beneath(root, rel)
    now = os.fstat(fd)
    if not stat.S_ISREG(now.st_mode) or (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) != \
            (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
        os.close(fd)
        raise SnapshotAborted(f"{rel} changed while it was read")
    return fd


def _stat_key(info: os.stat_result) -> list[int]:
    return [info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode)]


def device_files(folder: Path, here: dict[str, os.stat_result], globs: list[str]) -> set[str]:
    """Which of these files the app keeps on this device only (SetDeviceFiles). A database is never one: other files can
    depend on it, whatever the app said before it was there."""
    if not globs:
        return set()
    from .apps_api.one_state import covered
    found = {rel: info for rel, info in here.items() if not stat.S_ISDIR(info.st_mode) and covered(globs, unit_of(rel))}
    if not found:
        return set()
    regular = {rel: info for rel, info in here.items() if stat.S_ISREG(info.st_mode)}
    databases = {unit_of(rel) for rel in database_files(folder, {rel: info for rel, info in regular.items() if rel in found or rel.endswith("/CURRENT")})}
    return {rel for rel in found if unit_of(rel) not in databases}


def _device_names(known, globs: list[str]) -> set[str]:
    """The account's files that are this device's own here, as far as the account doesn't know them as databases."""
    if not globs:
        return set()
    from .apps_api.one_state import covered
    rows = known if isinstance(known, dict) else {}
    return {rel for rel in known if covered(globs, unit_of(rel)) and not any(
        isinstance(row, dict) and (row.get("k") == "db" or row.get("t") == "d") or isinstance(row, list) and row[:1] == ["d"]
        for row in (rows.get(rel), rows.get(unit_of(rel)))) and unit_of(rel) == rel}


def everything(folder: Path, rel: str = "", closed=lambda _rel: False):
    """(path, lstat) of all there is in the folder, parents first. Raises SnapshotAborted where it can't look.
    ``closed``: folders it doesn't go into."""
    try:
        for entry in sorted(os.scandir(folder / rel if rel else folder), key=lambda entry: entry.name):
            path = f"{rel}/{entry.name}" if rel else entry.name
            info = entry.stat(follow_symlinks=False)
            yield path, info
            if stat.S_ISDIR(info.st_mode) and not closed(path):
                yield from everything(folder, path, closed)
    except OSError as error:
        raise SnapshotAborted(f"{rel or 'the folder'} can't be read: {error.strerror}") from None


def manifest_state(manifest: dict | None, arch: str | None = None) -> dict[str, list]:
    out = {}
    files = view(manifest, arch) if arch else ((manifest or {}).get("files") or {})
    for rel, entry in files.items():
        if entry["t"] == "d":
            out[rel] = ["d", entry["m"]]
        elif entry["t"] == "l":
            out[rel] = ["l", entry["to"]]
        else:
            out[rel] = ["f", entry.get("ds", entry["s"]), entry["mt"], entry["m"]]
    return out


def _join(source: Path, destination: Path) -> None:
    """Move what only ``source`` has into ``destination``, which wins."""
    if source.is_symlink() or destination.is_symlink() or not source.is_dir() or not destination.is_dir():
        return
    with contextlib.suppress(OSError):
        os.chmod(source, 0o700)
        for name in os.listdir(source):
            if os.path.lexists(destination / name):
                _join(source / name, destination / name)
            else:
                os.rename(source / name, destination / name)


def remove_tree(folder: Path) -> None:
    """Delete a folder of this service's own, read-only folders in it too: what stayed would keep its files' space."""
    if folder.is_dir() and not folder.is_symlink():
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
    for root, dirs, _files in os.walk(folder):
        for name in dirs:
            if not os.path.islink(os.path.join(root, name)):
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(root, name), 0o700)
    shutil.rmtree(folder, ignore_errors=True)


def without(manifest: dict, units: set[str]) -> dict:
    """The manifest with these units left out, for every CPU."""
    def rest(files: dict) -> dict:
        return {rel: entry for rel, entry in files.items() if unit_of(rel) not in units}
    return {**manifest, "files": rest(manifest.get("files") or {}),
            "arch_files": {arch: rest(files) for arch, files in (manifest.get("arch_files") or {}).items()}}


DATABASE_NAMES = (".db", ".db3", ".sqlite", ".sqlite3", ".realm", ".mdb", ".ldb", ".kdbx")
DATABASE_PARTS = ("CURRENT", "MANIFEST-*", "*.ldb", "LOCK")       # LevelDB: a folder of files that are one database


def database_files(folder: Path, files: dict[str, os.stat_result]) -> set[str]:
    """Which of these are databases, or parts of one: other files can depend on what is in them."""
    out, stores = set(), {rel.rpartition("/")[0] for rel in files if rel.rpartition("/")[2] == "CURRENT"}
    for rel, info in files.items():
        above, _, name = rel.rpartition("/")
        if name.lower().endswith(DATABASE_NAMES) or unit_of(rel) != rel or \
                above in stores and any(fnmatch.fnmatchcase(other, "MANIFEST-*") for other in _names(folder / above)):
            out.add(rel)
        elif info.st_size >= 100:
            with contextlib.suppress(OSError), open(folder / rel, "rb") as stream:
                head = stream.read(20)
                if head.startswith(b"SQLite format 3\0") or head[16:20] == b"\xde\xc0\xef\xbe":      # LMDB
                    out.add(rel)
    return out


def _names(folder: Path) -> list[str]:
    try:
        return os.listdir(folder)
    except OSError:
        return []


SAMPLE = 64                      # this many rows of a database are remembered, by digest (shares)


def database_digest(folder: Path, rel: str, members: list[str], scratch: Path) -> str | None:
    """What is in a SQLite database (read_database)."""
    return read_database(folder, rel, members, scratch)[0]


def read_database(folder: Path, rel: str, members: list[str], scratch: Path) -> tuple[str | None, list[str] | None]:
    """What is in a SQLite database: its tables and rows, not how the file holds them, with what is still in its log; and
    the SAMPLE rows with the smallest digests. Read from a copy. None where it can't be told (another kind of database,
    a module this device hasn't)."""
    scratch.mkdir(mode=0o700)
    try:
        for member in members:
            if not member.endswith("-shm"):
                shutil.copyfile(folder / member, scratch / ("db" + member[len(rel):]), follow_symlinks=False)
        with contextlib.closing(sqlite3.connect(scratch / "db")) as db:
            db.text_factory = bytes
            digest, sample = hashlib.sha256(), set()

            def add(row: tuple, table: bytes | None = None) -> None:
                line = b"".join(f"{type(value).__name__}:{len(data)}:".encode() + data for value in row
                                for data in (value if isinstance(value, bytes) else repr(value).encode(),)) + b"\n"
                digest.update(line)
                if table is not None:
                    sample.add(hashlib.sha256(table + b"\n" + line).hexdigest()[:16])
                    if len(sample) > SAMPLE * 64:
                        sample.difference_update(sorted(sample)[SAMPLE:])
            for pragma in ("user_version", "application_id", "encoding"):
                add(db.execute(f"PRAGMA {pragma}").fetchone())
            tables = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
            for row in tables:
                add(row)
                if row[0] == b"table" and not (row[3] or b"").upper().startswith(b"CREATE VIRTUAL"):
                    name = row[1].decode().replace('"', '""')
                    for values in db.execute(f'SELECT * FROM "{name}" NOT INDEXED'):
                        add(values, row[1])
            return digest.hexdigest(), sorted(sample)[:SAMPLE]
    except (sqlite3.Error, OSError, UnicodeDecodeError):
        return None, None
    finally:
        remove_tree(scratch)


def shares(before: list[str] | None, now: list[str] | None) -> bool | None:
    """Whether a database came from the one ``before`` was: half of the rows that can be compared are still in it.
    None: its sample doesn't tell."""
    if before is None or now is None:
        return None
    if len(now) == SAMPLE:                      # only the smallest are known: what lies above isn't proof of anything
        before = [row for row in before if row <= now[-1]]
        if not before:
            return None
    return not before or 2 * len(set(before) & set(now)) >= len(before)


def travels(manifest: dict) -> int:
    """The bytes of a state that are in the account."""
    return sum(e.get("s", 0) for e in manifest["files"].values() if e["t"] == "f" and not e.get("large"))


def _bytes_key(files: dict[str, dict], rel: str) -> str:
    return f"{files[rel]['h']}+{(files.get(rel + '-wal') or {}).get('h', '')}"


def state_of(manifest: dict | None, arch: str | None, *, here: str = "", known: dict[str, str] | None = None, own: set[str] = frozenset(),
             judged: bool = False) -> State | None:
    """The manifest as the rule compares it: as a device with CPU ``arch`` has it, or with every CPU's files (None).
    ``here``: this device; a large file of its own isn't left out for it, so it can be deleted, nor is one it holds for a
    version (``own``: digests). ``known``: {bytes of a database: its content}, for manifests from before version 3.
    ``judged``: its time of use was held against the Hub's time (AppData._judged), not to be held against this clock."""
    if manifest is None:
        return None
    files, left = {}, dict(manifest.get("left_out") or {})
    parts = [("", view(manifest, arch))] if arch else [("", view(manifest, "")), *((f"{cpu}:", rows) for cpu, rows in (manifest.get("arch_files") or {}).items())]
    for start, rows in parts:
        for rel, entry in rows.items():
            if entry["t"] == "d" or unit_of(rel) != rel and unit_of(rel) in rows:
                continue
            if entry["t"] == "l":
                files[start + rel] = Entry(entry["to"], 0, 0, "link")
                continue
            kind = "db" if entry.get("k") == "db" else "settings" if rel in SETTINGS_KEYFILES else "file" if manifest.get("v") == 3 else ""
            digest = entry.get("c") or (known or {}).get(_bytes_key(rows, rel)) or entry["h"]
            files[start + rel] = Entry(digest, entry["s"], entry["m"], kind)
            if entry.get("large") and entry["large"] != here and entry["h"] not in own:
                left[start + rel] = TOO_LARGE
    for path, dump in (manifest.get("dconf") or {}).items():
        if dump.strip():
            files[f"dconf:{path}"] = Entry(hashlib.sha256(dump.encode()).hexdigest(), len(dump), 0, "settings")
    emptied = bool(manifest.get("emptied")) and not files
    return State(manifest.get("state") or content_id(files, None, emptied), manifest.get("parent") or "", manifest.get("device") or "",
                 parse_use(manifest.get("used")) if judged else _use(manifest.get("used")), files, left, emptied)


def _use(value: object) -> Use | None:
    """A use as a state names it; one that is ahead of now has no time (it would win for ever)."""
    return parse_use(value, now=int((time.time() + AHEAD) * 1000))


def pieces(manifest: dict) -> set[str]:
    """Every piece a manifest's files are in."""
    return {part[0] for rows in (manifest.get("files") or {}, *(manifest.get("arch_files") or {}).values()) for entry in rows.values()
            for part in [*(entry.get("p") or []), *(entry.get("pad") or [])]}


class Uploads:
    def __init__(self, engine: Engine, zone: str, spool: Path) -> None:
        self.engine, self.zone = engine, zone
        self.spool = spool
        spool.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.pending: dict[str, Path] = {}
        self.bytes = 0

    def add(self, data: bytes, pad_to: int | None = None) -> list:
        """Seal one piece now (to the spool); returns its manifest reference [blob, generation]."""
        blob, generation, sealed = self.engine.seal_blob(self.zone, data, pad_to)
        if blob not in self.pending:
            path = self.spool / blob
            path.write_bytes(sealed)
            self.pending[blob] = path
        return [blob, generation]

    def send(self) -> int:
        ids = list(self.pending)
        random.SystemRandom().shuffle(ids)        # the check, too, doesn't show which pieces belong together (S6)
        missing = self.engine.missing(self.zone, ids)
        order = [blob for blob in ids if blob in missing]
        random.SystemRandom().shuffle(order)
        for blob in order:
            sealed = self.pending[blob].read_bytes()
            self.engine.upload(self.zone, blob, sealed)
            self.bytes += len(sealed)
        return self.bytes

    def close(self) -> None:
        shutil.rmtree(self.spool, ignore_errors=True)


def _inode(folder: Path) -> int:
    return folder.stat().st_ino if folder.is_dir() else 0


def apart(local: LocalState, app: str) -> set[str]:
    """The app's files that stay on this device only, as of the last look (AppData._note_left)."""
    return {rel for rel, mark in local.get(f"apart:app:{app}", {}).items() if mark[0]}
