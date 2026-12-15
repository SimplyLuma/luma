# SPDX-License-Identifier: Apache-2.0
"""The drives an application can reach (ADR-052, Amendment 3).

A *place* is a folder outside the home folder where drives appear: ``/run/media``
(drives opened in Files), ``/var/mnt`` (``/mnt``), and every other folder a drive is
mounted on, or that ``/etc/fstab`` names for one. Places are bound whole, so a drive
mounted or unmounted while the application runs appears and goes by itself.

Never a place, and covered where one appears below a place: a mount of the running
system's own filesystems that shows the system's or anyone's home files
(``/sysroot``, ``/var``, ``/boot``, the home folders). A second, separate part of the
same disk (a btrfs subvolume beside the system's) is an ordinary drive.
"""
from __future__ import annotations

import os
import pwd
import re
from dataclasses import dataclass
from pathlib import Path

STANDARD = ("/run/media", "/mnt", "/media")
ALIASES = ("/mnt", "/media", "/srv", "/opt")
# What the system itself is made of. A mount of the same part of the same filesystem is closed.
SYSTEM = ("/", "/sysroot", "/etc", "/usr", "/var", "/boot", "/boot/efi", "/efi", "/home", "/var/home")
# A drive mounted here belongs to the system (containers, logs, a virtual machine's disks).
_SYSTEM_TOP = {"boot", "dev", "efi", "etc", "lib", "lib64", "bin", "sbin", "ostree", "proc", "run", "sys", "sysroot",
               "tmp", "usr", "root", "home", "var"}
_SYSTEM_VAR = {"account", "adm", "cache", "crash", "db", "empty", "ftp", "games", "home", "kerberos", "lib", "local",
               "lock", "log", "mail", "nis", "preserve", "roothome", "run", "spool", "tmp", "usrlocal", "yp"}
_DRIVES = {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "bcachefs", "jfs", "reiserfs", "nilfs2", "zfs", "vfat", "msdos",
           "exfat", "ntfs", "ntfs3", "hfs", "hfsplus", "apfs", "iso9660", "udf", "nfs", "nfs4", "cifs", "smb3", "9p",
           "virtiofs", "ceph", "glusterfs", "davfs", "fuseblk"}


@dataclass(frozen=True)
class Mount:
    point: str
    device: str  # major:minor of the filesystem, the same for every mount of it
    root: str    # the part of the filesystem that is mounted
    kind: str


def unescape(text: str) -> str:
    """A path from mountinfo or fstab: ``\\040`` is a space; everything else is UTF-8 as it stands."""
    return os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda match: bytes([int(match.group(1), 8) & 255]), os.fsencode(text)))


def mounts(source: str = "/proc/self/mountinfo") -> list[Mount]:
    found = []
    try:
        lines = Path(source).read_text(encoding="utf-8", errors="surrogateescape").split("\n")
    except OSError:
        return found
    for line in lines:
        fields = line.split()
        if len(fields) > 7 and "-" in fields[6:]:
            found.append(Mount(unescape(fields[4]), fields[2], unescape(fields[3]), fields[fields.index("-", 6) + 1]))
    return found


def fstab_points(source: str = "/etc/fstab") -> list[str]:
    try:
        lines = Path(source).read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except OSError:
        return []
    points = []
    for line in lines:
        fields = line.split()
        if len(fields) > 2 and not fields[0].startswith("#") and drive_kind(fields[2].split(",")[0]):
            points.append(unescape(fields[1]))
    return points


def drive_kind(kind: str) -> bool:
    return kind in _DRIVES or kind == "auto" or kind == "fuse" or kind.startswith("fuse.") \
        and kind not in {"fuse.portal", "fuse.gvfsd-fuse"}


def within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def real(path: str, table: list[Mount]) -> str:
    """``realpath`` without a look at any drive, which may have stopped answering (the look would
    never return): from a drive's mount point on, the path is taken as it is spelled."""
    points = {mount.point for mount in table if drive_kind(mount.kind) and mount.point not in SYSTEM}
    done, left = "/", [part for part in path.split("/") if part]
    for _ in range(256):
        if done in points or not left:
            break
        part = left.pop(0)
        if part in (".", ".."):
            done = os.path.dirname(done) if part == ".." else done
            continue
        following = os.path.join(done, part)
        try:
            link = "" if following in points else os.readlink(following)
        except OSError:
            link = ""
        if not link:
            done = following
            continue
        done = "/" if link.startswith("/") else done
        left = [*[name for name in link.split("/") if name], *left]
    return os.path.normpath(os.path.join(done, *left))


def _hidden(relative: str) -> bool:
    return any(part.startswith(".") for part in relative.split("/") if part)


def closed(mount: Mount, table: list[Mount], home: str) -> bool:
    """Whether a mount shows the running system's own files or home folders.

    Two mounts of one filesystem have the same device number; what each shows is its
    root in it. It is closed when it contains, is, or lies in what a system mount shows.
    A visible folder of this person's home bound somewhere else is theirs already."""
    if mount.point in SYSTEM:
        return True
    owner = max((item for item in table if within(home, item.point)), key=lambda item: len(item.point), default=None)
    if owner is not None and owner.device == mount.device:
        base = os.path.normpath(owner.root + "/" + os.path.relpath(home, owner.point))
        if mount.root != base and within(mount.root, base):
            return _hidden(os.path.relpath(mount.root, base))
    return any(item.device == mount.device and (within(mount.root, item.root) or within(item.root, mount.root))
               for item in table if item.point in SYSTEM)


def _other_homes(home: str) -> list[str]:
    return [os.path.realpath(entry.pw_dir) for entry in pwd.getpwall()
            if entry.pw_uid >= 1000 and os.path.realpath(entry.pw_dir) not in ("/", home)]


def _place(path: str, home: str, others: list[str]) -> bool:
    """Whether a drive at ``path`` is the person's, not part of the system or someone's home."""
    parts = [part for part in path.split("/") if part]
    if not parts or within(home, path) or within(path, home):
        return False  # drives inside the home folder come with their folder
    parent = os.path.dirname(home)
    if within(path, parent):
        return not _hidden(os.path.relpath(path, parent)) \
            and not any(within(path, other) or within(other, path) for other in others)
    if parts[0] == "var":
        return len(parts) > 1 and parts[1] not in _SYSTEM_VAR
    return parts[0] not in _SYSTEM_TOP


def places(home: str, table: list[Mount] | None = None, fstab: list[str] | None = None,
           standard: tuple[str, ...] = STANDARD) -> list[str]:
    """Every place, at its real path. None lies inside another."""
    table = mounts() if table is None else table
    mounted = {mount.point for mount in table}
    found = list(dict.fromkeys(path for path in (real(path, table) for path in standard)
                               if path in mounted or os.path.isdir(path)))
    others = _other_homes(home)
    points = [mount.point for mount in table if drive_kind(mount.kind) and not closed(mount, table, home)]
    # Named in fstab and not mounted yet: bound now, the drive appears there when it is mounted.
    for point in fstab_points() if fstab is None else fstab:
        path = real(point, table)
        if path not in mounted and os.path.isdir(path):
            points.append(path)
    for point in sorted(set(points)):
        if not any(within(point, place) for place in found) and _place(point, home, others):
            found.append(point)
    return found


def aliases(place: str, root: str = "/") -> list[str]:
    """Other spellings of a place on this device: ``/mnt`` is a link to ``var/mnt``."""
    found = []
    for link in ALIASES:
        path = os.path.join(root, link.lstrip("/"))
        if os.path.islink(path):
            target = os.path.realpath(path)
            if within(place, target):
                found.append(os.path.normpath(link + "/" + os.path.relpath(place, target)))
    return found


def closed_below(place: str, table: list[Mount], home: str) -> list[str]:
    """Mounts at or below a place that stay closed, at their real paths."""
    return sorted({mount.point for mount in table if within(mount.point, place) and closed(mount, table, home)})


def valid(path: object) -> bool:
    """The shape of a drive, or a folder on one, in a record: absolute, plain, nothing hidden."""
    return isinstance(path, str) and path.startswith("/") and path != "/" and "\0" not in path \
        and os.path.normpath(path) == path and not path.startswith("//") and not _hidden(path)


def allowed(path: str, home: str, table: list[Mount] | None = None, listed: list[str] | None = None, *,
            look: bool = True) -> bool:
    """Whether a path a person names is a drive or a folder on one (and not the system's).

    Without ``look`` nothing on a drive is touched, and a link there is not noticed: for a
    start, which must not wait for a drive. Whoever mounts the path asks again with it."""
    table = mounts() if table is None else table
    if not valid(path) or (os.path.realpath(path) if look else real(path, table)) != path:
        return False
    if not any(within(path, place) for place in (places(home, table) if listed is None else listed)):
        return False
    owner = max((item for item in table if within(path, item.point)), key=lambda item: len(item.point), default=None)
    return owner is None or owner.point in SYSTEM or not closed(owner, table, home)
