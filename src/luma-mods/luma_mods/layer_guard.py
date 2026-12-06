# SPDX-License-Identifier: Apache-2.0
"""Base guard for Mod layers: what a layer may not do to the system under it.

One implementation for every Mod, first- or third-party: the built-in Mods
engine runs it before it merges a layer, Depot's review runs it before a Mod
is published, and the image build runs it on the layers it packs.

overlayfs gives a merged directory the owner, group and mode of the topmost
layer that has it. A layer whose /usr/share/mime is 0700 therefore makes
Luma's MIME database unreadable to every program not running as root while
the layer is merged, whatever the base says. The checks:

1. A directory the base also has keeps the base's owner, group and mode, and
   a layer never puts a directory where the base has a file or symlink (or
   the other way round): /usr/sbin is a symlink in Luma.
2. No setuid, setgid or world-writable entry, no device node (an overlay
   whiteout is one) and no owner or group other than root, unless the Mod's
   manifest declares that path with exactly that mode ("special_modes").
3. No generated cache over the base's copy: the MIME database, compiled
   GSettings schemas, a base icon theme's icon cache, the dynamic linker cache,
   font caches, and the other caches package scriptlets write. They freeze the
   base's state at the Mod's build time and hide the base's own copy. A Mod
   ships the inputs (a MIME package XML, a schema XML) and Luma regenerates.

Layers are read without mounting or running anything: a directory, or a
squashfs or EROFS image, bare or inside a GPT disk image, read with the
standard library alone.

  python3 -m luma_mods.layer_guard check LAYER (--base-root DIR | --base-listing FILE) [--manifest JSON]
  python3 -m luma_mods.layer_guard listing (--root DIR | LAYER | --ostree-repo REPO --ref REF) > FILE
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import lzma
import os
import stat
import struct
import subprocess
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

MAX_ENTRIES = 2_000_000
HIERARCHIES = ("/usr", "/opt", "/etc")
KINDS = {stat.S_IFDIR: "d", stat.S_IFREG: "f", stat.S_IFLNK: "l", stat.S_IFCHR: "c", stat.S_IFBLK: "b",
         stat.S_IFIFO: "p", stat.S_IFSOCK: "s"}
KIND_WORDS = {"d": "a directory", "f": "a file", "l": "a symlink", "c": "a device node", "b": "a device node",
              "p": "a pipe", "s": "a socket"}


class LayerError(Exception):
    """The layer could not be read; a Mod whose layer can't be read is refused."""


@dataclass(frozen=True)
class Entry:
    path: str
    kind: str
    mode: int
    uid: int
    gid: int


# -- Reading layers -------------------------------------------------------------

def _entry(path: str, st_mode: int, uid: int, gid: int) -> Entry:
    kind = KINDS.get(stat.S_IFMT(st_mode))
    if kind is None:
        raise LayerError(f"{path}: unknown file type")
    return Entry(path, kind, stat.S_IMODE(st_mode), uid, gid)


def read_directory(top: Path) -> list[Entry]:
    entries = []
    for current, directories, files in os.walk(top, followlinks=False):
        for name in sorted(directories) + sorted(files):
            full = Path(current, name)
            info = full.lstat()
            entries.append(_entry("/" + str(full.relative_to(top)), info.st_mode, info.st_uid, info.st_gid))
            if len(entries) > MAX_ENTRIES:
                raise LayerError("the layer has too many entries")
    return entries


class _Image:
    def __init__(self, handle, offset: int, size: int) -> None:
        self.fd, self.offset, self.size = handle.fileno(), offset, size

    def read(self, position: int, length: int) -> bytes:
        if position < 0 or length < 0 or position + length > self.size:
            raise LayerError("the image points outside itself")
        data = os.pread(self.fd, length, self.offset + position)
        if len(data) != length:
            raise LayerError("the image is truncated")
        return data


def _squashfs(image: _Image) -> list[Entry]:
    sb = image.read(0, 96)
    (magic, _inodes, _time, _block_size, _fragments, compression, _block_log, _flags, no_ids, major, _minor,
     root_inode, _used, id_table, _xattr_table, inode_table, dir_table) = struct.unpack_from("<5I6H6Q", sb)
    if magic != 0x73717368 or major != 4:
        raise LayerError("not a squashfs 4 image")
    if compression == 1:
        decompress = zlib.decompress
    elif compression in (2, 4):
        decompress = lzma.decompress
    elif compression == 6:
        try:
            from compression import zstd  # Python 3.14
        except ImportError as error:
            raise LayerError("zstd squashfs needs Python 3.14") from error
        decompress = zstd.decompress
    else:
        raise LayerError("squashfs compression must be gzip, xz, lzma or zstd")
    cache: dict[int, tuple[bytes, int]] = {}

    def block(position: int) -> tuple[bytes, int]:
        if position not in cache:
            header, = struct.unpack("<H", image.read(position, 2))
            length = header & 0x7FFF or 0x8000
            raw = image.read(position + 2, length)
            try:
                data = raw if header & 0x8000 else decompress(raw)
            except Exception as error:  # noqa: BLE001 -- any decoder failure means a broken image
                raise LayerError(f"squashfs metadata at {position} does not decompress") from error
            if len(data) > 8192:
                raise LayerError("squashfs metadata block too large")
            if len(cache) > 65536:
                cache.clear()
            cache[position] = (data, position + 2 + length)
        return cache[position]

    def meta(start: int, offset: int, length: int) -> tuple[bytes, int, int]:
        out = bytearray()
        while len(out) < length:
            data, following = block(start)
            if offset > len(data):
                raise LayerError("squashfs metadata offset outside its block")
            piece = data[offset:offset + length - len(out)]
            out += piece
            offset += len(piece)
            if offset >= len(data):
                if not data:
                    raise LayerError("empty squashfs metadata block")
                start, offset = following, 0
        return bytes(out), start, offset

    blocks = (no_ids * 4 + 8191) // 8192
    pointers = struct.unpack(f"<{blocks}Q", image.read(id_table, blocks * 8)) if blocks else ()
    ids_raw = b"".join(block(pointer)[0] for pointer in pointers)[:no_ids * 4]
    if len(ids_raw) != no_ids * 4:
        raise LayerError("squashfs id table is short")
    ids = struct.unpack(f"<{no_ids}I", ids_raw)

    def inode(start_block: int, offset: int) -> tuple[int, int, int, int, bytes]:
        head, after_block, after_offset = meta(inode_table + start_block, offset, 16)
        kind, mode, uid_index, gid_index = struct.unpack_from("<4H", head)
        if uid_index >= no_ids or gid_index >= no_ids:
            raise LayerError("squashfs inode names an unknown owner")
        extra = b""
        if kind == 1:
            extra = meta(after_block, after_offset, 16)[0]
        elif kind == 8:
            extra = meta(after_block, after_offset, 24)[0]
        types = {1: stat.S_IFDIR, 8: stat.S_IFDIR, 2: stat.S_IFREG, 9: stat.S_IFREG, 3: stat.S_IFLNK,
                 10: stat.S_IFLNK, 4: stat.S_IFBLK, 11: stat.S_IFBLK, 5: stat.S_IFCHR, 12: stat.S_IFCHR,
                 6: stat.S_IFIFO, 13: stat.S_IFIFO, 7: stat.S_IFSOCK, 14: stat.S_IFSOCK}
        if kind not in types:
            raise LayerError(f"squashfs inode type {kind}")
        return kind, types[kind] | (mode & 0o7777), ids[uid_index], ids[gid_index], extra

    def listing(kind: int, extra: bytes) -> list[tuple[str, int, int]]:
        if kind == 1:
            start, _nlink, size, offset, _parent = struct.unpack_from("<IIHHI", extra)
        else:
            _nlink, size, start, _parent, _count, offset = struct.unpack_from("<IIIIHH", extra)
        if size <= 3:
            return []
        data = meta(dir_table + start, offset, size - 3)[0]
        children, position = [], 0
        while position < len(data):
            count, inode_block, _number = struct.unpack_from("<III", data, position)
            position += 12
            if count >= 256:
                raise LayerError("squashfs directory header out of range")
            for _ in range(count + 1):
                offset, _delta, _type, name_size = struct.unpack_from("<HhHH", data, position)
                name = data[position + 8:position + 9 + name_size]
                position += 9 + name_size
                if len(name) != name_size + 1:
                    raise LayerError("squashfs directory entry is truncated")
                children.append((name.decode("utf-8", "surrogateescape"), inode_block, offset))
        return children

    entries: list[Entry] = []
    seen: set[tuple[int, int]] = set()
    pending = [("", root_inode >> 16, root_inode & 0xFFFF)]
    while pending:
        path, start_block, offset = pending.pop()
        kind, mode, uid, gid, extra = inode(start_block, offset)
        if path:
            entries.append(_entry(path, mode, uid, gid))
            if len(entries) > MAX_ENTRIES:
                raise LayerError("the layer has too many entries")
        if kind in (1, 8):
            if (start_block, offset) in seen:
                raise LayerError("squashfs directory loop")
            seen.add((start_block, offset))
            for name, child_block, child_offset in listing(kind, extra):
                if not name or "/" in name or name in (".", ".."):
                    raise LayerError(f"bad squashfs name {name!r}")
                pending.append((f"{path}/{name}", child_block, child_offset))
    return sorted(entries, key=lambda entry: entry.path)


EROFS_KNOWN_INCOMPAT = 0x7F  # up to XATTR_PREFIXES; 48BIT and METABOX move inodes


def _erofs(image: _Image) -> list[Entry]:
    sb = image.read(1024, 128)
    magic, = struct.unpack_from("<I", sb, 0)
    if magic != 0xE0F5E1E2:
        raise LayerError("not an EROFS image")
    blkszbits = sb[12]
    root_nid, = struct.unpack_from("<H", sb, 14)
    meta_blkaddr, = struct.unpack_from("<I", sb, 40)
    incompat, = struct.unpack_from("<I", sb, 80)
    dirblkbits = sb[90]
    if incompat & ~EROFS_KNOWN_INCOMPAT:
        raise LayerError(f"EROFS features {incompat:#x} are not readable here; build without 48bit or metabox")
    if not 9 <= blkszbits <= 16 or dirblkbits:
        raise LayerError("unsupported EROFS block size")
    block_size = 1 << blkszbits
    meta_base = meta_blkaddr << blkszbits

    def inode(nid: int) -> tuple[int, int, int, int, int, int, int, int]:
        location = meta_base + (nid << 5)
        head = image.read(location, 32)
        i_format, xattr_count, i_mode = struct.unpack_from("<3H", head)
        if i_format & 1:
            body = image.read(location, 64)
            size, = struct.unpack_from("<Q", body, 8)
            raw_blkaddr, = struct.unpack_from("<I", body, 16)
            uid, gid = struct.unpack_from("<II", body, 24)
            inode_size = 64
        else:
            size, = struct.unpack_from("<I", head, 8)
            raw_blkaddr, = struct.unpack_from("<I", head, 16)
            uid, gid = struct.unpack_from("<HH", head, 24)
            inode_size = 32
        xattr_size = 12 + 4 * (xattr_count - 1) if xattr_count else 0
        layout = (i_format >> 1) & 7
        return i_mode, uid, gid, size, layout, raw_blkaddr, location + inode_size + xattr_size, i_format

    def dir_data(nid: int, size: int, layout: int, raw_blkaddr: int, inline_at: int) -> bytes:
        if layout not in (0, 2):
            raise LayerError(f"EROFS directory {nid} is compressed or chunked; build with plain directories")
        if size > 64 << 20:
            raise LayerError("EROFS directory too large")
        blocks = (size + block_size - 1) >> blkszbits
        tail = layout == 2
        mapped = (blocks - tail) << blkszbits
        data = b""
        if mapped:
            if raw_blkaddr == 0xFFFFFFFF:
                raise LayerError("EROFS directory without data")
            data = image.read(raw_blkaddr << blkszbits, mapped)
        if tail and size > mapped:
            if (inline_at % block_size) + (size - mapped) > block_size:
                raise LayerError("EROFS inline data crosses a block")
            data += image.read(inline_at, size - mapped)
        return data[:size]

    def children(data: bytes) -> list[tuple[str, int]]:
        out = []
        for start in range(0, len(data), block_size):
            chunk = data[start:start + block_size]
            first_name, = struct.unpack_from("<H", chunk, 8)
            if not first_name or first_name % 12 or first_name >= len(chunk):
                raise LayerError("EROFS directory block is corrupt")
            count = first_name // 12
            for index in range(count):
                nid, name_offset, _file_type = struct.unpack_from("<QHB", chunk, index * 12)
                if index + 1 < count:
                    end, = struct.unpack_from("<H", chunk, (index + 1) * 12 + 8)
                    name = chunk[name_offset:end]
                else:
                    name = chunk[name_offset:].split(b"\0", 1)[0]
                if not name:
                    raise LayerError("EROFS directory entry without a name")
                out.append((name.decode("utf-8", "surrogateescape"), nid))
        return out

    entries: list[Entry] = []
    seen: set[int] = set()
    pending = [("", root_nid)]
    while pending:
        path, nid = pending.pop()
        i_mode, uid, gid, size, layout, raw_blkaddr, inline_at, _format = inode(nid)
        if path:
            entries.append(_entry(path, i_mode, uid, gid))
            if len(entries) > MAX_ENTRIES:
                raise LayerError("the layer has too many entries")
        if stat.S_ISDIR(i_mode):
            if nid in seen:
                raise LayerError("EROFS directory loop")
            seen.add(nid)
            for name, child in children(dir_data(nid, size, layout, raw_blkaddr, inline_at)):
                if name in (".", ".."):
                    continue
                if "/" in name:
                    raise LayerError(f"bad EROFS name {name!r}")
                pending.append((f"{path}/{name}", child))
    return sorted(entries, key=lambda entry: entry.path)


def _filesystem_at(image: _Image) -> Callable[[_Image], list[Entry]] | None:
    if image.size >= 4 and image.read(0, 4) == b"hsqs":
        return _squashfs
    if image.size >= 1028 and struct.unpack("<I", image.read(1024, 4))[0] == 0xE0F5E1E2:
        return _erofs
    return None


def _gpt_partitions(image: _Image) -> list[tuple[int, int]]:
    for sector in (512, 4096):
        if image.size < sector * 2 or image.read(sector, 8) != b"EFI PART":
            continue
        header = image.read(sector, 92)
        table, count, entry_size = struct.unpack_from("<QII", header, 72)
        if entry_size < 56 or count > 1024:
            raise LayerError("GPT partition table out of range")
        parts = []
        for index in range(count):
            raw = image.read(table * sector + index * entry_size, 56)
            if raw[:16] == bytes(16):
                continue
            first, last = struct.unpack_from("<QQ", raw, 32)
            parts.append((first * sector, (last - first + 1) * sector))
        return parts
    return []


def read_image(path: Path) -> list[Entry]:
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        whole = _Image(handle, 0, size)
        reader = _filesystem_at(whole)
        if reader:
            return reader(whole)
        found = []
        for offset, length in _gpt_partitions(whole):
            if offset + length > size:
                raise LayerError("GPT partition outside the image")
            part = _Image(handle, offset, length)
            reader = _filesystem_at(part)
            if reader:
                found.append((reader, part))
        if len(found) != 1:
            raise LayerError("the image holds no squashfs or EROFS file system" if not found else
                             "the disk image holds more than one file system")
        return found[0][0](found[0][1])


def read_layer(path: Path | str) -> list[Entry]:
    """Every entry of a layer, by its path once merged (/usr/..., /opt/..., /etc/...)."""
    path = Path(path)
    try:
        if path.is_dir() and not path.is_symlink():
            return read_directory(path)
        if path.is_file():
            return read_image(path)
    except struct.error as error:
        raise LayerError("the image is truncated or corrupt") from error
    except OSError as error:
        raise LayerError(f"{path}: {error.strerror}") from error
    raise LayerError(f"{path} is not a layer directory or image")


# -- The base -------------------------------------------------------------------

class Base:
    """What the layer would merge over: entries by path."""

    def get(self, path: str) -> Entry | None:
        raise NotImplementedError


class RootBase(Base):
    """A real tree, e.g. the booted deployment's root."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def get(self, path: str) -> Entry | None:
        try:
            info = os.lstat(self.root / path.lstrip("/"))
        except FileNotFoundError:
            return None
        except NotADirectoryError:
            return None
        return _entry(path, info.st_mode, info.st_uid, info.st_gid)


class ListingBase(Base):
    """A saved listing (`listing` below): Depot keeps one per CPU of the base Mods are reviewed against."""

    def __init__(self, entries: Iterable[Entry]) -> None:
        self.entries = {entry.path: entry for entry in entries}

    @classmethod
    def load(cls, path: Path | str) -> "ListingBase":
        entries = []
        with open(path, encoding="utf-8", errors="surrogateescape") as handle:
            for number, line in enumerate(handle, 1):
                line = line.rstrip("\n")
                if not line or line.startswith("#"):
                    continue
                try:
                    kind, mode, uid, gid, name = line.split(" ", 4)
                    entries.append(Entry(name, kind, int(mode, 8), int(uid), int(gid)))
                except ValueError as error:
                    raise LayerError(f"{path}:{number}: not a base listing line") from error
        if not entries:
            raise LayerError(f"{path} lists nothing")
        return cls(entries)

    def get(self, path: str) -> Entry | None:
        return self.entries.get(path)


def write_listing(entries: Iterable[Entry], out) -> None:
    for entry in entries:
        if "\n" in entry.path:
            continue
        out.write(f"{entry.kind} {entry.mode:04o} {entry.uid} {entry.gid} {entry.path}\n")


def ostree_listing(repo: str, ref: str) -> list[Entry]:
    """The base from an OS commit: /usr as it is, /usr/etc as /etc."""
    result = subprocess.run(["ostree", "ls", f"--repo={repo}", "-R", ref, "/usr"], capture_output=True,
                            text=True, errors="surrogateescape", check=True)
    kinds = {"d": "d", "-": "f", "l": "l"}
    entries = []
    for line in result.stdout.splitlines():
        fields = line.split(None, 4)
        if len(fields) != 5 or fields[0][0] not in kinds:
            continue
        name = fields[4]
        if fields[0][0] == "l":
            name = name.rsplit(" -> ", 1)[0]
        entry = Entry(name, kinds[fields[0][0]], int(fields[0][1:], 8) & 0o7777, int(fields[1]), int(fields[2]))
        entries.append(entry)
        if name == "/usr/etc" or name.startswith("/usr/etc/"):
            entries.append(Entry(name[4:], entry.kind, entry.mode, entry.uid, entry.gid))
    return entries


class OstreeBase(ListingBase):
    """An OS commit in an OSTree repository, e.g. the booted deployment's."""

    def __init__(self, repo: str, ref: str) -> None:
        super().__init__(ostree_listing(repo, ref))


# -- The checks -----------------------------------------------------------------

# Generated caches that live at fixed places in the base. Each glob matches the
# path once merged; the text says what writes it.
GENERATED = (
    ("/usr/share/glib-2.0/schemas/gschemas.compiled", "compiled GSettings schemas (glib-compile-schemas)"),
    ("/usr/share/applications/mimeinfo.cache", "the desktop MIME cache (update-desktop-database)"),
    ("/etc/ld.so.cache", "the dynamic linker cache (ldconfig)"),
    ("/usr/lib/fontconfig/cache/*", "font caches (fc-cache)"),
    ("/usr/share/fonts/*.cache-*", "font caches (fc-cache)"),
    ("/usr/lib*/gio/modules/giomodule.cache", "the GIO module cache (gio-querymodules)"),
    ("/usr/lib*/gdk-pixbuf-2.0/*/loaders.cache", "the image loader cache (gdk-pixbuf-query-loaders)"),
    ("/usr/lib*/gtk-*/*/immodules.cache", "the input method cache (gtk-query-immodules)"),
    ("/usr/lib/udev/hwdb.bin", "the hardware database (systemd-hwdb)"),
    ("/etc/udev/hwdb.bin", "the hardware database (systemd-hwdb)"),
)


def generated_cache(path: str, base: Base) -> str | None:
    if path.startswith("/usr/share/mime/"):
        relative = path[len("/usr/share/mime/"):]
        if relative == "packages" or (relative.startswith("packages/") and relative.endswith(".xml")
                                      and relative.count("/") == 1):
            return None
        return "the shared MIME database (update-mime-database); ship the package XML in /usr/share/mime/packages"
    if path.startswith("/usr/share/icons/") and path.endswith("/icon-theme.cache"):
        theme = path[:-len("/icon-theme.cache")]
        under = base.get(theme) if theme.count("/") == 4 else None
        if under is not None and under.kind == "d":
            return "the icon cache of a Luma icon theme (gtk-update-icon-cache)"
        return None
    for pattern, what in GENERATED:
        if fnmatch.fnmatchcase(path, pattern):
            return what
    return None


def _owner(entry: Entry) -> str:
    return f"{entry.uid}:{entry.gid} {entry.mode:04o}"


def declared_modes(manifest: Mapping | None) -> dict[str, tuple[int, int, int]]:
    """A manifest's "special_modes": {path: "4755"} or {path: {"mode", "uid", "gid", "reason"}}."""
    declared = {}
    for path, value in ((manifest or {}).get("special_modes") or {}).items():
        if isinstance(value, str):
            declared[path] = (int(value, 8), 0, 0)
        elif isinstance(value, dict):
            declared[path] = (int(str(value["mode"]), 8), int(value.get("uid", 0)), int(value.get("gid", 0)))
        else:
            raise LayerError(f"special_modes {path}: not a mode")
    return declared


def check(entries: Iterable[Entry], base: Base, declared: Mapping[str, tuple[int, int, int]] | None = None) -> list[str]:
    """Every problem, each naming the path; an empty list means the layer is safe to merge."""
    declared = declared or {}
    problems = []
    caches: dict[str, list[str]] = {}
    for entry in entries:
        path = entry.path
        if not any(path == top or path.startswith(top + "/") for top in HIERARCHIES):
            continue
        under = base.get(path)
        if under is not None and entry.kind == "d" and under.kind == "d":
            if (entry.mode, entry.uid, entry.gid) != (under.mode, under.uid, under.gid):
                problems.append(f"{path}: directory is {_owner(entry)} here but {_owner(under)} in Luma; "
                                "merged, it would change that directory for every program")
            continue
        if under is not None and "d" in (entry.kind, under.kind) and entry.kind != under.kind:
            problems.append(f"{path}: {KIND_WORDS[entry.kind]} here would hide Luma's {KIND_WORDS[under.kind][2:]}")
            continue
        if entry.kind in ("c", "b"):
            problems.append(f"{path}: device node (an overlay whiteout would delete Luma's file)")
            continue
        cache = generated_cache(path, base)
        if cache:
            caches.setdefault(cache, []).append(path)
            continue
        if entry.kind == "l":
            continue
        special = []
        if entry.mode & stat.S_ISUID:
            special.append("setuid")
        if entry.mode & stat.S_ISGID:
            special.append("setgid")
        if entry.mode & stat.S_IWOTH:
            special.append("world-writable")
        if entry.uid or entry.gid:
            special.append(f"owned by {entry.uid}:{entry.gid}")
        if special and declared.get(path) != (entry.mode, entry.uid, entry.gid):
            problems.append(f"{path}: {', '.join(special)} ({entry.mode:04o}), not declared by the Mod")
    for what, paths in caches.items():
        more = f" and {len(paths) - 1} more files" if len(paths) > 1 else ""
        problems.append(f"{paths[0]}{more}: generated cache over Luma's own, {what}; Luma regenerates it")
    return problems


def check_layer(layer: Path | str, base: Base, manifest: Mapping | None = None) -> list[str]:
    return check(read_layer(layer), base, declared_modes(manifest))


def summary(problems: list[str], limit: int = 3) -> str:
    more = f" (and {len(problems) - limit} more)" if len(problems) > limit else ""
    return "; ".join(problems[:limit]) + more


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-mod-layer-guard", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check")
    c.add_argument("layer", type=Path)
    where = c.add_mutually_exclusive_group(required=True)
    where.add_argument("--base-root", type=Path)
    where.add_argument("--base-listing", type=Path)
    c.add_argument("--manifest", type=Path)
    c.add_argument("--json", action="store_true")
    s = sub.add_parser("listing")
    s.add_argument("layer", type=Path, nargs="?")
    s.add_argument("--root", type=Path)
    s.add_argument("--ostree-repo")
    s.add_argument("--ref")
    args = parser.parse_args(argv)
    try:
        if args.command == "listing":
            if args.ostree_repo:
                entries = ostree_listing(args.ostree_repo, args.ref or "")
            elif args.root:
                entries = [entry for entry in read_directory(args.root)
                           if any(entry.path == top or entry.path.startswith(top + "/") for top in HIERARCHIES)]
            elif args.layer:
                entries = read_layer(args.layer)
            else:
                parser.error("listing needs --root, --ostree-repo or a layer")
            write_listing(entries, sys.stdout)
            return 0
        base = RootBase(args.base_root) if args.base_root else ListingBase.load(args.base_listing)
        manifest = json.loads(args.manifest.read_text()) if args.manifest else None
        entries = read_layer(args.layer)
        problems = check(entries, base, declared_modes(manifest))
    except (LayerError, subprocess.CalledProcessError, OSError, ValueError) as error:
        print(f"luma-mod-layer-guard: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"entries": len(entries), "problems": problems}, indent=1))
    else:
        for problem in problems:
            print(problem)
        print(f"{len(entries)} entries, {len(problems)} problems", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
