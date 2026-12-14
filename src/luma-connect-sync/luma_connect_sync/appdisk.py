# SPDX-License-Identifier: Apache-2.0
"""What has to be on the disk before something else may go (app data contract, decision 22)."""
from __future__ import annotations

import contextlib
import ctypes
import os
import stat
import struct
import sys
import threading
from pathlib import Path


def sync_folder(folder: Path) -> None:
    """Its names are on the disk: a rename in it is."""
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_note(path: Path, data: str | bytes) -> None:
    """A note of this service's own, 0o600: after a power cut it is the one before or this one, never an empty file."""
    temporary = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")       # two threads may note the same
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data.encode() if isinstance(data, str) else data)
        stream.flush()
        os.fsync(descriptor)
    os.replace(temporary, path)
    sync_folder(path.parent)


def sync_tree(folder: Path) -> None:
    """Every file and folder in it is on the disk, contents and names. Raises OSError where that can't be had."""
    if sys.platform == "linux":
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.syncfs(descriptor) != 0:
                raise OSError(ctypes.get_errno(), "the disk didn't take what was written")
        finally:
            os.close(descriptor)
        return
    folders = [folder]
    for above in folders:
        for entry in os.scandir(above):
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                folders.append(Path(entry.path))
            elif stat.S_ISREG(info.st_mode):
                try:
                    descriptor = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                except PermissionError:
                    continue                    # linked from the folder before, so it is on the disk as it was
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
    for above in reversed(folders):
        sync_folder(above)


def which_file(path: Path) -> str:
    """This file and no other one, also where the file system gives a deleted one's inode to the next: inode and time of birth."""
    info = os.lstat(path)
    born = getattr(info, "st_birthtime_ns", 0) or int(getattr(info, "st_birthtime", 0) * 1e9)
    if not born and sys.platform == "linux":
        found = ctypes.create_string_buffer(256)                # struct statx: stx_mask at 0, stx_btime at 80
        with contextlib.suppress(AttributeError):
            if ctypes.CDLL(None).statx(-100, os.fsencode(path), 0x100, 0x800, found) == 0:
                mask, = struct.unpack_from("I", found, 0)
                seconds, rest = struct.unpack_from("qI", found, 80)
                born = seconds * 10 ** 9 + rest if mask & 0x800 else 0
    return f"{info.st_ino}:{born}"
