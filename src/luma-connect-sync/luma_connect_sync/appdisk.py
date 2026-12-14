# SPDX-License-Identifier: Apache-2.0
"""What has to be on the disk before something else may go (app data contract, decision 22)."""
from __future__ import annotations

import ctypes
import os
import stat
import sys
from pathlib import Path


def sync_folder(folder: Path) -> None:
    """Its names are on the disk: a rename in it is."""
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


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
