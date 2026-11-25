# SPDX-License-Identifier: Apache-2.0
"""Asset bytes: taking them from an app, keeping them, sealing them for the Hub, handing them back (ADR-057 §3.4, §5.3).

- In: the app passes a descriptor. It must be a sealed memfd (write, grow and
  shrink sealed) or a regular file that isn't on FUSE. The service copies it
  with ``pread`` into its own file, with a size cap and a deadline, hashing
  the copy as it goes; it never opens a path the app names. A regular file
  that changes while it is copied is refused.
- Up: the copy is cut into 1 MiB pieces, each sealed under the zone key with a
  random per-asset salt in front, so an asset's pieces are its own and can
  be deleted with it. Small assets are padded to their Padmé length, at
  least 1 KiB; large ones get random filler pieces up to Padmé(size).
- Out: ``OpenAsset`` answers a fresh memfd holding a copy, sealed against
  writes, growth and shrinking and reopened read-only, never a descriptor
  of the service's own files.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import fcntl
import hashlib
import os
import secrets
import stat
import time
from pathlib import Path

from .. import crypto
from . import beneath
from .limits import COPY_DEADLINE, ApiError

PIECE = 1024 * 1024
SALT = 16
FUSE_SUPER_MAGIC = 0x65735546
SEALS_NEEDED = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK
RESERVE = 256 * 1024 * 1024        # free space the spool always leaves on the disk


class _StatFS(ctypes.Structure):
    _fields_ = [("f_type", ctypes.c_long), ("f_bsize", ctypes.c_long), ("f_blocks", ctypes.c_ulong), ("f_bfree", ctypes.c_ulong),
                ("f_bavail", ctypes.c_ulong), ("f_files", ctypes.c_ulong), ("f_ffree", ctypes.c_ulong), ("f_fsid", ctypes.c_int * 2),
                ("f_namelen", ctypes.c_long), ("f_frsize", ctypes.c_long), ("f_flags", ctypes.c_long), ("f_spare", ctypes.c_long * 4)]


_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)


def fs_type(fd: int) -> int:
    buf = _StatFS()
    if _libc.fstatfs(fd, ctypes.byref(buf)) != 0:
        raise ApiError("bad_descriptor", "The asset's descriptor can't be examined.")
    return buf.f_type & 0xFFFFFFFF


def seals(fd: int) -> int | None:
    try:
        return fcntl.fcntl(fd, fcntl.F_GET_SEALS)
    except OSError:
        return None


def check_descriptor(fd: int) -> os.stat_result:
    """A sealed memfd or a regular file outside FUSE, readable; anything else is refused before any work."""
    try:
        info = os.fstat(fd)
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    except OSError as error:
        raise ApiError("bad_descriptor", "The asset's descriptor isn't usable.") from error
    if not stat.S_ISREG(info.st_mode):
        raise ApiError("bad_descriptor", "An asset must be a sealed memfd or a regular file.")
    if flags & getattr(os, "O_PATH", 0o10000000) or (flags & os.O_ACCMODE) not in (os.O_RDONLY, os.O_RDWR):
        raise ApiError("bad_descriptor", "The asset's descriptor can't be read.")
    current = seals(fd)
    if current is not None:
        if current & SEALS_NEEDED != SEALS_NEEDED:
            raise ApiError("bad_descriptor", "A memfd must be sealed against writes, growth and shrinking.")
        return info
    if fs_type(fd) == FUSE_SUPER_MAGIC:
        raise ApiError("bad_descriptor", "An asset can't be a file on FUSE.")
    return info


def size_of(fd: int) -> int:
    """The descriptor's size after the checks, before any copy (quotas are checked against it first, review L1)."""
    return check_descriptor(fd).st_size


def _write_all(out: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(out, view):]


def copy_in(fd: int, store, asset: str, cap: int, deadline: float = COPY_DEADLINE) -> tuple[int, str]:
    """Copy the descriptor's bytes into the store's file for ``asset``: (size, sha256). The app's offset is untouched."""
    info = check_descriptor(fd)
    if info.st_size > cap:
        raise ApiError("too_large", "The asset is larger than allowed.", "")
    room = os.statvfs(store.folder)
    if room.f_bavail * room.f_frsize < info.st_size + RESERVE:
        raise ApiError("quota", "There isn't room on this device for the asset.", "")
    sealed = seals(fd) is not None
    started = time.monotonic()
    digest = hashlib.sha256()
    size = 0
    name = store.file_name(asset)
    tmp = name + ".part"
    folder = store.files_fd()
    try:
        out = beneath.open_beneath(folder, tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            while True:
                if time.monotonic() - started > deadline:
                    raise ApiError("timed_out", "Copying the asset took too long.")
                chunk = os.pread(fd, PIECE, size)
                if not chunk:
                    break
                size += len(chunk)
                if size > cap:
                    raise ApiError("too_large", "The asset is larger than allowed.")
                digest.update(chunk)
                _write_all(out, chunk)
            os.fsync(out)
            after = os.fstat(fd)
            if not sealed and (after.st_size != size or after.st_mtime_ns != info.st_mtime_ns or after.st_size != info.st_size):
                raise ApiError("bad_descriptor", "The asset changed while it was copied.")
        except BaseException:
            os.close(out)
            store.unlink(tmp)
            raise
        os.close(out)
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        os.close(folder)
    return size, digest.hexdigest()


SMALL_COPY = 4 * 1024 * 1024     # copies up to this size are sealed memfds; larger ones are private files on disk (M9)


def private_copy(store, asset: str) -> int:
    """A read-only descriptor of a private copy of the asset, never of the service's own file (§3.4).

    Up to 4 MiB: a sealed memfd. Larger: an unnamed file (O_TMPFILE) on the store's disk, a reflink where the
    filesystem has them, reopened read-only, so open copies don't sit in memory (review M9).
    """
    source = store.open_file(asset, os.O_RDONLY)
    try:
        size = os.fstat(source).st_size
        if size <= SMALL_COPY:
            fd = os.memfd_create("luma-sync-asset", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
            try:
                os.sendfile(fd, source, 0, size) if size else None
                fcntl.fcntl(fd, fcntl.F_ADD_SEALS, SEALS_NEEDED | fcntl.F_SEAL_SEAL)
                return os.open(f"/proc/self/fd/{fd}", os.O_RDONLY | os.O_CLOEXEC)
            finally:
                os.close(fd)
        fd = os.open(store.folder, os.O_RDWR | os.O_TMPFILE | os.O_CLOEXEC, 0o400)
        try:
            try:
                fcntl.ioctl(fd, 0x40049409, source)          # FICLONE: share the blocks, copy on write
            except OSError:
                done = 0
                while done < size:
                    sent = os.sendfile(fd, source, done, min(size - done, 1 << 30))
                    if sent <= 0:
                        break
                    done += sent
            return os.open(f"/proc/self/fd/{fd}", os.O_RDONLY | os.O_CLOEXEC)
        finally:
            os.close(fd)
    finally:
        os.close(source)


# ---------------------------------------------------------------- pieces

def piece_plan(size: int) -> tuple[int, int, int]:
    """(real pieces, filler pieces, padded plaintext length per piece)."""
    if size <= PIECE:
        return 1, 0, SALT + max(1024, crypto.padme(max(size, 1)))
    real = (size + PIECE - 1) // PIECE
    total = (crypto.padme(size) + PIECE - 1) // PIECE
    return real, max(0, total - real), SALT + PIECE


def upload(engine, zone: str, store, asset: str, size: int, salt: bytes) -> tuple[list[str], list[str], int]:
    """Seal and upload an asset's pieces: (piece ids, filler ids, bytes sent)."""
    real, fillers, pad_to = piece_plan(size)
    ids, filler_ids, sent = [], [], 0
    source = store.open_file(asset, os.O_RDONLY)
    try:
        for index in range(real):
            data = salt + os.pread(source, PIECE, index * PIECE)
            blob, _gen, sealed = engine.seal_blob(zone, data, pad_to)
            if blob in engine.missing(zone, [blob]):
                engine.upload(zone, blob, sealed)
                sent += len(sealed)
            ids.append(blob)
    finally:
        os.close(source)
    for _ in range(fillers):
        data = secrets.token_bytes(SALT + 32)
        blob, _gen, sealed = engine.seal_blob(zone, data, pad_to)
        engine.upload(zone, blob, sealed)
        sent += len(sealed)
        filler_ids.append(blob)
    return ids, filler_ids, sent


def download(engine, zone: str, entry: dict, store) -> int:
    """Fetch, check and assemble an asset's pieces into the store's file for its id; the bytes received."""
    salt = crypto.unb64(entry["salt"])
    name = store.file_name(entry["id"])
    tmp = name + ".part"
    digest = hashlib.sha256()
    received = written = 0
    folder = store.files_fd()
    try:
        out = beneath.open_beneath(folder, tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        try:
            for blob in entry.get("p") or []:
                data = engine.get_blob(zone, blob)
                received += len(data)
                if not data.startswith(salt):
                    raise ValueError("an asset piece belongs to another asset")
                chunk = data[SALT:]
                written += len(chunk)
                if written > int(entry["s"]):
                    raise ValueError("an asset is larger than its entry says")
                digest.update(chunk)
                _write_all(out, chunk)
            os.fsync(out)
        finally:
            os.close(out)
        if digest.hexdigest() != entry["h"] or written != int(entry["s"]):
            store.unlink(tmp)
            raise ValueError("an asset didn't match its hash")
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        store.unlink(tmp)
        raise
    finally:
        os.close(folder)
    return received
