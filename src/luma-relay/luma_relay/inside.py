"""A program's own folder, handled from outside.

What runs in the sandbox can put anything into its folder: links, pipes, any
name. So nothing out here follows what it finds there. Folders are entered one
by one and never through a link, a file is read only if it is a plain file, and
a file is replaced, never written through. What the computer itself relies on
(record, lock, log) is not in this folder at all: ``registry.state_root``.
"""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
import unicodedata
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Iterator

from .errors import RelayError

#: On the way to a folder it only has to be there, not to be readable.
_THROUGH = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
#: O_NONBLOCK: opening a pipe would wait for somebody to write to it.
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
#: The folders of an environment a program may write to; the one they are in is read-only for it.
WRITABLE = ("prefix", "payload", "cache")
MOST_FILES = 200_000


def one_line(text: str) -> bool:
    """Whether a name is one that fits in a line: nothing in it that ends or hides it."""
    return not any(unicodedata.category(character) in {"Cc", "Cs", "Zl", "Zp"} for character in text)


def _parts(relative: str | PurePosixPath) -> tuple[str, ...]:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("not a place inside the folder")
    return path.parts


class Folder:
    """One folder, held open: what happens to its name afterwards changes nothing."""

    def __init__(self, descriptor: int) -> None:
        self.descriptor = descriptor

    def __enter__(self) -> "Folder":
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()

    def close(self) -> None:
        if self.descriptor >= 0:
            os.close(self.descriptor)
            self.descriptor = -1

    def names(self) -> list[str]:
        # Opened anew: on Btrfs a folder that is open doesn't list what came since its last listing.
        descriptor = os.open(".", _FOLDER, dir_fd=self.descriptor)
        try:
            return os.listdir(descriptor)
        finally:
            os.close(descriptor)

    def mode(self, name: str) -> int:
        """The kind of an entry itself, 0 when there is none."""
        try:
            return os.stat(name, dir_fd=self.descriptor, follow_symlinks=False).st_mode
        except OSError:
            return 0

    def is_file(self, name: str) -> bool:
        return stat.S_ISREG(self.mode(name))

    def is_folder(self, name: str) -> bool:
        return stat.S_ISDIR(self.mode(name))

    def link_target(self, name: str) -> str | None:
        try:
            return os.readlink(name, dir_fd=self.descriptor)
        except OSError:
            return None

    def sub(self, name: str, *, make: bool = False, flags: int = _FOLDER) -> "Folder":
        if make:
            try:
                os.mkdir(name, 0o755, dir_fd=self.descriptor)
            except FileExistsError:
                pass
        return Folder(os.open(name, flags, dir_fd=self.descriptor))

    def open(self, name: str) -> BinaryIO:
        descriptor = os.open(name, _FILE, dir_fd=self.descriptor)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise OSError("not a plain file")
        return os.fdopen(descriptor, "rb")

    def remove(self, name: str) -> None:
        try:
            os.unlink(name, dir_fd=self.descriptor)
        except FileNotFoundError:
            pass

    def create(self, name: str, mode: int = 0o600) -> BinaryIO:
        """A new file under a name nobody has; never one that is there."""
        self.remove(name)
        return os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode,
                                 dir_fd=self.descriptor), "wb")

    def rename(self, old: str, new: str) -> None:
        os.replace(old, new, src_dir_fd=self.descriptor, dst_dir_fd=self.descriptor)

    def _temporary(self) -> str:
        return f".luma-{next(tempfile._get_candidate_names())}"

    def write(self, name: str, content: bytes | BinaryIO, mode: int = 0o600) -> None:
        temporary = self._temporary()
        try:
            with self.create(temporary, mode) as output:
                if isinstance(content, bytes):
                    output.write(content)
                else:
                    shutil.copyfileobj(content, output, 1024 * 1024)
            self.rename(temporary, name)
        except BaseException:
            self.remove(temporary)
            raise

    def link(self, name: str, target: str | Path) -> None:
        temporary = self._temporary()
        os.symlink(target, temporary, dir_fd=self.descriptor)
        try:
            self.rename(temporary, name)
        except BaseException:
            self.remove(temporary)
            raise


def enter(root: Path, relative: str | PurePosixPath = "", *, make: bool = False) -> Folder:
    """A folder below ``root``; OSError when a link or something else is in the way."""
    parts = _parts(relative)
    folder = Folder(os.open(root, _THROUGH if parts else _FOLDER))
    for index, part in enumerate(parts, start=1):
        try:
            inner = folder.sub(part, make=make, flags=_FOLDER if index == len(parts) else _THROUGH)
        finally:
            folder.close()
        folder = inner
    return folder


def plain(path: Path) -> BinaryIO:
    """Any file, opened only if it is one."""
    descriptor = os.open(path, _FILE)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise OSError("not a plain file")
    return os.fdopen(descriptor, "rb")


def _split(relative: str | PurePosixPath) -> tuple[PurePosixPath, str]:
    path = PurePosixPath(*_parts(relative))
    return path.parent, path.name


def read(root: Path, relative: str, limit: int) -> bytes:
    """A whole file; OSError when it is not one, or larger than anything that belongs there."""
    parent, name = _split(relative)
    with enter(root, parent) as folder, folder.open(name) as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise OSError("too large")
    return content


def write(root: Path, relative: str, content: bytes) -> None:
    parent, name = _split(relative)
    with enter(root, parent) as folder:
        folder.write(name, content)


def is_file(root: Path, relative: str) -> bool:
    parent, name = _split(relative)
    try:
        with enter(root, parent) as folder:
            return folder.is_file(name)
    except OSError:
        return False


def files(root: Path, relative: str, suffix: str) -> Iterator[PurePosixPath]:
    """The plain files below a folder whose names end like this, as places below ``root``."""
    try:
        top = enter(root, relative)
    except OSError:
        return
    seen = 0
    with top:
        for parent, folders, names, _descriptor in os.fwalk(".", dir_fd=top.descriptor):
            folders.sort()
            seen += len(folders) + len(names)
            if seen > MOST_FILES:
                return
            for name in sorted(names):
                if name.lower().endswith(suffix) and one_line(name):
                    try:
                        plain_file = stat.S_ISREG(os.stat(name, dir_fd=_descriptor, follow_symlinks=False).st_mode)
                    except OSError:
                        continue  # a helper of the installer is still tidying up
                    if plain_file:
                        yield PurePosixPath(relative, parent, name)


class File:
    """A file in there, for code that reads a ``Path``."""

    def __init__(self, root: Path, relative: str | PurePosixPath) -> None:
        self._root, self._relative = root, PurePosixPath(*_parts(relative))
        self.name, self.stem, self.suffix = self._relative.name, self._relative.stem, self._relative.suffix
        self.parent = root / self._relative.parent

    def open(self, _mode: str = "rb") -> BinaryIO:
        parent, name = _split(self._relative)
        with enter(self._root, parent) as folder:
            return folder.open(name)

    def stat(self) -> os.stat_result:
        with self.open() as stream:
            return os.fstat(stream.fileno())


def check(root: Path) -> None:
    """The folders that are shown to the program are folders of its own, not links to others."""
    try:
        with enter(root) as folder:
            wrong = [name for name in WRITABLE if folder.mode(name) and not folder.is_folder(name)]
    except FileNotFoundError:
        return  # not made yet
    except OSError:
        wrong = [root.name]
    if wrong:
        raise RelayError("This program's own space is damaged. Remove the program and install it again.")
