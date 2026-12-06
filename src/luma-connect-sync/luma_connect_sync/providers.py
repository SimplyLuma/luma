# SPDX-License-Identifier: Apache-2.0
"""Session providers (/usr/lib/luma-os/session-shells.d): the shell programs Luma's shell-only methods admit.

Read-only data in the OS image, one file per session (see gnome.conf there). Only root-owned files no group or other
user can write, in a folder of the same kind, are read, and as data, never run. callers.py checks the caller against
what this returns exactly as it checks any trusted program."""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Mapping

# Session providers: read-only data in the OS image, one file per session (see gnome.conf there). Executables=
# names a provider's shell programs, each admitted only as itself and, where asked, while owning BusName=.
SESSION_SHELLS_D = Path("/usr/lib/luma-os/session-shells.d")
# The default session's shell: stands in when gnome.conf is missing, unreadable or predates Executables=.
DEFAULT_SHELLS: Mapping[str, str] = {"/usr/bin/gnome-shell": "org.gnome.Shell"}
_BUS_NAME = re.compile(r"[A-Za-z_-][A-Za-z0-9_-]*(?:\.[A-Za-z_-][A-Za-z0-9_-]*)+")


def _provider_keys(file: Path, root_uid: int) -> dict[str, str]:
    """KEY=value of a regular, root-owned file no group or other user can write (the first of each key); {} for
    anything else. Read as data, never run."""
    try:
        descriptor = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return {}
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != root_uid or info.st_mode & 0o022:
            return {}
        text = stream.read(65536).decode("utf-8", "replace")
    keys: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            keys.setdefault(key, value)
    return keys


def _provider_files(folder: Path, root_uid: int) -> list[Path]:
    """gnome.conf first, then the other providers by name; none unless the folder is root's alone."""
    try:
        info = os.lstat(folder)
    except OSError:
        return []
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != root_uid or info.st_mode & 0o022:
        return []
    return [folder / "gnome.conf"] + sorted(file for file in folder.glob("*.conf") if file.name != "gnome.conf")


def _shell_programs(keys: Mapping[str, str], key: str = "Executables") -> dict[str, str]:
    name = keys.get("BusName", "")
    if not _BUS_NAME.fullmatch(name):
        return {}
    return {path: name for path in keys.get(key, "").split(";")
            if path.startswith("/") and os.path.normpath(path) == path and not any(c.isspace() for c in path)}


def session_shells(folder: Path = SESSION_SHELLS_D, *, root_uid: int = 0) -> dict[str, str]:
    """Every provider's shell programs: path -> the bus name the caller must also own. gnome.conf's come first (or,
    without any, GNOME Shell's as before), so no other provider can take or rename them."""
    files = _provider_files(folder, root_uid)
    found = dict((_shell_programs(_provider_keys(files[0], root_uid)) if files else {}) or DEFAULT_SHELLS)
    for file in files[1:]:
        for path, name in _shell_programs(_provider_keys(file, root_uid)).items():
            found.setdefault(path, name)
    return found



def approver_programs(folder: Path = SESSION_SHELLS_D, *, root_uid: int = 0) -> dict[str, str]:
    """Luma's approvers: Approvers= of any provider file (luma-approvals.conf), path -> the bus name the caller must
    also own. Nothing without a provider folder."""
    found: dict[str, str] = {}
    for file in _provider_files(folder, root_uid):
        for path, name in _shell_programs(_provider_keys(file, root_uid), "Approvers").items():
            found.setdefault(path, name)
    return found
