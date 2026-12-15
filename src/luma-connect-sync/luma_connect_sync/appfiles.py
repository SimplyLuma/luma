# SPDX-License-Identifier: Apache-2.0
"""The files of one app's folder: opening them safely, their names, databases and the state they make."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import re
import shutil
import stat
import time
from collections.abc import Set
from pathlib import Path

from . import digests
from .appstate import Entry, LARGE as TOO_LARGE, State, content_id, covered, in_folder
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
    heads = {}
    for rel, info in here.items():
        if stat.S_ISREG(info.st_mode):
            heads[rel] = b""
            if rel in found and info.st_size >= 100:
                with contextlib.suppress(OSError), open(folder / rel, "rb") as stream:
                    heads[rel] = stream.read(20)
    databases = {unit_of(rel) for rel in digests.database_files(heads)}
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


def everything(folder: Path, closed=lambda _rel: False):
    """(path, lstat) of all there is in the folder, parents first. Raises SnapshotAborted where it can't look.
    ``closed``: folders it doesn't go into."""
    try:
        yield from digests.everything(folder, closed)
    except (digests.Unreadable, digests.TooMuch) as error:
        raise SnapshotAborted(f"the folder can't be read: {error}") from None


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


def plain(manifest: dict) -> str:
    """A manifest as this device notes it: without what only counts while it is worked on."""
    return json.dumps({key: value for key, value in manifest.items() if not key.startswith("_")})


def remove_tree(folder: Path) -> None:
    """Delete a folder of this service's own, read-only folders in it too: what stayed would keep its files' space."""
    with contextlib.suppress(OSError):
        digests.remove(folder)


def without(manifest: dict, units: set[str]) -> dict:
    """The manifest with these units left out, for every CPU."""
    def rest(files: dict) -> dict:
        return {rel: entry for rel, entry in files.items() if unit_of(rel) not in units}
    return {**manifest, "files": rest(manifest.get("files") or {}),
            "arch_files": {arch: rest(files) for arch, files in (manifest.get("arch_files") or {}).items()},
            **({"chosen": without(manifest["chosen"], units)} if manifest.get("chosen") else {})}


def names_files(manifest: dict | None) -> bool:
    """Whether a state says anything about the app's folder: it names files, or that the person deleted the last one. One
    with neither holds settings only: the folder was missing, or never had a file."""
    return bool((manifest or {}).get("emptied")) or any(
        entry["t"] != "d" for rows in ((manifest or {}).get("files") or {}, *((manifest or {}).get("arch_files") or {}).values()) for entry in rows.values())


def part_of(manifest: dict) -> str:
    """What a version says about the app's files, for its row: "" holds them, "emptied" the person had deleted the last one,
    "settings" nothing."""
    return "settings" if not names_files(manifest) else "" if names_files({**manifest, "emptied": False}) else "emptied"


def _not_held(manifest: dict, files: dict[str, dict]) -> dict[str, dict[str, dict]]:
    """{unit: its files} of the large files a state knows of and didn't have when it was made: it says it left them out, or
    that they are on another device than its own. A state that says neither had them."""
    left, device, out = manifest.get("left_out") or {}, manifest.get("device"), {}      # type: ignore[var-annotated]
    for rel, entry in files.items():
        if entry.get("large") and (rel in left or device and entry["large"] != device):
            out.setdefault(unit_of(rel), {})[rel] = entry
    return out


def _as_it_is(here: dict, account: dict, arch: str) -> dict[str, dict]:
    """The files as they are now: what is in this device's folder, and as the account has it what this device only passes on
    or hasn't taken yet. A large file of its own that isn't in its folder was deleted there."""
    mine, left = view(here, arch), here.get("left_out") or {}
    out = {rel: entry for rel, entry in view(account, arch).items()
           if rel in mine or not names_files(here) or not entry.get("large") or entry["large"] != here.get("device")}
    out.update({rel: entry for rel, entry in mine.items() if (entry["large"] == here.get("device") and not entry.get("wanted") if entry.get("large") else rel not in left)})
    return out


def decided(version: dict, here: dict, account: dict, arch: str, held: Set[str] = frozenset(), undo: bool = False) -> dict:
    """What a kept version makes of the app's data: it decides about the parts it names, and what it doesn't name stays as it
    is. The parts are the folder (one folder is one state: what a version that names it lacks isn't in it), each CPU's own
    files and the settings. Every path it says it left out stays as it is now, and so does a large file it didn't have
    (_not_held) where something else has its place, unless this device has it (``held``: the digests of those). Any other large
    file comes back: the state names it as "wanted" until a device that has it, this one or another, has put it there.
    ``undo``: the version was the account's state until the person chose another, so all it names was in use. ``here``: this
    device's folder (look), ``account``: the account's state; a folder that says nothing itself stays as the account has it."""
    still = here if names_files(here) else account
    out = {**version, "files": dict(version["files"]), "arch_files": dict(version.get("arch_files") or {}), "dconf": dict(version.get("dconf") or {})}
    if version.get("v") != 3:                       # before version 3 a state named the settings it could read, and no others
        out["dconf"] = {**(here.get("dconf") or {}), **out["dconf"]}
    if not names_files(version):
        out.update({key: still.get(key) for key in ("v", "files", "left_out", "tied", "emptied")}, arch_files=dict(still.get("arch_files") or {}))
        out.update(files=dict(out["files"]), tied=out["tied"] or [])
    files = out["files"]

    def free(rel: str) -> bool:
        above = rel.split("/")
        return (rel not in files or bool(files[rel].get("arch"))) and all(
            files.get("/".join(above[:i]), {"t": "d"})["t"] == "d" for i in range(1, len(above)))
    absent = {rel for rel in version.get("left_out") or {} if rel not in version["files"]}
    whole, rows = names_files(version), view(out, arch)
    passed = _not_held(version if whole else still, rows)
    units: dict[str, dict[str, dict]] = {} if whole else passed
    for rel, entry in rows.items() if whole else ():
        if entry.get("large"):
            units.setdefault(unit_of(rel), {})[rel] = entry
    now = _as_it_is(here, account, arch) if absent or units else {}
    places, known = {unit_of(rel) for rel in now}, {entry["h"]: entry["large"] for entry in now.values() if entry.get("large")}
    for unit, members in units.items():
        for rel in members:
            files.pop(rel, None)
            if rel in out["arch_files"].get(arch, {}):
                out["arch_files"][arch] = {name: entry for name, entry in out["arch_files"][arch].items() if name != rel}
        back = undo or unit not in passed or unit not in places or all(entry["h"] in held for entry in members.values())
        if whole and back and any(now.get(rel, {}).get("h") != entry["h"] for rel, entry in members.items()):
            files.update({rel: {**entry, "large": here["device"] if entry["h"] in held else known.get(entry["h"], entry["large"]), "wanted": True}
                          for rel, entry in members.items()})
        else:
            absent.add(unit)
    files.update({rel: entry for rel, entry in now.items() if (covered(rel, absent) or covered(unit_of(rel), absent)) and free(rel)})
    for cpu in {*(still.get("arch_files") or {}), *(account.get("arch_files") or {})} - set(out["arch_files"]):
        rows = ((still if cpu == arch else account).get("arch_files") or {}).get(cpu) or {}
        if rows := {rel: entry for rel, entry in rows.items() if free(rel)}:
            out["arch_files"][cpu] = rows
            if cpu == arch:
                files.update(rows)
    return {**out, "state": state_of({**out, "state": ""}, None).id}        # type: ignore[union-attr]


def passed_on(base: dict | None) -> dict | None:
    """What this device hands on without having it itself: as the common state has it, or, while a version the person chose
    here isn't sent yet, as that has it ("chosen", noted with the common state and gone with it)."""
    return (base or {}).get("chosen") or base


DATABASE_NAMES = (".db", ".db3", ".sqlite", ".sqlite3", ".realm", ".mdb", ".ldb", ".kdbx")
DATABASE_PARTS = ("CURRENT", "MANIFEST-*", "*.ldb", "LOCK")       # LevelDB: a folder of files that are one database


def _names(folder: Path) -> list[str]:
    try:
        return os.listdir(folder)
    except OSError:
        return []


def database_digest(folder: Path, rel: str, members: list[str], scratch: Path) -> str | None:
    """What is in the SQLite database ``rel`` (digests.Digests.database), read once and noted nowhere else than in
    ``scratch``. None where it can't be told."""
    scratch.mkdir(mode=0o700)
    root, known = digests.open_folder(folder), digests.Digests(scratch / "digests.db")
    try:
        return known.database(root, rel, {member: os.lstat(folder / member) for member in members}).digest or None
    except (OSError, digests.Changed, digests.Unreadable):
        return None
    finally:
        known.close()
        os.close(root)
        remove_tree(scratch)


def share(before: list[str], now: list[str]) -> float | None:
    """How much of the rows of ``before`` that can be compared is still there. None: the samples don't tell."""
    if len(now) >= digests.SAMPLE:                      # only the smallest are known: what lies above isn't proof of anything
        before = [row for row in before if row <= now[-1]]
        if not before:
            return None
    return len(set(before) & set(now)) / len(before) if before else 1.0


def shares(before: list[str] | None, now: list[str] | None, part: float = 0.5) -> bool | None:
    """Whether a database came from the one ``before`` was: this part of the rows that can be compared is still in it.
    None: its sample doesn't tell."""
    if before is None or now is None or (left := share(before, now)) is None:
        return None
    return left >= part


ENOUGH = 16             # rows a database has to have had before it says anything by itself (measured: tests/db_shapes.py)
LOGS = re.compile(r"(?i)(^|/)logs?(/|$)|\.log(\.|$)")
FEW = 0.25              # of them may be in a new one as well: what the app itself writes into it


def replaced_library(known: list | None, now: list | None, whole: int) -> str:
    """What became of a database, by how much of what was in it is gone:
    "anew": the app made a new one. "small": the same, but it had few rows, so it says nothing alone; "tiny": and it has more
    than half as many; "less": and most of them are still there (an app's own first rows), or the app always writes new files.
    "most": most of it, in another file (told). "" else: what it lost is in the state that is kept anyway (45 a).
    ``known``, ``now``: [content, which file, some rows, how many, changes counted, size, what was in the new files the app
    was seen to save it as (AppData._remember_rows)]; ``whole``: the rows of all the app's databases.

    Another database is one with fewer changes counted (that only grows), another file, or a smaller one: with half of the
    rows at most the app began anew. Of an app that writes a new file each time it saves only the count tells this; else
    nearly all of what was its largest has to be gone."""
    if not known or not known[2] or now is None:
        return ""
    if now[2] is None:
        return ""
    had, has, (count, size, renews), (counts, sizes) = known[3], now[3], known[4:7], now[4:6]
    left = share(known[2], now[2]) if now[2] else 0.0
    if left is None:
        return ""
    left, fewer = min(left, has / had), 2 * has <= had
    other = now[1] != known[1] or sizes < size and counts is not None and counts in (count, 1, 2, 3, 4)
    renews = len([one for one in renews or () if one != now[0]]) >= 2        # the first time nobody can tell
    proven = count is not None and counts is not None and counts < count and not (renews and count <= 4) or not renews and other     # a file just written counts 1 to 4
    if had < ENOUGH:
        if left == 1 or not (proven and not renews or other and has < had and left <= 0.5):
            return ""
        return "less" if left > 0.5 or renews and not fewer else "small" if fewer and had >= 4 else "tiny"
    if fewer and (proven or other and left <= FEW and 2 * had >= whole):
        return "anew"
    return "most" if proven and has + ENOUGH <= had or fewer and (other or sizes < size) else ""


def shrunk_library(before: dict[str, dict], now: dict[str, dict]) -> bool:
    """Whether the file with most of what the app had beside databases and logs lost nearly all it held. Nothing tells who did
    that, the app that began anew or the person who deleted the last of it: a change, with the state before kept."""
    had = {rel: entry["s"] for rel, entry in before.items() if entry["t"] == "f" and not entry.get("k") and not entry.get("arch") and not LOGS.search(rel)}
    return any(size >= 1024 and 2 * size > sum(had.values()) and now.get(rel, {}).get("t") == "f" and 8 * now[rel]["s"] <= size
               for rel, size in had.items())


def _held(manifest: dict | None):
    """What a state holds (45 a), each with the bytes that hold it as well: a database by what is in it (its content id: a log or
    another layout of the same rows is no other content) or by the bytes of its file and log, any other file by its bytes, a link
    by where it points, each part of the settings by its text. Wherever it lies."""
    for rows in ((manifest or {}).get("files") or {}, *((manifest or {}).get("arch_files") or {}).values()):
        for rel, entry in rows.items():
            if entry["t"] == "d" or unit_of(rel) != rel and (rows.get(unit_of(rel)) or {}).get("t") == "f":
                continue                # a log is part of its database: the two together are what it holds
            if entry["t"] == "l":
                yield "l:" + entry["to"], ()
            elif entry.get("c"):
                yield entry["c"], (_unit(rows, rel),)
            else:
                yield _unit(rows, rel), ()

    for path, dump in ((manifest or {}).get("dconf") or {}).items():
        if dump.strip():
            yield f"dconf:{path}:{hashlib.sha256(dump.encode()).hexdigest()}", ()


def _unit(rows: dict, rel: str) -> str:
    """The bytes of a file with its log: the same file beside another log is other content (45 a)."""
    return "+".join((rows.get(one) or {}).get("h", "") if (rows.get(one) or {}).get("t") == "f" else "" for one in (rel, rel + "-wal", rel + "-journal"))


def lacks(before: dict | None, after: dict | None) -> bool:
    """Whether ``after`` lacks any content of ``before``: then ``before`` is kept when ``after`` takes its place in the account."""
    have = {one for content, members in _held(after) for one in (content, *members)}
    have |= {_unit(rows, rel) for rows in ((after or {}).get("files") or {}, *((after or {}).get("arch_files") or {}).values()) for rel, entry in rows.items() if entry["t"] == "f"}
    return any(content not in have and not (members and set(members) <= have) for content, members in _held(before))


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
    emptied = bool(manifest.get("emptied")) and not in_folder(files)
    return State(manifest.get("state") or content_id(files, None, emptied), manifest.get("parent") or "", manifest.get("device") or "",
                 parse_use(manifest.get("used")) if judged else _use(manifest.get("used")), files, left, emptied, frozenset(manifest.get("tied") or ()))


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
