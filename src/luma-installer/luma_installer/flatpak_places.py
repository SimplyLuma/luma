# SPDX-License-Identifier: Apache-2.0
"""Places on this machine as Flatpak's permissions see them: the closed list, drives, the home folder.

Closed to every application (``closed``): keys, saved passwords, browser
profiles, other applications' data, what runs at sign-in and Luma's records
(``permission_views.PROTECTED``, ``~/.var/app`` of another application), and
the home folder seen a second time through another mount of the same disk
(``/sysroot`` here, or the system's disk mounted under ``/mnt``), where no
cover over ``~/.ssh`` would reach. Judged by where a path really lands.

Drives (``fstab_drives``): what ``/etc/fstab`` mounts outside ``/run/media``,
``/mnt`` and ``/media``. Only root writes that file, so an application cannot
add to it. System folders, other people's home folders, hidden folders and
mounts of the disk Luma runs from are never among them.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import NamedTuple

from .permission_views import PROTECTED, PROTECTED_FILES

REMOVABLE = ("/media", "/run/media", "/mnt")
FSTAB = Path("/etc/fstab")
MOUNTINFO = Path("/proc/self/mountinfo")

# What a closed place is, in the words the person is told.
KEYS, PASSWORDS, BROWSERS, APPS, SIGN_IN, RECORDS, SYSTEM = (
    "your keys", "saved passwords", "browser profiles", "other apps’ data", "what runs when you sign in",
    "Luma’s own records", "the disk Luma runs from")
_KINDS = {".ssh": KEYS, ".gnupg": KEYS, ".pki": KEYS, ".password-store": PASSWORDS,
          ".local/share/keyrings": PASSWORDS, ".local/share/kwalletd": PASSWORDS,
          ".local/share/luma": RECORDS, ".local/share/flatpak": RECORDS, ".local/share/containers": APPS,
          ".config/autostart": SIGN_IN, ".config/systemd": SIGN_IN, ".config/environment.d": SIGN_IN,
          ".config/plasma-workspace": SIGN_IN, ".config/fish": SIGN_IN,
          **{name: SIGN_IN for name in PROTECTED_FILES}}
# What giving the whole home folder leaves out.
HOME_LEAVES_OUT = (KEYS, PASSWORDS, BROWSERS, APPS, SIGN_IN)


def kind(protected: str) -> str:
    return _KINDS.get(protected, BROWSERS)


def home() -> str:
    return os.path.realpath(str(Path.home()))


def within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


class Mount(NamedTuple):
    device: str
    root: str
    point: str
    source: str


def _octal(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), text)


def mounts() -> list[Mount]:
    found = []
    try:
        lines = MOUNTINFO.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except OSError:
        return found
    for line in lines:
        fields = line.split(" ")
        if len(fields) < 10 or "-" not in fields:
            continue
        after = fields[fields.index("-") + 1:]
        found.append(Mount(fields[2], _octal(fields[3]), _octal(fields[4]), _octal(after[1]) if len(after) > 1 else ""))
    return found


def _holder(path: str, table: list[Mount]) -> Mount | None:
    """The mount a path is on (the deepest mount point above it; the last one there wins)."""
    best = None
    for mount in table:
        if within(path, mount.point) and (best is None or len(mount.point) >= len(best.point)):
            best = mount
    return best


def home_again(table: list[Mount] | None = None) -> list[tuple[str, str]]:
    """Every other place the home folder can be reached at, as (mount point, the home folder there)."""
    table = mounts() if table is None else table
    mine = home()
    holder = _holder(mine, table)
    if holder is None:
        return []
    on_disk = os.path.normpath(holder.root + "/" + os.path.relpath(mine, holder.point))
    found = []
    for mount in table:
        if mount.device == holder.device and within(on_disk, mount.root):
            place = os.path.normpath(mount.point + "/" + os.path.relpath(on_disk, mount.root))
            if place != mine and (mount.point, place) not in found:
                found.append((mount.point, place))
    return found


def closed(path: str, app: str = "", again: list[tuple[str, str]] | None = None) -> str:
    """Why a real path stays closed to ``app`` (the words), or "" when it may be given."""
    mine = home()
    for name in PROTECTED:
        if within(path, os.path.realpath(os.path.join(mine, name))) and not (app and app in name):
            return kind(name)
    data = os.path.join(mine, ".var/app")
    if path in (data, os.path.dirname(data)) or (within(path, data) and not (app and within(path, f"{data}/{app}"))):
        return APPS
    for point, place in home_again() if again is None else again:
        if within(path, point) and (within(path, place) or within(place, path)):
            return SYSTEM  # (a place above that mount is given without it: flatpak_guard.cancellations)
    return ""


_PSEUDO = {"swap", "tmpfs", "proc", "sysfs", "devtmpfs", "devpts", "overlay", "autofs", "efivarfs", "debugfs",
           "tracefs", "cgroup", "cgroup2", "composefs", "ramfs", "hugetlbfs", "mqueue", "configfs", "bpf"}
_SYSTEM_FOLDERS = ("/app", "/bin", "/boot", "/dev", "/efi", "/etc", "/lib", "/lib64", "/ostree", "/proc", "/root", "/run",
                   "/sbin", "/sys", "/sysroot", "/tmp", "/usr", "/var/cache", "/var/lib", "/var/log", "/var/roothome",
                   "/var/run", "/var/spool", "/var/tmp", "/var/usrlocal")
_BY = {"UUID": "by-uuid", "LABEL": "by-label", "PARTUUID": "by-partuuid", "PARTLABEL": "by-partlabel"}


def _device(spec: str) -> str:
    name, _, value = spec.partition("=")
    if name in _BY:
        spec = f"/dev/disk/{_BY[name]}/{value.strip(chr(34))}"
    return os.path.realpath(spec) if spec.startswith("/") else spec


def removable(path: str) -> bool:
    """On one of the places drives are mounted at by themselves."""
    return any(within(path, root) or within(path, os.path.realpath(root)) for root in REMOVABLE)


def fstab_drives() -> list[str]:
    """The mount points of drives /etc/fstab puts outside the usual places (see the module)."""
    try:
        lines = FSTAB.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    table = mounts()
    mine = home()
    holder = _holder(mine, table)
    again = {point for point, _place in home_again(table)}
    entries = []
    for line in lines:
        fields = line.split()
        if not fields or fields[0].startswith("#") or len(fields) < 3 or not fields[1].startswith("/"):
            continue
        entries.append((_octal(fields[0]), os.path.normpath(_octal(fields[1])), fields[2],
                        (fields[3] if len(fields) > 3 else "").split(",")))
    found: list[str] = []
    for spec, point, fstype, options in entries:
        real = os.path.realpath(point)
        if fstype in _PSEUDO or removable(real) or re.search(r"[:;\\\x00-\x1f]", point):
            continue
        if within(mine, real):
            continue
        if within(real, mine):
            inside = os.path.relpath(real, mine)
            if inside.startswith(".") or "/." in inside or not any(
                    os.path.normpath(point) == os.path.normpath(f"{root}/{inside}") for root in (str(Path.home()), mine)):
                continue  # hidden, or reached through a link
        elif any(within(place, folder) for folder in _SYSTEM_FOLDERS for place in (point, real)):
            continue
        elif any(within(place, folder) for folder in ("/home", "/var/home") for place in (point, real)):
            continue  # someone else's
        if "bind" in options or "rbind" in options:
            if not removable(os.path.realpath(spec)) and not any(
                    within(os.path.realpath(spec), os.path.realpath(other)) for other in found):
                continue
        mounted = next((mount for mount in reversed(table) if mount.point == real), None)
        if mounted is not None and real in again:
            continue
        if mounted is None and holder is not None and _device(spec) == os.path.realpath(holder.source):
            continue
        if point not in found:
            found.append(point)
    return found


def on_drive(path: str) -> bool:
    """A drive, or a folder on one."""
    return removable(path) or any(within(path, os.path.realpath(point)) for point in fstab_drives())


def plantable(root: str, parent: str) -> bool:
    """Whether someone who may write below ``root`` as this person could put a link on the way
    from ``root`` to ``parent``: not where root owns every folder on the way (a drive's mount
    point in /run/media/NAME or /mnt)."""
    step = parent
    while True:
        if os.path.isdir(step) and os.access(step, os.W_OK):
            return True
        if step == root or step == "/" or not within(step, root):
            break
        step = os.path.dirname(step)
    while step != "/" and not os.path.isdir(step):  # not there yet: who could make it
        step = os.path.dirname(step)
    return os.access(step, os.W_OK)
