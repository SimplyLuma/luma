# SPDX-License-Identifier: Apache-2.0
"""An app and its own synced folder: the other device's state, and files that stay on this device.

An app's folder is one state, taken whole or not at all. An app that can merge asks for the state that was kept when
its own was chosen (``other_state``), merges, and says so (``merged``). Nothing depends on it: an app that never asks
is covered by the rule, and the kept version stays either way.

An app names nothing here but files of its own: every call works on the folder of the app the portal's caller is, and
a version is looked up among that app's own. The state is handed out as a copy in the app's own ``cache`` (which never
syncs), because that is what its sandbox can see. The app can write there at any time, so every step on that side goes
through a directory descriptor and follows no link.
"""
from __future__ import annotations

import errno
import fcntl
import fnmatch
import json
import os
import re
import secrets
import stat
import threading
from pathlib import Path
from typing import Callable

from ..account import SyncStateError
from .limits import ApiError

GIVEN = "luma-other-state"                     # beneath the app's cache
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:-]{0,127}")
MAX_GLOBS, MAX_GLOB = 64, 200
SQLITE_MAGIC = b"SQLite format 3\0"
SQLITE_SUFFIXES = ("-wal", "-shm", "-journal")
FICLONE = 0x40049409
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
NO_ROOM = (errno.ENOSPC, errno.EDQUOT)


# ---------------------------------------------------------------- files of this device

def check_globs(globs: object) -> list[str]:
    """Paths from the top of the app's folder; ``*``, ``?`` and ``[…]`` match within one name, and a name that is a
    folder covers all beneath it."""
    if not isinstance(globs, (list, tuple)):
        raise ApiError("invalid", "Device files are a list of paths.")
    if len(globs) > MAX_GLOBS:
        raise ApiError("invalid", f"At most {MAX_GLOBS} device files.")
    out: list[str] = []
    for glob in globs:
        if not isinstance(glob, str) or not glob or len(glob) > MAX_GLOB or any(ord(c) < 32 or c == "\\" for c in glob):
            raise ApiError("invalid", f"A device file is a path of 1 to {MAX_GLOB} characters.")
        parts = glob.rstrip("/").split("/")
        if glob.startswith("/") or any(p in ("", ".", "..") for p in parts):
            raise ApiError("invalid", "A device file is a path from the top of the app's folder, without '..'.")
        if not re.search(r"[0-9A-Za-z]", parts[0]) or len(parts) == 1 and parts[0] in ("data", "config"):
            raise ApiError("invalid", "A device file can't stand for the whole folder.")
        clean = "/".join(parts)
        if clean not in out:
            out.append(clean)
    return out


def covers(glob: str, rel: str) -> bool:
    """Whether a device file pattern covers this path (itself or a folder above it)."""
    want, have = glob.split("/"), rel.split("/")
    return len(have) >= len(want) and all(fnmatch.fnmatchcase(h, w) for w, h in zip(want, have))


def covered(globs, rel: str) -> bool:
    return any(covers(glob, rel) for glob in globs)


def is_database(dir_fd: int, name: str) -> bool:
    if name.endswith(SQLITE_SUFFIXES):
        return True
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    except OSError:
        return False
    try:
        return stat.S_ISREG(os.fstat(fd).st_mode) and os.pread(fd, len(SQLITE_MAGIC), 0) == SQLITE_MAGIC
    except OSError:
        return False
    finally:
        os.close(fd)


def hidden_database(folder: Path, globs: list[str]) -> str:
    """The first database these patterns would leave out, or "". Only folders a pattern reaches are read."""
    def reaches(parts: tuple[str, ...]) -> bool:
        return any(all(fnmatch.fnmatchcase(h, w) for w, h in zip(glob.split("/"), parts)) for glob in globs)

    def look(dir_fd: int, above: tuple[str, ...]) -> str:
        with os.scandir(dir_fd) as entries:
            rows = [(e.name, e.is_dir(follow_symlinks=False), e.is_file(follow_symlinks=False)) for e in entries]
        for name, is_dir, is_file in rows:
            parts = (*above, name)
            if is_dir and reaches(parts):
                try:
                    child = os.open(name, DIR, dir_fd=dir_fd)
                except OSError:
                    continue
                try:
                    if found := look(child, parts):
                        return found
                finally:
                    os.close(child)
            elif is_file and covered(globs, "/".join(parts)) and is_database(dir_fd, name):
                return "/".join(parts)
        return ""
    try:
        top = os.open(folder, DIR)
    except OSError:
        return ""
    try:
        return look(top, ())
    finally:
        os.close(top)


class DeviceFiles:
    """What each app declared, on this device only. The snapshot reads ``of(app)`` and lists what it leaves out as
    "device"; a database that came to match later is still part of the state."""

    def __init__(self, path: Path) -> None:
        self.path, self.lock = path, threading.Lock()

    def _read(self) -> dict:
        try:
            value = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def of(self, app: str) -> list[str]:
        try:
            return check_globs(self._read().get(app, []))
        except ApiError:
            return []

    def set(self, app: str, globs: list[str]) -> bool:
        with self.lock:
            value = self._read()
            if value.get(app, []) == globs:
                return False
            value.pop(app, None)
            if globs:
                value[app] = globs
            temporary = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}")
            with open(temporary, "w") as out:
                json.dump(value, out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.path)
            return True


# ---------------------------------------------------------------- the copy in the app's cache

def _remove(dir_fd: int, name: str) -> None:
    """Remove a file or a tree by descriptor: a link is unlinked, never followed."""
    try:
        fd = os.open(name, DIR, dir_fd=dir_fd)
    except NotADirectoryError:
        os.unlink(name, dir_fd=dir_fd)
        return
    except FileNotFoundError:
        return
    except OSError as error:
        if error.errno != errno.ELOOP:
            raise
        os.unlink(name, dir_fd=dir_fd)
        return
    try:
        os.fchmod(fd, 0o700)
        for child in os.listdir(fd):
            _remove(fd, child)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=dir_fd)


def _enter(dir_fd: int, name: str) -> int:
    """The folder ``name`` beneath ``dir_fd``, made if it isn't there; refused if it is a link or a file."""
    try:
        os.mkdir(name, 0o700, dir_fd=dir_fd)
    except FileExistsError:
        pass
    return os.open(name, DIR, dir_fd=dir_fd)


def _copy_file(source: int, target: int) -> None:
    try:
        fcntl.ioctl(target, FICLONE, source)            # shares the blocks where the file system can
        return
    except OSError as error:
        if error.errno in NO_ROOM:
            raise
    while chunk := os.read(source, 1024 * 1024):
        view = memoryview(chunk)
        while view:
            view = view[os.write(target, view):]


def _copy_tree(source: int, target: int) -> None:
    for name in os.listdir(source):
        info = os.stat(name, dir_fd=source, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            os.symlink(os.readlink(name, dir_fd=source), name, dir_fd=target)
        elif stat.S_ISDIR(info.st_mode):
            os.mkdir(name, 0o700, dir_fd=target)
            below, into = os.open(name, DIR, dir_fd=source), -1
            try:
                into = os.open(name, DIR, dir_fd=target)
                _copy_tree(below, into)
                os.fchmod(into, 0o500)
            finally:
                os.close(below)
                if into >= 0:
                    os.close(into)
        elif stat.S_ISREG(info.st_mode):
            have = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=source)
            into = -1
            try:
                into = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=target)
                _copy_file(have, into)
                os.utime(into, ns=(info.st_atime_ns, info.st_mtime_ns))
                os.fchmod(into, 0o500 if info.st_mode & 0o100 else 0o400)
            finally:
                os.close(have)
                if into >= 0:
                    os.close(into)


class OneState:
    """``source(binding)`` gives the AppData of that sign-in, or None: other_state(app) -> {id, device, time} | None,
    open_version(app, id) -> folder, merged(app, id). ``folder_of(app)`` gives the app's own folder, or None."""

    def __init__(self, state: Path) -> None:
        self.device_files = DeviceFiles(state)
        self.source: Callable[[object], object | None] = lambda _binding: None
        self.folder_of: Callable[[str], Path | None] = lambda _app: None
        self.changed: Callable[[str], None] = lambda _app: None
        self._locks: dict[str, threading.Lock] = {}

    def _lock(self, app: str) -> threading.Lock:
        return self._locks.setdefault(app, threading.Lock())

    def other_state(self, ctx) -> tuple[str, str, str, int]:
        """(id, path, device, time in ms); id "" when there is none."""
        app = ctx.caller.app
        source, folder = self.source(ctx.binding), self.folder_of(app)
        if source is None or folder is None:
            return "", "", "", 0            # not known now: what the app was given stays where it is
        try:
            other = source.other_state(app)
        except SyncStateError as error:
            if error.code == "no_room":
                raise ApiError("quota", "There is no room on this device for the other state.", "disk") from None
            raise ApiError("failed", str(error)) from None
        with self._lock(app):
            if not other:
                self._clear(folder)
                return "", "", "", 0
            version = str(other["id"])
            if not VERSION.fullmatch(version):
                raise ApiError("failed", "This version has no usable id.")
            path = self._give(folder, version, lambda: Path(source.open_version(app, version)))
        return version, str(path), str(other.get("device") or ""), int(other.get("time") or 0) * 1000

    def merged(self, ctx, version: str) -> None:
        app = ctx.caller.app
        source, folder = self.source(ctx.binding), self.folder_of(app)
        other = source.other_state(app) if source is not None and folder is not None else None
        if not other or str(other["id"]) != version:
            raise ApiError("not_found", "That isn't the other state of this app any more.")
        source.merged(app, version)
        with self._lock(app):
            self._clear(folder)
        self.changed(app)

    def left_out(self, ctx) -> list[tuple[str, str]]:
        """The large files of the state in use here that are on another device only: (path from the top of the app's folder,
        the name the person gave that device)."""
        source = self.source(ctx.binding)
        return [(str(path), str(device)) for path, device in source.only_elsewhere(ctx.caller.app)] if source is not None else []

    def set_device_files(self, ctx, globs: object) -> None:
        app = ctx.caller.app
        clean = check_globs(globs)
        folder = self.folder_of(app)
        if folder is not None and clean and (found := hidden_database(folder, clean)):
            raise ApiError("refused", f"{found} is a database. Other files may depend on it, so it stays in the app's state.")
        if self.device_files.set(app, clean):
            self.changed(app)

    def _give(self, folder: Path, version: str, find: Callable[[], Path]) -> Path:
        path = folder / "cache" / GIVEN / version
        fds: list[int] = []
        partial = ""
        try:
            fds.append(os.open(folder, DIR))
            fds.append(_enter(fds[-1], "cache"))
            fds.append(_enter(fds[-1], GIVEN))
            for name in os.listdir(fds[-1]):
                if name != version:
                    _remove(fds[-1], name)              # an older one, or a copy that was cut off
            try:
                os.close(os.open(version, DIR, dir_fd=fds[-1]))
                return path
            except FileNotFoundError:
                pass
            fds.append(os.open(find(), DIR))
            partial = f".{secrets.token_hex(8)}"
            fds.append(_enter(fds[2], partial))
            _copy_tree(fds[3], fds[4])
            os.rename(partial, version, src_dir_fd=fds[2], dst_dir_fd=fds[2])
            os.fchmod(fds[4], 0o500)
            partial = ""
            return path
        except OSError as error:
            if error.errno in NO_ROOM:
                raise ApiError("quota", "There is no room on this device for the other state.", "disk") from None
            raise ApiError("failed", "The other state can't be put in the app's folder.") from None
        finally:
            if partial:
                try:
                    _remove(fds[2], partial)
                except OSError:
                    pass
            for fd in fds:
                os.close(fd)

    def _clear(self, folder: Path) -> None:
        fds: list[int] = []
        try:
            fds.append(os.open(folder, DIR))
            fds.append(os.open("cache", DIR, dir_fd=fds[-1]))
            _remove(fds[-1], GIVEN)
        except OSError:
            pass                                        # nothing there, or the app put something else in its place
        finally:
            for fd in fds:
                os.close(fd)
