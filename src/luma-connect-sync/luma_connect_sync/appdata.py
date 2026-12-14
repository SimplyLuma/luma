# SPDX-License-Identifier: Apache-2.0
"""App state for apps that know nothing about Luma (ADR-054 §4), format v2.

An app's data folder (``~/.var/app/<id>`` for a Flatpak, its ADR-052 data
folder for a store app) is a snapshot tree: a manifest of every file with
its mode, size, modification time and SHA-256, and the encrypted pieces
that hold the bytes. The zone's ``head`` record names the newest snapshot.

What the Hub can learn from the pieces (security review M1):

* files up to 1 MiB are packed together, and a pack is padded to its Padmé
  length; files over 1 MiB are cut into fixed 1 MiB blocks after padding the
  whole file to its Padmé length with random blocks, so only that bucket of
  the length shows, never content-dependent boundaries;
* every piece of a snapshot is checked in one batch and uploaded in random
  order, so the Hub can't tell where one file ends;
* piece ids are keyed by the zone key generation (engine.blob_id).

An app's zone is named by its owner as well as its id (review H4): a
Flatpak by its remote's URL and signing key fingerprints, a store app by its
distribution, both resolved on this device. A same-id app from elsewhere
gets a different zone. The manifest names the owner and apply refuses a
mismatch.

Every file is opened beneath the folder one component at a time with
O_NOFOLLOW and checked with fstat against the walk (review M3); nothing is
written through a symlink, no symlink may point out of the folder or use
``..`` (L1), and the app must still be closed right before the swap.
"""
from __future__ import annotations

import contextlib
import errno
import filecmp
import fnmatch
import glob
import hashlib
import json
import os
import random
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import apps, crypto
from .appdisk import sync_folder, sync_tree
from .account import SyncStateError
from .appstate import DEVICE, EXCLUDED, LARGE as TOO_LARGE, UNREADABLE, Act, Decision, Entry, State, content_id, covered, decide
from .appuse import Use, UseLog, boottime, later, parse as parse_use
from .engine import Engine, LocalState
from .hub import HubError

BLOCK = 1024 * 1024              # large files are cut into blocks of exactly this size
LARGE = 1024 * 1024              # files above this are blocks; smaller ones are packed
PACK_LIMIT = 3 * 1024 * 1024 + 512 * 1024   # a pack is flushed before it would pass this (its Padmé length stays under 4 MiB)
MANIFEST_PIECE = 1024 * 1024
MAX_FILE = 1024 ** 3             # a larger file is in the state by name, size and digest, and stays where it is
QUIET_SECONDS = 20
VERSION_DAYS = 90                # another version goes this long after the person saw its notice, an unseen one never
SWEEP_LEASE = 3600               # nobody uploads to an app's zone this long after a sweep began that wasn't ended
SWEEP_SECONDS = 600              # a sweep stops deleting this long after it began
AHEAD = 600                      # a time this much ahead of now is no time (s)
GONE_DAYS = 7                    # a device not seen this long is named with what only it has
FLIPS, FLIP_DAYS = 3, 7          # this many states replaced in this time, of two devices: the app is open on both
PLACE = 3                        # which place in the account app data uses; every device's list of apps says it (sync.py)
LINE = 40                        # how many states before it the account's state names: a device that was stopped finds its own
OLD_PLACE_DAYS = 90              # the place versions before 3 use is emptied this long after the first state in the new one
SQLITE_SUFFIXES = ("-wal", "-shm", "-journal")
DEFAULT_EXCLUDES = [
    "cache", ".cache", "tmp", "*.lock", "lock", "Singleton*", "*.pid", ".flatpak-info",
    "GPUCache", "ShaderCache", "GrShaderCache", "DawnCache", "shader-cache", "mesa_shader_cache*", "*.sock", ".luma-sync-*",
    # Locked with this device's portal secret; its items travel through the keychain zone instead (portal_secrets).
    "keyrings",
    # Flatpak's linker cache for this device's runtime and CPU (x86_64 and aarch64 devices share an account).
    ".ld.so",
    # Where this device's windows were (LumaUI restore, ADR-055): each device has its own screens; Continue carries
    # the session between devices. Synced, every LumaUI app closed on two devices became a conflict.
    ".local/state/luma/windows",
    # The audio server's cookie for this device (an app's own PulseAudio client config).
    "config/pulse/cookie", ".config/pulse/cookie",
]
DATA_DIRS = [Path("/usr/share/luma/sync"), Path(__file__).resolve().parent.parent / "data" / "sync"]


class NoRoomHere(Exception):
    """The state doesn't fit on this device's disk: (bytes needed, bytes free)."""


class SnapshotAborted(Exception):
    """A file changed while it was read, the app opened, or a manifest broke a rule; nothing was changed."""


log = logging.getLogger("luma-connect-sync")


@dataclass
class Target:
    app: str
    kind: str                         # flatpak | store | native (Luma's own, from the OS image)
    folder: Path
    name: str = ""
    owner: str = ""                   # who publishes it, resolved on this device (review H4)
    dconf: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)      # never-sync globs of this app alone (native.d)

    @property
    def zone(self) -> str:
        return f"appstate:{self.owner}:{self.app}"

    @property
    def old_zone(self) -> str:
        """Where versions before 3 keep the app's data, merged file by file. Only read here, and emptied in the end."""
        return f"appdata:{self.owner}:{self.app}"

    @property
    def keychain_name(self) -> str:
        return f"portal:{self.owner}:{self.app}"

    @property
    def syncs(self) -> bool:
        """An app whose owner can't be told apart from an impostor stays on this device."""
        return bool(self.owner) and not self.owner.startswith("local:")


def _lines(kind: str) -> list[str]:
    out: list[str] = []
    for root in DATA_DIRS:
        folder = root / kind
        if folder.is_dir():
            for path in sorted(folder.iterdir()):
                if path.suffix in {".conf", ".txt"} and not path.name.startswith(".") and path.is_file():
                    out += [line.strip() for line in path.read_text(errors="replace").splitlines() if line.strip() and not line.startswith("#")]
    return out


NATIVE_OWNER = "image:luma"      # Luma's own native apps: the OS image names them (native.d), on every Luma device
NATIVE_HOMES = {"data": ("XDG_DATA_HOME", ".local/share"), "config": ("XDG_CONFIG_HOME", ".config"),
                "state": ("XDG_STATE_HOME", ".local/state")}
APPLICATIONS = Path("/usr/share/applications")


def native_apps() -> list[dict]:
    """Luma's own native apps whose data folder syncs (``native.d/*.toml``), checked: a known XDG folder, a path
    that stays inside it, a valid app id. Later files can only add apps."""
    import tomllib
    out: dict[str, dict] = {}
    for root in DATA_DIRS:
        folder = root / "native.d"
        for path in sorted(folder.glob("*.toml")) if folder.is_dir() else []:
            if path.name.startswith("."):
                continue
            try:
                tables = tomllib.loads(path.read_text()).get("apps", [])
            except (OSError, ValueError) as error:
                log.warning("Native app list %s skipped: %s", path.name, error)
                continue
            for table in tables if isinstance(tables, list) else []:
                app, where = table.get("id") if isinstance(table, dict) else None, str((table or {}).get("folder") or "")
                kind, _, rel = where.partition(":")
                if not isinstance(app, str) or app.count(".") < 2 or app in out or kind not in NATIVE_HOMES or not safe_relative(rel):
                    continue
                out[app] = {"id": app, "name": str(table.get("name") or app), "home": kind, "folder": rel,
                            "process": [str(p) for p in table.get("process") or [] if isinstance(p, str) and p],
                            "exclude": [str(p) for p in table.get("exclude") or [] if isinstance(p, str) and p]}
        if out:
            break                         # the image's list when it has one, else the package's own copy
    return list(out.values())


def native_folder(spec: dict) -> Path:
    variable, default = NATIVE_HOMES[spec["home"]]
    return Path(os.environ.get(variable) or Path.home() / default) / spec["folder"]


def native_installed(spec: dict) -> bool:
    return (APPLICATIONS / f"{spec['id']}.desktop").is_file()


def excludes() -> list[str]:
    return DEFAULT_EXCLUDES + _lines("exclude.d")


def denied(app: str) -> bool:
    """Apps that sync themselves (mail, browsers, Steam, cloud drives) keep doing so."""
    return any(fnmatch.fnmatchcase(app, pattern) for pattern in _lines("deny.d"))


TOP_ONLY = ("cache", ".cache", "tmp")


class _Matcher:
    """The exclude patterns, compiled once: one expression for the patterns that match a single path component, and
    one per depth for those with "/" (matched against the path's first parts)."""

    def __init__(self, patterns: tuple[str, ...], top_only: tuple[str, ...]) -> None:
        self.top_only = frozenset(top_only)
        parts = [p for p in patterns if "/" not in p and p not in top_only]
        self.part = re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in parts)) if parts else None
        deep: dict[int, list[str]] = {}
        for pattern in patterns:
            if "/" in pattern and pattern not in top_only:
                deep.setdefault(pattern.count("/") + 1, []).append(pattern)
        self.deep = {depth: re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in group)) for depth, group in deep.items()}

    def one(self, parts: list[str]) -> bool:
        """Whether the last part, or the path down to it, is excluded; what lies above it is not checked."""
        if len(parts) == 1 and parts[0] in self.top_only:
            return True
        if self.part is not None and self.part.match(parts[-1]):
            return True
        deep = self.deep.get(len(parts))
        return deep is not None and deep.match("/".join(parts)) is not None


_MATCHERS: dict[tuple, _Matcher] = {}


def _matcher(patterns: list[str], top_only: tuple[str, ...] = TOP_ONLY) -> _Matcher:
    key = (tuple(patterns), top_only)
    found = _MATCHERS.get(key)
    if found is None:
        if len(_MATCHERS) > 32:
            _MATCHERS.clear()
        found = _MATCHERS[key] = _Matcher(key[0], top_only)
    return found


def is_excluded(relative: str, patterns: list[str], top_only: tuple[str, ...] = TOP_ONLY) -> bool:
    """A pattern without "/" matches any one path component; with "/", the path from the folder's top and all
    beneath it."""
    matcher = _matcher(patterns, top_only)
    parts = relative.split("/")
    return any(matcher.one(parts[:depth]) for depth in range(1, len(parts) + 1))


# ---------------------------------------------------------------- native binaries (per CPU)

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


# ---------------------------------------------------------------- owners (review H4)

_FINGERPRINTS: dict[str, tuple[tuple, list[str]]] = {}


def _gpg_fingerprints(keyring: Path) -> list[str]:
    try:
        info = keyring.stat()
    except OSError:
        return []
    stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
    cached = _FINGERPRINTS.get(str(keyring))
    if cached is None or cached[0] != stamp:
        cached = _FINGERPRINTS[str(keyring)] = (stamp, _read_fingerprints(keyring))
    return list(cached[1])


def _read_fingerprints(keyring: Path) -> list[str]:
    if not keyring.is_file():
        return []
    try:
        # A throwaway home: gpg refuses a missing one, and the person's own keyring is never touched.
        with tempfile.TemporaryDirectory(prefix="luma-sync-gpg-") as home:
            out = subprocess.run(["gpg", "--batch", "--no-options", "--no-autostart", "--homedir", home, "--with-colons",
                                  "--show-keys", str(keyring)], capture_output=True, text=True, timeout=20, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({line.split(":")[9] for line in out.splitlines() if line.startswith("fpr:") and len(line.split(":")) > 9})


def flatpak_owner(app: str, installed: dict[str, dict[str, str]] | None = None, device: str = "") -> str:
    """flatpak:<hash of the remote URL and its signing keys> on this device, or local:<device> when unsigned or unknown."""
    from . import apps
    info = (installed or apps.installed_flatpaks()).get(app)
    if not info:
        return f"local:{device}"
    remote = next((r for r in apps.remotes() if r["name"] == info["remote"] and r["installation"] == info["installation"]), None)
    if not remote:
        return f"local:{device}"
    base = Path.home() / ".local/share/flatpak/repo" if info["installation"] == "user" else Path("/var/lib/flatpak/repo")
    fingerprints = _gpg_fingerprints(base / f"{remote['name']}.trustedkeys.gpg")
    if not fingerprints:
        return f"local:{device}"
    return "flatpak:" + hashlib.sha256(crypto.lp(remote["url"].rstrip("/"), *fingerprints)).hexdigest()[:32]


def store_owner(record: dict[str, object], device: str = "") -> str:
    """A store app built from its distribution's own repositories: userland:<name>. One that needed others stays here."""
    tree = dict(record.get("tree") or {})
    origin = dict(tree.get("origin") or {})
    if origin.get("added_repositories"):
        return f"local:{device}"
    return f"userland:{tree.get('userland')}"


# ---------------------------------------------------------------- dconf (review finding 2, L5)

# Settings no app may own: the desktop's, the shell's, the session's, terminals that run commands, accounts, crypto, Luma's.
RESERVED_DCONF = ("/org/gnome/desktop/", "/org/gnome/shell/", "/org/gnome/mutter/", "/org/gnome/settings-daemon/",
                  "/org/gnome/terminal/", "/org/gnome/ptyxis/", "/org/gnome/online-accounts/", "/org/gnome/crypto/",
                  "/org/gnome/system/", "/org/gnome/login-screen/", "/org/freedesktop/", "/org/projectluma/", "/ca/desrt/", "/system/")


def allowed_dconf(app: str) -> set[str]:
    """The dconf paths an app's state may carry: its own id as a path, and nothing that is or holds a reserved one."""
    if not app or any(not part.replace("_", "").replace("-", "").isalnum() for part in app.split(".")) or app.count(".") < 2:
        return set()
    paths = {"/" + app.replace(".", "/") + "/", "/" + app.lower().replace(".", "/") + "/"}
    # If either spelling touches a reserved path, the app gets none: dconf paths are case-sensitive but people's apps aren't.
    if any(path.lower().startswith(reserved) or reserved.startswith(path.lower()) for path in paths for reserved in RESERVED_DCONF):
        return set()
    return paths


def dconf_paths(app: str) -> list[str]:
    return [path for path in sorted(allowed_dconf(app)) if dconf_dump(path)]


def dconf_dump(path: str) -> str:
    try:
        return subprocess.run(["dconf", "dump", path], capture_output=True, text=True, timeout=20, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# ---------------------------------------------------------------- window state in an app's own settings (REVIEW row 14)

# A Flatpak app's GSettings keyfile (and its dconf path) keep where and how big its windows were: that describes this
# device's screen, so it stays here while the rest of the app's settings sync.
SETTINGS_KEYFILES = ("config/glib-2.0/settings/keyfile",)
WINDOW_KEY = re.compile(r"^(window-[\w-]*|[\w-]*-maximized|[\w-]*-fullscreen|is-maximized|is-fullscreen|[\w-]*-width|[\w-]*-height)$")


def _window_line(line: str) -> bool:
    key = line.split("=", 1)[0].strip()
    return "=" in line and not line.lstrip().startswith(("#", "[")) and bool(WINDOW_KEY.match(key))


def strip_window_state(text: str) -> str:
    """The settings without window sizes and states (keyfile or dconf dump format). A group that held only those
    goes too, with the blank lines before it."""
    groups: list[list[str]] = [[]]
    for line in text.splitlines(keepends=True):
        if line.startswith("["):
            groups.append([])
        groups[-1].append(line)
    out: list[str] = []
    for lines in groups:
        kept = [line for line in lines if not _window_line(line)]
        if lines and lines[0].startswith("[") and len(kept) < len(lines) and not any(l.strip() for l in kept[1:]):
            while out and not out[-1].strip():
                out.pop()
            continue
        out.extend(kept)
    return "".join(out)


def carry_window_state(incoming: str, local: str) -> str:
    """``incoming`` settings with this device's own window sizes and states put back, group by group."""
    kept: dict[str, list[str]] = {}
    group = ""
    for line in local.splitlines(keepends=True):
        if line.startswith("["):
            group = line.strip()
        elif _window_line(line):
            kept.setdefault(group, []).append(line if line.endswith("\n") else line + "\n")
    if not kept:
        return incoming
    out: list[str] = []
    group, seen = "", set()

    def flush() -> None:
        if group in kept and group not in seen:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.extend(kept[group])
            seen.add(group)
    for line in incoming.splitlines(keepends=True):
        if line.startswith("["):
            flush()
            group = line.strip()
        out.append(line)
    flush()
    for missing, lines in kept.items():
        if missing not in seen and missing:
            out.append(missing + "\n")
            out.extend(lines)
    return "".join(out)


def dconf_state(path: str) -> str:
    return strip_window_state(dconf_dump(path))


def dconf_load(path: str, dump: str) -> None:
    subprocess.run(["dconf", "reset", "-f", path], capture_output=True, timeout=20, check=False)
    if dump.strip():
        subprocess.run(["dconf", "load", path], input=dump, text=True, capture_output=True, timeout=20, check=True)


# ---------------------------------------------------------------- manifest rules (review finding 4, L1, L3)

def safe_relative(rel: object) -> bool:
    """A manifest path: relative, normalised, no '..', no empty or '.' parts, no NUL."""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\0" in rel:
        return False
    return all(part not in {"", ".", ".."} for part in rel.split("/"))


def safe_link(rel: str, target: object) -> bool:
    """A symlink target: relative, no '..' at all, no NUL. A chain of links can then never leave the folder."""
    if not isinstance(target, str) or not target or target.startswith("/") or "\0" in target:
        return False
    return all(part != ".." for part in target.split("/"))


def _part_ok(part: object) -> bool:
    return (isinstance(part, list) and len(part) == 4 and isinstance(part[0], str) and len(part[0]) == 64
            and all(c in "0123456789abcdef" for c in part[0]) and all(isinstance(x, int) and x >= 0 for x in part[1:])
            and part[1] >= 1)


def _file_ok(entry: dict, here: bool) -> bool:
    """``here``: in this device's own folder, so it may have no pieces yet. A large file's digest names it on the disk."""
    size, digest = entry.get("s"), entry.get("h")
    if not isinstance(size, int) or size < 0 or not isinstance(digest, str):
        return False
    if entry.get("large"):
        return isinstance(entry["large"], str) and bool(re.fullmatch(r"[0-9a-f]{64}", digest))
    parts = entry.get("p") or []
    return size <= MAX_FILE and all(_part_ok(p) for p in parts) and all(_part_ok(p + [0, 0]) for p in entry.get("pad") or []) and \
        ("p" not in entry and here or sum(p[3] for p in parts) == size)


def check_manifest(target: Target, manifest: dict, here=()) -> dict:
    """Refuse a manifest that names another owner or app, or a path that leaves the folder; drop links out of it and
    dconf paths that aren't the app's own. ``here``: files of this device's own folder, which have no pieces yet."""
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise SnapshotAborted("the manifest has no file list")
    if manifest.get("app") != target.app or manifest.get("owner") != target.owner:
        raise SnapshotAborted("the manifest belongs to another app or publisher")
    links = set()
    clean = {}
    for rel, entry in files.items():
        if not safe_relative(rel) or not isinstance(entry, dict) or entry.get("t") not in {"f", "d", "l"}:
            raise SnapshotAborted("the manifest names a path outside the app's folder")
        if entry["t"] == "l":
            if not safe_link(rel, entry.get("to")):
                continue
            links.add(rel)
        if entry["t"] == "f" and not _file_ok(entry, rel in here):
            raise SnapshotAborted("the manifest describes a file it can't hold")
        clean[rel] = entry
    for rel in clean:
        parts = rel.split("/")
        if any("/".join(parts[:i]) in links for i in range(1, len(parts))):
            raise SnapshotAborted("the manifest puts a file below a symlink")
    arch_files: dict[str, dict] = {}
    for arch, entries in (manifest.get("arch_files") or {}).items():
        if not isinstance(arch, str) or not isinstance(entries, dict) or len(arch) > 32:
            raise SnapshotAborted("the manifest's per-CPU files are malformed")
        for rel, entry in entries.items():
            if not safe_relative(rel) or not isinstance(entry, dict) or entry.get("t") != "f" or not _file_ok(entry, rel in here):
                raise SnapshotAborted("the manifest describes a file it can't hold")
            parts = rel.split("/")
            if any("/".join(parts[:i]) in links for i in range(1, len(parts) + 1)):
                raise SnapshotAborted("the manifest puts a file below a symlink")
        arch_files[arch] = dict(entries)
    allowed = allowed_dconf(target.app) if target.kind == "flatpak" else set()
    dconf = {path: dump for path, dump in (manifest.get("dconf") or {}).items() if path in allowed and isinstance(dump, str)}
    return {**manifest, "files": clean, "arch_files": arch_files, "dconf": dconf}


# ---------------------------------------------------------------- opening files beneath the folder (review M3)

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


# ---------------------------------------------------------------- reading a folder

def _stat_key(info: os.stat_result) -> list[int]:
    return [info.st_size, info.st_mtime_ns, stat.S_IMODE(info.st_mode)]


def walk(folder: Path, patterns: list[str], left: dict[str, str] | None = None, beside: list[str] | None = None):
    """(relative path, lstat) for everything that may sync, in a stable order. Never follows a symlink.

    An excluded folder is never entered, so each entry checks only its own name (and its path at that depth).
    ``left`` collects what it can't take along: {path: "large" | "unreadable" | "link"}, a link being one that
    leaves the folder: every device drops those from a manifest (check_manifest). ``beside`` collects the folders that
    never sync."""
    if folder.is_symlink() or not folder.is_dir():
        return
    matcher = _matcher(patterns)
    stack: list[tuple[str, list[str]]] = [("", [])]
    while stack:
        relative, above = stack.pop()
        base = folder / relative if relative else folder
        try:
            entries = sorted(os.scandir(base), key=lambda entry: entry.name)
        except OSError:
            if left is not None and relative:
                left[relative] = "unreadable"
            continue
        for entry in entries:
            parts = above + [entry.name]
            rel = f"{relative}/{entry.name}" if relative else entry.name
            if matcher.one(parts):
                if beside is not None and entry.is_dir(follow_symlinks=False):
                    beside.append(rel)
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                yield rel, info
                stack.append((rel, parts))
            elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                if stat.S_ISREG(info.st_mode) and info.st_size > MAX_FILE:
                    if left is not None:
                        left[rel] = "large"
                    continue
                if stat.S_ISLNK(info.st_mode) and not safe_link(rel, os.readlink(folder / rel)):
                    if left is not None:
                        left[rel] = "link"
                    continue
                yield rel, info


def device_files(folder: Path, here: dict[str, os.stat_result], globs: list[str]) -> set[str]:
    """Which of these files the app keeps on this device only (SetDeviceFiles). A database is never one: other files can
    depend on it, whatever the app said before it was there."""
    if not globs:
        return set()
    from .apps_api.one_state import covered
    found = {rel: info for rel, info in here.items() if not stat.S_ISDIR(info.st_mode) and covered(globs, unit_of(rel))}
    if not found:
        return set()
    regular = {rel: info for rel, info in here.items() if stat.S_ISREG(info.st_mode)}
    databases = {unit_of(rel) for rel in database_files(folder, {rel: info for rel, info in regular.items() if rel in found or rel.endswith("/CURRENT")})}
    return {rel for rel in found if unit_of(rel) not in databases}


def left_out(folder: Path, patterns: list[str], known=(), apart=(), globs: list[str] | None = None) -> set[str]:
    """What doesn't sync here though the account may have it:
    - files too large (with the rest of their unit, a database's -wal), links that leave the folder, and ``apart``: files
      another account left here (AppData._note_left);
    - the files the app keeps on this device only (``globs``);
    - of those in ``known`` (the account's), what lies behind such a link (a data folder moved to another drive) or such
      a file, in a folder that can't be read, or on this device's never-sync list, which another Luma version may not have.
    It never lands here and is never read as deleted: this device passes it on as the account has it."""
    left: dict[str, str] = {}
    here = dict(walk(folder, patterns, left))
    for rel in apart:
        if rel in here:
            left.setdefault(rel, "apart")
    for rel in device_files(folder, here, globs or []):
        left.setdefault(rel, "device")
    ours = {rel for rel in _device_names(known, globs or []) if rel not in here}

    def behind() -> set[str]:
        own = {rel for rel, why in left.items() if why != "unreadable"}
        units, folders = {unit_of(rel) for rel in own}, tuple(f"{rel}/" for rel in left)
        return own | {rel for rel in here if unit_of(rel) in units} | {
            rel for rel in known if unit_of(rel) in units or rel.startswith(folders)
            # A -shm (on the list, its database isn't) is never passed on: it belongs to that database as it was.
            or is_excluded(rel, patterns) and is_excluded(unit_of(rel), patterns)} | ours
    out = behind()
    # A file here where the account keeps a folder with such files: both can't be in one state, so the file stays here only.
    above = {"/".join(parts[:i]) for parts in (rel.split("/") for rel in out) for i in range(1, len(parts))}
    instead = {rel: "instead" for rel in above if rel in here and not stat.S_ISDIR(here[rel].st_mode)}
    if instead:
        left.update(instead)
        out = behind()
    return out


def _device_names(known, globs: list[str]) -> set[str]:
    """The account's files that are this device's own here, as far as the account doesn't know them as databases."""
    if not globs:
        return set()
    from .apps_api.one_state import covered
    rows = known if isinstance(known, dict) else {}
    return {rel for rel in known if covered(globs, unit_of(rel)) and not any(
        isinstance(row, dict) and (row.get("k") == "db" or row.get("t") == "d") or isinstance(row, list) and row[:1] == ["d"]
        for row in (rows.get(rel), rows.get(unit_of(rel)))) and unit_of(rel) == rel}


def everything(folder: Path, rel: str = "", closed=lambda _rel: False):
    """(path, lstat) of all there is in the folder, parents first. Raises SnapshotAborted where it can't look.
    ``closed``: folders it doesn't go into."""
    try:
        for entry in sorted(os.scandir(folder / rel if rel else folder), key=lambda entry: entry.name):
            path = f"{rel}/{entry.name}" if rel else entry.name
            info = entry.stat(follow_symlinks=False)
            yield path, info
            if stat.S_ISDIR(info.st_mode) and not closed(path):
                yield from everything(folder, path, closed)
    except OSError as error:
        raise SnapshotAborted(f"{rel or 'the folder'} can't be read: {error.strerror}") from None


def quick_state(folder: Path, patterns: list[str], left: dict[str, str] | None = None) -> dict[str, list]:
    """Metadata only: enough to tell whether anything changed since a manifest."""
    out = {}
    for rel, info in walk(folder, patterns, left):
        if stat.S_ISDIR(info.st_mode):
            out[rel] = ["d", stat.S_IMODE(info.st_mode)]
        elif stat.S_ISLNK(info.st_mode):
            out[rel] = ["l", os.readlink(folder / rel)]
        else:
            out[rel] = ["f", *_stat_key(info)]
    return out


def fingerprint(folder: Path, patterns: list[str]) -> list:
    """quick_state, and the files too large to sync as they are: whose those are is kept too (AppData._note_left)."""
    left: dict[str, str] = {}
    state, large = quick_state(folder, patterns, left), {}
    for rel in left:
        with contextlib.suppress(OSError):
            large[rel] = _stat_key(os.lstat(folder / rel))
    return [state, large]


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


def remove_tree(folder: Path) -> None:
    """Delete a folder of this service's own, read-only folders in it too: what stayed would keep its files' space."""
    if folder.is_dir() and not folder.is_symlink():
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
    for root, dirs, _files in os.walk(folder):
        for name in dirs:
            if not os.path.islink(os.path.join(root, name)):
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(root, name), 0o700)
    shutil.rmtree(folder, ignore_errors=True)


def without(manifest: dict, units: set[str]) -> dict:
    """The manifest with these units left out, for every CPU."""
    def rest(files: dict) -> dict:
        return {rel: entry for rel, entry in files.items() if unit_of(rel) not in units}
    return {**manifest, "files": rest(manifest.get("files") or {}),
            "arch_files": {arch: rest(files) for arch, files in (manifest.get("arch_files") or {}).items()}}


def folder_bytes(folder: Path, patterns: list[str]) -> int:
    return sum(info.st_size for _rel, info in walk(folder, patterns) if stat.S_ISREG(info.st_mode))


# ---------------------------------------------------------------- a manifest as the state the rule sees (appstate.py)

DATABASE_NAMES = (".db", ".db3", ".sqlite", ".sqlite3", ".realm", ".mdb", ".ldb", ".kdbx")
DATABASE_PARTS = ("CURRENT", "MANIFEST-*", "*.ldb", "LOCK")       # LevelDB: a folder of files that are one database


def database_files(folder: Path, files: dict[str, os.stat_result]) -> set[str]:
    """Which of these are databases, or parts of one: other files can depend on what is in them."""
    out, stores = set(), {rel.rpartition("/")[0] for rel in files if rel.rpartition("/")[2] == "CURRENT"}
    for rel, info in files.items():
        above, _, name = rel.rpartition("/")
        if name.lower().endswith(DATABASE_NAMES) or unit_of(rel) != rel or \
                above in stores and any(fnmatch.fnmatchcase(other, "MANIFEST-*") for other in _names(folder / above)):
            out.add(rel)
        elif info.st_size >= 100:
            with contextlib.suppress(OSError), open(folder / rel, "rb") as stream:
                head = stream.read(20)
                if head.startswith(b"SQLite format 3\0") or head[16:20] == b"\xde\xc0\xef\xbe":      # LMDB
                    out.add(rel)
    return out


def _names(folder: Path) -> list[str]:
    try:
        return os.listdir(folder)
    except OSError:
        return []


def database_digest(folder: Path, rel: str, members: list[str], scratch: Path) -> str | None:
    """What is in a SQLite database: its tables and rows, not how the file holds them, with what is still in its log.
    Read from a copy. None where it can't be told (another kind of database, a module this device hasn't)."""
    scratch.mkdir(mode=0o700)
    try:
        for member in members:
            if not member.endswith("-shm"):
                shutil.copyfile(folder / member, scratch / ("db" + member[len(rel):]), follow_symlinks=False)
        with contextlib.closing(sqlite3.connect(scratch / "db")) as db:
            db.text_factory = bytes
            digest = hashlib.sha256()

            def add(row: tuple) -> None:
                for value in row:
                    data = value if isinstance(value, bytes) else repr(value).encode()
                    digest.update(f"{type(value).__name__}:{len(data)}:".encode() + data)
                digest.update(b"\n")
            for pragma in ("user_version", "application_id", "encoding"):
                add(db.execute(f"PRAGMA {pragma}").fetchone())
            tables = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()
            for row in tables:
                add(row)
                if row[0] == b"table" and not (row[3] or b"").upper().startswith(b"CREATE VIRTUAL"):
                    name = row[1].decode().replace('"', '""')
                    for values in db.execute(f'SELECT * FROM "{name}" NOT INDEXED'):
                        add(values)
            return digest.hexdigest()
    except (sqlite3.Error, OSError, UnicodeDecodeError):
        return None
    finally:
        remove_tree(scratch)


def travels(manifest: dict) -> int:
    """The bytes of a state that are in the account."""
    return sum(e.get("s", 0) for e in manifest["files"].values() if e["t"] == "f" and not e.get("large"))


def _bytes_key(files: dict[str, dict], rel: str) -> str:
    return f"{files[rel]['h']}+{(files.get(rel + '-wal') or {}).get('h', '')}"


def state_of(manifest: dict | None, arch: str | None, *, here: str = "", known: dict[str, str] | None = None, own: set[str] = frozenset()) -> State | None:
    """The manifest as the rule compares it: as a device with CPU ``arch`` has it, or with every CPU's files (None).
    ``here``: this device; a large file of its own isn't left out for it, so it can be deleted, nor is one it holds for a
    version (``own``: digests). ``known``: {bytes of a database: its content}, for manifests from before version 3."""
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
            kind = "db" if entry.get("k") == "db" else "settings" if rel in SETTINGS_KEYFILES else "file"
            digest = entry.get("c") or (known or {}).get(_bytes_key(rows, rel)) or entry["h"]
            files[start + rel] = Entry(digest, entry["s"], entry["m"], kind)
            if entry.get("large") and entry["large"] != here and entry["h"] not in own:
                left[start + rel] = TOO_LARGE
    for path, dump in (manifest.get("dconf") or {}).items():
        if dump.strip():
            files[f"dconf:{path}"] = Entry(hashlib.sha256(dump.encode()).hexdigest(), len(dump), 0, "settings")
    emptied = bool(manifest.get("emptied")) and not files
    return State(manifest.get("state") or content_id(files, None, emptied), manifest.get("parent") or "", manifest.get("device") or "",
                 _use(manifest.get("used")), files, left, emptied)


def _use(value: object) -> Use | None:
    """A use as a state names it; one that is ahead of now has no time (it would win for ever)."""
    return parse_use(value, now=int((time.time() + AHEAD) * 1000))


def pieces(manifest: dict) -> set[str]:
    """Every piece a manifest's files are in."""
    return {part[0] for rows in (manifest.get("files") or {}, *(manifest.get("arch_files") or {}).values()) for entry in rows.values()
            for part in [*(entry.get("p") or []), *(entry.get("pad") or [])]}


# ---------------------------------------------------------------- uploads: spooled, checked in one batch, sent in random order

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


# ---------------------------------------------------------------- the sync of one app

def _inode(folder: Path) -> int:
    return folder.stat().st_ino if folder.is_dir() else 0


def apart(local: LocalState, app: str) -> set[str]:
    """The app's files that stay on this device only, as of the last look (AppData._note_left)."""
    return {rel for rel, mark in local.get(f"apart:app:{app}", {}).items() if mark[0]}


class AppData:
    def __init__(self, engine: Engine, local: LocalState, device: str, device_name: str = "") -> None:
        self.engine = engine
        self.local = local
        self.device = device
        self.device_name = device_name
        self.root = local.path.parent
        (self.root / "manifests").mkdir(mode=0o700, exist_ok=True)
        self.patterns = excludes()
        self.arch = apps.native_arch()
        self.versions_root = Path.home() / ".local/share/luma/connect-sync/versions"
        self._uses = 0
        self.use_log = UseLog(local, device)        # appuse_source.py tells it, the Hub's answers give it the time
        engine.hub.on_time = self.use_log.server_time
        self.still_quiet: Callable[[str], bool] = lambda app: True    # the service sets this from its watcher
        self.changed: Callable[[str], None] = lambda app: None        # something overview(), versions() or devices() says
        self.device_globs: Callable[[str], list[str]] = lambda app: []          # what the app keeps here (SetDeviceFiles)
        self.older_luma: Callable[[], bool] = lambda: True          # whether a device of the account may still use the old place
        self.account_state: Callable[[], dict] = lambda: {}           # the Hub's last answer about the account

    def patterns_for(self, target: Target) -> list[str]:
        return self.patterns + target.exclude if target.exclude else self.patterns

    def left_out(self, target: Target, known=()) -> set[str]:
        return left_out(target.folder, self.patterns_for(target), known, apart(self.local, target.app), self.device_globs(target.app))

    # -- local bookkeeping
    def info(self, app: str) -> dict:
        return self.local.get(f"app:{app}", {})

    def set_info(self, app: str, **values) -> dict:
        info = {**self.info(app), **values}
        self.local.put(f"app:{app}", info)
        return info

    def mark_opened(self, app: str) -> None:
        """The person ran the app here (the quiet watcher saw it close; Sync's own helpers never count)."""
        self.local.put(f"opened:{app}", time.time())      # its own key: the watcher's thread never rewrites app info

    def opened_since_sync(self, app: str) -> bool:
        """Whether the person ran the app here since this device last synced it. A conflict card is for files the person
        changed on two devices; files an app wrote by itself on a device nobody opened it on just take the newest (the
        other copy is kept aside either way). Never synced is not "opened": the first sync of a device that has the app
        but never ran it (a TV with Filer in its image) found a card for files nobody touched."""
        synced = float(self.info(app).get("last_synced") or 0)
        opened = float(self.local.get(f"opened:{app}", 0) or 0)
        return bool(opened) and opened >= synced

    def enabled(self, app: str) -> bool:
        return self.info(app).get("enabled", True) and not denied(app)

    def _manifest_path(self, target: Target, old: bool = False) -> Path:
        return self.root / "manifests" / f"{hashlib.sha256((target.old_zone if old else target.zone).encode()).hexdigest()[:24]}.json"

    def base_manifest(self, target: Target) -> dict | None:
        try:
            return json.loads(self._manifest_path(target).read_text())
        except (FileNotFoundError, ValueError):
            return None

    def _keep_base(self, target: Target, manifest: dict, snapshot: str) -> None:
        path = self._manifest_path(target)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest))
        os.chmod(temporary, 0o600)
        temporary.replace(path)
        self.set_info(target.app, base=snapshot, owner=target.owner, folder=_inode(target.folder), next=None)

    def _away(self, target: Target, base: dict) -> bool:
        """The app's folder is missing, or another one than was synced last and without a file in it, while files were
        synced: a disk that isn't there, a reinstall, a copy on its way. Nothing is sent or applied then, so what comes
        back is compared with what it was. Empty in the next cycle too, it counts as emptied; missing, it never does.
        Emptied in the very folder synced last, its files were deleted."""
        here, info = _inode(target.folder), self.info(target.app)
        if not any(entry["t"] != "d" for entry in view(base, self.arch).values()) or target.folder.is_symlink() or \
                any(not stat.S_ISDIR(entry.st_mode) for _rel, entry in walk(target.folder, self.patterns_for(target))):
            if info.get("empty") is not None:
                self.set_info(target.app, empty=None)
            return False
        if here and (info.get("folder") in (None, here) or info.get("empty") == here):
            return False
        self.set_info(target.app, empty=here)
        return True

    def local_changed(self, target: Target, base: dict | None) -> bool:
        dconf = dconf_paths(target.app) if target.kind == "flatpak" else []
        if base is None:
            return bool(quick_state(target.folder, self.patterns_for(target))) or any(dconf_dump(p) for p in dconf)
        left: dict[str, str] = {}
        here, there, account = quick_state(target.folder, self.patterns_for(target), left), manifest_state(base, self.arch), view(base, self.arch)
        # A file too large to travel belongs to the state, too (look()), but for those that stay here only.
        large = {unit_of(rel) for rel, why in left.items() if why == "large" and rel not in apart(self.local, target.app)} \
            - set(self.info(target.app).get("unseen") or ())
        for rel in self.left_out(target, there):
            if unit_of(rel) not in large:
                here.pop(rel, None), there.pop(rel, None)
        seen = self._seen(target)
        for rel in (rel for rel, why in left.items() if why == "large" and unit_of(rel) in large):
            info = os.lstat(target.folder / rel)
            here[rel] = ["f", *_stat_key(info)]
            if rel in account and (was := seen.get(rel)) and was[0] == [info.st_ino, *_stat_key(info)] and was[1]["h"] == account[rel].get("h"):
                there[rel] = here[rel]              # the same bytes, whoever brought them
        for rel, entry in account.items():
            if entry.get("large") and entry["large"] != self.device and rel not in here:
                there.pop(rel, None)                # it is on another device only
        if here != there:
            return True
        return any(dconf_state(path) != dump for path, dump in (base.get("dconf") or {}).items()) or \
            bool(set(dconf) - set((base.get("dconf") or {}).keys()))

    # -- snapshot (upload)
    def snapshot(self, target: Target, parent: str | None, base: dict | None, version_date: int = 0,
                 version: str = "", look: dict | None = None, now: dict | None = None) -> tuple[str, dict]:
        """Read the closed app's folder and upload what is new. Returns (snapshot id, manifest). ``look``: the folder as
        the rule saw it; what is sent is exactly that, or nothing is. ``now``: the account's state, for what this device
        only passes on and whose pieces in ``base`` are gone."""
        if target.folder.is_symlink():
            raise SnapshotAborted("the app's data folder is a symlink")
        zone = self.engine.zone(target.zone)["zone"]  # type: ignore[index]
        account = view(base, self.arch)
        previous = {rel: entry for rel, entry in account.items() if entry["t"] == "f"} if (base or {}).get("v") == 3 else {}
        look = look or self.look(target, base)
        gone = self.engine.missing(zone, sorted(pieces(base))) if base and pieces(base) else set()     # swept since, or in the old place
        previous = {rel: entry for rel, entry in previous.items() if not any(part[0] in gone for part in [*(entry.get("p") or []), *(entry.get("pad") or [])])}
        seen = view(look, self.arch)
        files: dict[str, dict] = {}
        uploads = Uploads(self.engine, zone, self.root / f".spool-{secrets.token_hex(4)}")
        pack: list[tuple[str, bytes]] = []
        pack_size = 0
        random_bytes = secrets.token_bytes

        def flush_pack() -> None:
            nonlocal pack, pack_size
            if not pack:
                return
            data = b"".join(content for _rel, content in pack)
            blob, generation = uploads.add(data, crypto.padme(len(data)))
            offset = 0
            for rel, content in pack:
                files[rel]["p"] = [[blob, generation, offset, len(content)]]
                offset += len(content)
            pack, pack_size = [], 0

        try:
            root = open_folder(target.folder) if target.folder.is_dir() else None
            units: dict[str, list[str]] = {}
            stay, left = self.left_out(target, account), {}
            files.update({rel: dict(seen[rel]) for rel in seen if rel in stay or seen[rel].get("large")})   # as look() found them
            for rel, info in walk(target.folder, self.patterns_for(target), left):
                if rel in stay:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    files[rel] = {"t": "d", "m": stat.S_IMODE(info.st_mode)}
                    continue
                if stat.S_ISLNK(info.st_mode):
                    files[rel] = {"t": "l", "to": os.readlink(target.folder / rel)}
                    continue
                units.setdefault(unit_of(rel), []).append(rel)
                old = previous.get(rel)
                key = _stat_key(info)
                if old and [old.get("ds", old["s"]), old["mt"], old["m"]] == key and old.get("p") is not None:
                    files[rel] = dict(old)
                    if "arch" not in old and maybe_binary(rel, info.st_mode):
                        # Sent before binaries were told apart: look once, so other CPUs keep their own.
                        fd = open_verified(root, rel, info)  # type: ignore[arg-type]
                        try:
                            if elf_arch(os.pread(fd, 20, 0)):
                                files[rel]["arch"] = self.arch
                        finally:
                            os.close(fd)
                    continue
                entry: dict = {"t": "f", "s": info.st_size, "mt": info.st_mtime_ns, "m": stat.S_IMODE(info.st_mode)}
                digest = hashlib.sha256()
                fd = open_verified(root, rel, info)  # type: ignore[arg-type]
                if maybe_binary(rel, info.st_mode):
                    if elf_arch(os.pread(fd, 20, 0)):
                        entry["arch"] = self.arch      # this device's build: other CPUs keep their own
                with os.fdopen(fd, "rb") as stream:
                    if info.st_size > LARGE:
                        parts, read = [], 0
                        while read < info.st_size:
                            block = stream.read(min(BLOCK, info.st_size - read))
                            if not block:
                                raise SnapshotAborted(f"{rel} changed while it was read")
                            digest.update(block)
                            parts.append(uploads.add(block, BLOCK) + [0, len(block)])
                            read += len(block)
                        # Pad the whole file to its Padmé length with random blocks: only that bucket shows.
                        padding, pads = crypto.padme(info.st_size) - BLOCK * len(parts), []
                        while padding > 0:
                            pads.append(uploads.add(random_bytes(min(BLOCK, padding)), BLOCK))
                            padding -= BLOCK
                        entry["p"], entry["pad"] = parts, pads
                    else:
                        content = stream.read(info.st_size + 1)
                        if len(content) != info.st_size:
                            raise SnapshotAborted(f"{rel} changed while it was read")
                        if rel in SETTINGS_KEYFILES:
                            stripped = strip_window_state(content.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape")
                            if stripped != content:
                                entry["s"], entry["ds"], content = len(stripped), info.st_size, stripped
                        digest.update(content)
                        if content:
                            if pack_size + len(content) > PACK_LIMIT:
                                files[rel] = entry
                                flush_pack()
                            pack.append((rel, content))
                            pack_size += len(content)
                        else:
                            entry["p"] = []
                    if os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns:
                        raise SnapshotAborted(f"{rel} changed while it was read")
                entry["h"] = digest.hexdigest()
                files[rel] = entry
            flush_pack()
            if root is not None:
                os.close(root)
            if {rel for rel, why in left.items() if why != "unreadable"} - stay:
                raise SnapshotAborted("a file that can't sync appeared while the folder was read")
            for unit, members in units.items():
                for rel in members:
                    if len(members) > 1:
                        files[rel]["u"] = unit
                    files[rel].update({key: seen[rel][key] for key in ("k", "c") if key in seen.get(rel, {})})
            if not self.still_quiet(target.app):
                raise SnapshotAborted("the app opened while it was read")
            # Native binaries per CPU: this device's from the walk, the other CPUs' as they were.
            arch_files = {arch: dict(entries) for arch, entries in ((base or {}).get("arch_files") or {}).items() if arch != self.arch}
            own = {rel: entry for rel, entry in files.items() if entry.get("arch") == self.arch}
            if own:
                arch_files[self.arch] = own
            manifest = {"v": 3, "parent": (base or {}).get("state", ""), "used": look["used"], "left_out": look["left_out"], "emptied": look["emptied"],
                        "app": target.app, "owner": target.owner, "kind": target.kind, "files": files, "arch_files": arch_files,
                        "dconf": {path: dconf_state(path) for path in (dconf_paths(target.app) if target.kind == "flatpak" else [])},
                        "version_date": version_date, "version": version, "device": self.device, "created": int(time.time())}
            manifest["state"] = state_of(manifest, None).id
            if manifest["state"] != look["state"] or manifest["dconf"] != look["dconf"]:
                raise SnapshotAborted("the folder changed while it was read")
            gone -= set(uploads.pending)        # a piece's id comes from its content: read again here, it goes up again
            if gone & pieces(manifest):
                manifest = self._without_gone(self._from_old(target, manifest, gone, uploads), gone, now)
            manifest = self.store_manifest(zone, manifest, parent, uploads)
            manifest["_uploaded"] = uploads.send()
        finally:
            uploads.close()
        return manifest["_snapshot"], manifest

    def _from_old(self, target: Target, manifest: dict, gone: set[str], uploads: Uploads) -> dict:
        """What this device passes on without having it (another CPU's files), from the old place into the new one."""
        old = self.engine.zone(target.old_zone, create=False)
        if old is None:
            return manifest
        manifest, moved = json.loads(json.dumps(manifest)), {}
        for rows in (manifest["files"], *manifest["arch_files"].values()):
            for part in (part for entry in rows.values() for part in [*(entry.get("p") or []), *(entry.get("pad") or [])] if part[0] in gone):
                if part[0] not in moved:
                    try:
                        data = self.engine.get_blob(old["zone"], part[0])
                        moved[part[0]] = uploads.add(data, crypto.padme(len(data)))
                    except HubError as error:
                        if error.status != 404:
                            raise
                        moved[part[0]] = part[:2]
                part[:2] = moved[part[0]]
        return manifest

    @staticmethod
    def _without_gone(manifest: dict, gone: set[str], now: dict | None) -> dict:
        """What this device passes on without having it, after the state it knew it from was swept: as the account has it
        now, or not at all."""
        def whole(entry: dict | None) -> bool:
            return entry is not None and not any(part[0] in gone for part in [*(entry.get("p") or []), *(entry.get("pad") or [])])

        def rest(rows: dict, theirs: dict) -> dict:
            return {rel: entry if whole(entry) else theirs[rel] for rel, entry in rows.items() if whole(entry) or whole(theirs.get(rel))}
        now = now or {}
        out = {**manifest, "files": rest(manifest["files"], now.get("files") or {}),
               "arch_files": {arch: rest(rows, (now.get("arch_files") or {}).get(arch) or {}) for arch, rows in manifest["arch_files"].items()}}
        out["state"] = state_of({**out, "state": ""}, None).id          # type: ignore[union-attr]
        return out

    def store_manifest(self, zone: str, manifest: dict, parent: str | None, uploads: Uploads | None = None) -> dict:
        """The manifest as padded pieces; its id is the hash of its canonical form."""
        clean = {key: value for key, value in manifest.items() if not key.startswith("_")}
        body = json.dumps(clean, sort_keys=True).encode()
        own = uploads is None
        uploads = uploads or Uploads(self.engine, zone, self.root / f".spool-{secrets.token_hex(4)}")
        try:
            pieces = [uploads.add(body[start:start + MANIFEST_PIECE], crypto.padme(len(body[start:start + MANIFEST_PIECE])))
                      for start in range(0, len(body), MANIFEST_PIECE)]
            if own:
                uploads.send()
        finally:
            if own:
                uploads.close()
        return {**clean, "_blobs": pieces, "_snapshot": hashlib.sha256(body).hexdigest()[:32], "_parent": parent}

    def publish(self, target: Target, snapshot: str, manifest: dict) -> bool:
        head = {"snapshot": snapshot, "parent": manifest.get("_parent"), "manifest": manifest["_blobs"], "device": self.device,
                "owner": target.owner, "device_name": self.device_name, "created": manifest["created"],
                "version_date": manifest.get("version_date", 0), "version": manifest.get("version", ""), "state": manifest.get("state", ""), "old": self.info(target.app).get("old"),
                "since": self.info(target.app).get("since_new") or self.now(),
                "bytes": travels(manifest)}
        if last := self.engine.get(target.zone, "head")[1]:
            head["line"] = [last["snapshot"], *(last.get("line") or [])][:LINE]
        self._note(target, manifest, snapshot, _inode(target.folder), self._uses, sent=True)
        ok, _current = self.engine.save(target.zone, "head", head)
        return ok

    def remote_manifest(self, target: Target, head: dict, label: str | None = None) -> dict:
        if head.get("owner") != target.owner:
            raise SnapshotAborted("the snapshot belongs to another publisher of this app")
        zone = self.engine.zone(label or target.zone, create=False)["zone"]  # type: ignore[index]
        pieces = head.get("manifest") or []
        if not all(isinstance(p, list) and len(p) == 2 and _part_ok(p + [0, 0]) for p in pieces) or len(pieces) > 64:
            raise SnapshotAborted("the snapshot's manifest list is malformed")
        body = b"".join(self.engine.get_blob(zone, blob) for blob, _generation in pieces)
        if hashlib.sha256(body).hexdigest()[:32] != head["snapshot"]:
            raise SnapshotAborted("the snapshot's manifest does not match its id")
        manifest = check_manifest(target, json.loads(body))
        manifest["_snapshot"] = head["snapshot"]
        return manifest

    # -- apply (download)
    def _assemble(self, zone: str, entry: dict, destination: Path, cache: dict[str, bytes]) -> None:
        """Write a file from its pieces, hashing while writing (review L2)."""
        digest = hashlib.sha256()
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            for blob, _generation, offset, length in entry["p"]:
                if blob not in cache:
                    if len(cache) > 8:
                        cache.clear()
                    cache[blob] = self.engine.get_blob(zone, blob)
                piece = cache[blob][offset:offset + length]
                if len(piece) != length:
                    raise SnapshotAborted("a piece is shorter than the manifest says")
                digest.update(piece)
                stream.write(piece)
        if digest.hexdigest() != entry["h"]:
            raise SnapshotAborted("a file did not match its manifest")

    def _keep_rest(self, folder: Path, staging: Path, current: dict[str, os.stat_result], synced: dict[str, dict],
                   own: set[str], patterns: list[str]) -> list[str]:
        """What is in the folder and not in the new state stays, whatever the reason it isn't there. Only what may sync and
        was synced exactly as it is now (``synced``) is left behind: then it was deleted or replaced on another device.
        ``own``: this device's copies that are in the new state already.

        Files are linked, so nothing is without a name whenever the update stops. What can't be kept stops the update.
        Returns the folders that never sync: they are moved whole after the swap (_finish), a cache holds too many files."""
        matcher, whole = _matcher(patterns), []
        base, new = staging.resolve(), dict(everything(staging))
        units = {unit_of(rel) for rel, info in new.items() if not stat.S_ISDIR(info.st_mode)}
        folders: list[tuple[str, os.stat_result]] = []

        def room(rel: str) -> Path:
            try:
                (staging / rel).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            except OSError as error:
                raise SnapshotAborted(f"{rel} stays on this device, and the new state has no room for it: {error.strerror}") from None
            if (staging / rel).parent.resolve() != base / Path(rel).parent:
                raise SnapshotAborted("the manifest would write through a symlink")
            return staging / rel

        for rel, info in everything(folder, closed=lambda rel: matcher.one(rel.split("/"))):
            entry, special = synced.get(rel), False
            if stat.S_ISDIR(info.st_mode) and matcher.one(rel.split("/")):
                if os.path.lexists(room(rel)):
                    raise SnapshotAborted(f"{rel} isn't synced as it is here")
                whole.append(rel)
                continue
            if stat.S_ISDIR(info.st_mode):
                folders.append((rel, info))
                if not (rel in current and entry and entry["t"] == "d") and not os.path.lexists(staging / rel):
                    room(rel).mkdir(mode=0o700)
                continue                        # where a file is now, whatever stays in this folder stops the update
            if stat.S_ISREG(info.st_mode):
                same = bool(entry) and entry["t"] == "f" and [entry.get("ds", entry["s"]), entry["mt"], entry["m"]] == _stat_key(info)
            elif stat.S_ISLNK(info.st_mode):
                to = os.readlink(folder / rel)
                # One that leaves the folder is dropped by the other devices: nobody deleted it.
                same = bool(entry) and entry["t"] == "l" and entry["to"] == to and safe_link(rel, to)
            else:
                same, special = False, True     # a socket or pipe holds nothing
            if rel in own or rel in current and same:
                continue
            taken = os.path.lexists(staging / rel)
            if special and taken or rel.endswith("-shm") and unit_of(rel) in units:
                continue                        # SQLite makes a database's -shm anew from its log
            if taken or unit_of(rel) in units:
                raise SnapshotAborted(f"{rel} isn't synced as it is here")
            try:
                os.link(folder / rel, room(rel), follow_symlinks=False)
                now = os.lstat(staging / rel)
            except OSError as error:
                if special:
                    continue
                raise SnapshotAborted(f"{rel} stays on this device and can't be kept: {error.strerror}") from None
            if (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
                raise SnapshotAborted("the folder changed during the update")
        for rel, info in reversed(folders):
            if rel not in new and os.path.isdir(staging / rel):
                os.chmod(staging / rel, stat.S_IMODE(info.st_mode) | 0o700)
                os.utime(staging / rel, ns=(info.st_mtime_ns, info.st_mtime_ns))
        return whole

    def _finish(self, target: Target, old: Path, whole: list[str]) -> None:
        """After the swap: the folders that never sync move over, then the old folder goes. What can't move keeps it."""
        self.set_info(target.app, folder=_inode(target.folder))
        for rel in whole:
            source, destination = old / rel, target.folder / rel
            try:
                mode = stat.S_IMODE(os.lstat(source).st_mode)
            except FileNotFoundError:
                continue                    # moved before an update was stopped
            if os.path.lexists(destination):    # the app made it again already: the rest of what was in it joins it
                _join(source, destination)
                continue
            try:
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.chmod(source.parent, 0o700)              # on its way out, and it may be read-only
                if not mode & 0o200:
                    os.chmod(source, mode | 0o700)          # a folder that isn't writable can't change its parent
                os.rename(source, destination)
                if not mode & 0o200:
                    os.chmod(destination, mode)
            except OSError as error:
                log.warning("%s: %s couldn't be moved over yet: %s", target.app, rel, error)      # the next cycle tries again
                return
        sync_folder(target.folder.parent)       # also where a stop left it: the swap is on the disk before the old folder goes
        for above in {(target.folder / rel).parent for rel in whole}:
            sync_folder(above)                  # what moved over has its new name
        remove_tree(old)
        self.set_info(target.app, swap=None)

    def _note_next(self, target: Target, staging: Path, manifest: dict, account: dict | None, foreign: set[str]) -> None:
        """What the new folder has in common with the account, before it is in place: stopped right after, the app may run in
        it, and what the person does there is a change to this state, not a folder that never synced."""
        common = account or manifest
        if not common.get("_snapshot") or self.local.get(f"hollow:app_data:{target.app}") is not None:
            return
        self._note(target, {**common, "files": {rel: entry for rel, entry in common["files"].items() if rel not in foreign}},
                   common["_snapshot"], staging.stat().st_ino, self._uses if account is None else None)

    def _note(self, target: Target, common: dict, snapshot: str, folder: int, uses: int | None, sent: bool = False) -> None:
        """The state this device and the account have in common once what comes next is done, whatever stops it after that.
        ``folder``: where it is true; ``uses``: how many uses are in it then; ``sent``: only if the account has it, too
        (_settle)."""
        path = self._manifest_path(target).with_suffix(".next")
        path.write_text(json.dumps({key: value for key, value in common.items() if not key.startswith("_")}))
        path.chmod(0o600)
        self.set_info(target.app, next={"folder": folder, "snapshot": snapshot, "owner": target.owner, "sent": sent, "uses": uses})

    def _done(self, target: Target, note: dict) -> None:
        """What was noted is so. Needs no room: the disk may have run full."""
        path = self._manifest_path(target).with_suffix(".next")
        if path.is_file():                  # else it is in place already
            path.replace(path.with_suffix(".json"))
        self.set_info(target.app, base=note["snapshot"], owner=note["owner"], folder=note["folder"], next=None,
                      **({"use_synced": note["uses"]} if note["uses"] is not None else {}))
        log.info("%s: what was stopped halfway is finished", target.app)

    def _settle(self, target: Target) -> None:
        """What a stop left and only the account can tell, or has to take in, before the folder is read. The app is closed."""
        note, head = self.info(target.app).get("next"), self.engine.get(target.zone, "head")[1] or {}
        if note and note["owner"] == target.owner and note["snapshot"] in (head.get("snapshot"), *(head.get("line") or [])):
            self._done(target, note)        # it was sent, and others may have sent since
        elif note:
            self.set_info(target.app, next=None)
        swap = self.info(target.app).get("swap")
        if swap and target.folder.is_dir():
            self._put_back(target, target.folder.parent / str(swap[0]))

    def _put_back(self, target: Target, old: Path) -> None:
        """An update was stopped between its two renames, and the app was opened before Sync came back: it made a folder of its
        own. What the device had goes back, and what was made meanwhile is kept like any state that gives way."""
        if app_is_foreign := target.app in self.local.get("foreign:app_data", []):
            for rel, state in quick_state(target.folder, self.patterns_for(target)).items():
                if state[0] == "f":
                    self.keep_version(target, rel, target.folder / rel, f"{self.device_name or 'this device'} (replaced)")
        look = self.look(target, None)
        if not app_is_foreign and any(entry["t"] != "d" for entry in view(look, self.arch).values()):
            at, head = self.engine.get(target.zone, "head")
            if self._sweeping(head):
                raise SnapshotAborted("another device tidies this app's versions up")
            _snapshot, mine = self.snapshot(target, None, None, look=look)
            self._keep_state(target, mine, winner=self.device_name, notice=bool(look["used"]))
            if not self._steady(target, at, mine["state"]):
                raise SnapshotAborted("the account changed meanwhile")
        root = open_folder(target.folder)
        try:
            self._put_large(target, root, {rel: entry for rel, entry in view(look, self.arch).items() if entry.get("large") == self.device})
        finally:
            os.close(root)
        if not self.still_quiet(target.app):
            raise SnapshotAborted("the app opened meanwhile")
        meanwhile = old.with_name(f".{target.folder.name}.luma-sync-{secrets.token_hex(4)}")
        os.rename(target.folder, meanwhile)
        os.rename(old, target.folder)           # stopped right before this, _recover does it
        self.set_info(target.app, swap=None)
        remove_tree(meanwhile)
        log.info("%s: the folder from before an update that was stopped is back", target.app)

    def _recover(self, target: Target) -> None:
        """An update that was stopped between its two renames left the app without its folder: the old one goes back. One that
        was stopped after them is finished."""
        self._recover_folder(target)
        note = self.info(target.app).get("next")
        if note and not note["sent"]:
            if note["folder"] == _inode(target.folder) and note["owner"] == target.owner:
                self._done(target, note)
            else:
                self.set_info(target.app, next=None)
        self._tidy_large(target)

    def _recover_folder(self, target: Target) -> None:
        folder, before = target.folder, self.local.get(f"base:app:{target.app}") or {}
        if before.get("swap"):              # stopped under an earlier sign-in of this account
            self.set_info(target.app, swap=before["swap"])
            self.local.put(f"base:app:{target.app}", {**before, "swap": None})
        swap, last = (self.info(target.app).get(name) for name in ("swap", "folder"))
        for left in folder.parent.glob(f".{glob.escape(folder.name)}.luma-sync-[0-9a-f]*"):
            # A folder that was being built when the service was stopped: copies and links, nothing of its own.
            if left.is_dir() and not left.is_symlink() and time.time() - left.stat().st_ctime > 86400:
                remove_tree(left)
        if not swap:
            olds = [old for old in folder.parent.glob(f".{glob.escape(folder.name)}.luma-sync-old-*") if old.is_dir() and not old.is_symlink()]
            if len(olds) == 1 and not os.path.lexists(folder) and last in (None, _inode(olds[0])):
                os.rename(olds[0], folder)      # the version before didn't note the swap
            return
        old = folder.parent / str(swap[0])
        if old.parent == folder.parent and old.is_dir() and not old.is_symlink():
            if not os.path.lexists(folder):
                os.rename(old, folder)
            elif folder.stat().st_ino == swap[1]:
                self._finish(target, old, swap[2])      # the new one is in place
                return
            else:
                return                  # the app was opened in between and made a new one: _put_back
        self.set_info(target.app, swap=None)

    def apply(self, target: Target, manifest: dict, *, local_keep: set[str] | None = None, sent: dict | None = None,
              account: dict | None = None, label: str | None = None, progress=None) -> dict:
        """Build the folder described by manifest beside the current one and swap it in. Returns the manifest as applied.

        ``sent``: what this device had when it was merged, kept by the merge, or what _set_aside kept. ``account``: what the
        account has while the merged state isn't published. It becomes the base: what only this device has is new then, not
        deleted there. ``label``: the zone the manifest's pieces are in."""
        zone = self.engine.zone(label or target.zone, create=False)["zone"]  # type: ignore[index]
        manifest = check_manifest(target, manifest, view(sent, self.arch))
        folder = target.folder
        if folder.is_symlink():
            raise SnapshotAborted("the app's data folder is a symlink")
        folder.parent.mkdir(parents=True, exist_ok=True)
        staging = folder.parent / f".{folder.name}.luma-sync-{secrets.token_hex(4)}"
        staging.mkdir(mode=0o700)
        current = {rel: info for rel, info in walk(folder, self.patterns_for(target))}
        root = open_folder(folder) if folder.is_dir() else None
        base = self.base_manifest(target) or {}
        known = {rel: e for rel, e in view(base, self.arch).items() if e["t"] == "f"}
        mine = view(manifest, self.arch)
        stay = self.left_out(target, mine)
        here_now = view(sent, self.arch)
        # This device's own large files that the new state doesn't name go with the version that does, never beside another
        # state's files. A manifest from before version 3 couldn't name them.
        aside = {rel: entry for rel, entry in here_now.items() if entry.get("large") == self.device and mine.get(rel, {}).get("h") != entry["h"]} \
            if manifest.get("v") == 3 else {}
        units = {unit_of(rel) for rel in aside}
        stay = {rel for rel in stay if unit_of(rel) not in units}
        cache: dict[str, bytes] = {}
        total = travels(manifest) or 1
        done = 0
        free = shutil.disk_usage(folder.parent).free
        if total > free:
            staging.rmdir()
            raise NoRoomHere(total, free)
        foreign: set[str] = set()          # another CPU's binary from a device that doesn't tag them yet
        disk: dict[str, int] = {}          # settings keyfiles as written here (with this device's window state)
        try:
            entries = sorted((rel, entry) for rel, entry in mine.items() if rel not in stay and not entry.get("large"))
            for rel, entry in entries:
                if entry["t"] == "d":
                    (staging / rel).mkdir(mode=0o700, parents=True, exist_ok=True)
            for rel, entry in entries:
                path = staging / rel
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if path.parent.resolve() != staging.resolve() / Path(rel).parent:
                    raise SnapshotAborted("the manifest would write through a symlink")
                if entry["t"] == "l":
                    os.symlink(entry["to"], path)
                    continue
                if entry["t"] != "f":
                    continue
                here = current.get(rel)
                same = here is not None and stat.S_ISREG(here.st_mode) and (
                    (here_now.get(rel, {}).get("h") == entry["h"] and manifest_state({"files": {rel: here_now[rel]}})[rel][1:] == _stat_key(here))
                    or (local_keep and rel in local_keep)
                    or (known.get(rel, {}).get("h") == entry["h"] and [known[rel].get("ds", known[rel]["s"]), known[rel]["mt"], known[rel]["m"]] == _stat_key(here)))
                if same and root is not None:
                    # Copied from the verified descriptor, never linked by path through the live folder.
                    source = open_verified(root, rel, here)  # type: ignore[arg-type]
                    with os.fdopen(source, "rb") as reader, open(path, "xb") as writer:
                        shutil.copyfileobj(reader, writer, 1024 * 1024)
                elif "p" not in entry:
                    raise SnapshotAborted(f"{rel} changed during the update")
                else:
                    self._assemble(zone, entry, path, cache)
                    if not entry.get("arch") and maybe_binary(rel, int(entry["m"])):
                        with open(path, "rb") as reader:
                            built_for = elf_arch(reader.read(20))
                        if built_for and built_for != self.arch:
                            # Never run another CPU's build here: this device's own copy stays, if it has one.
                            path.unlink()
                            foreign.add(rel)
                            if here is not None and stat.S_ISREG(here.st_mode) and root is not None:
                                source = open_verified(root, rel, here)  # type: ignore[arg-type]
                                with os.fdopen(source, "rb") as reader, open(path, "xb") as writer:
                                    shutil.copyfileobj(reader, writer, 1024 * 1024)
                                os.chmod(path, stat.S_IMODE(here.st_mode))
                                os.utime(path, ns=(here.st_mtime_ns, here.st_mtime_ns))
                            continue
                if rel in SETTINGS_KEYFILES and not same and here is not None and stat.S_ISREG(here.st_mode) and root is not None:
                    # The other device's settings, with this device's own window sizes and states kept.
                    source = open_verified(root, rel, here)  # type: ignore[arg-type]
                    with os.fdopen(source, "rb") as reader:
                        local_text = reader.read().decode("utf-8", "surrogateescape")
                    incoming = path.read_bytes().decode("utf-8", "surrogateescape")
                    merged_text = carry_window_state(incoming, local_text).encode("utf-8", "surrogateescape")
                    if merged_text != incoming.encode("utf-8", "surrogateescape"):
                        path.unlink()
                        with open(path, "xb") as writer:
                            writer.write(merged_text)
                if rel in SETTINGS_KEYFILES:
                    disk[rel] = path.stat().st_size
                os.chmod(path, int(entry["m"]) & 0o777)
                os.utime(path, ns=(entry["mt"], entry["mt"]))
                done += entry["s"]
                if progress:
                    progress(done / total)
            # This device's own build of a binary that another CPU's device replaced, from a device that hadn't
            # sent this one yet: it stays (and goes out tagged at the next snapshot), never deleted.
            for rel, entry in sorted((manifest.get("files") or {}).items()):
                here = current.get(rel)
                if rel in mine or not entry.get("arch") or entry["arch"] == self.arch or here is None \
                        or not stat.S_ISREG(here.st_mode) or root is None:
                    continue
                path = staging / rel
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if path.parent.resolve() != staging.resolve() / Path(rel).parent or os.path.lexists(path):
                    continue
                source = open_verified(root, rel, here)  # type: ignore[arg-type]
                with os.fdopen(source, "rb") as reader:
                    if elf_arch(reader.read(20)) != self.arch:
                        continue
                    reader.seek(0)
                    with open(path, "xb") as writer:
                        shutil.copyfileobj(reader, writer, 1024 * 1024)
                os.chmod(path, stat.S_IMODE(here.st_mode))
                os.utime(path, ns=(here.st_mtime_ns, here.st_mtime_ns))
                foreign.add(rel)
            self._put_large(target, root, aside)
            for rel, entry in mine.items():
                if entry.get("large") and rel not in stay and (kept := self._large_place(target) / entry["h"]).is_file():
                    (staging / rel).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    if (staging / rel).parent.resolve() != staging.resolve() / Path(rel).parent:
                        raise SnapshotAborted("the manifest would write through a symlink")
                    os.link(kept, staging / rel)
            for rel, entry in entries:
                if entry["t"] == "d":
                    os.chmod(staging / rel, (int(entry["m"]) & 0o777) | 0o700)
            whole: list[str] = []
            if folder.is_dir():
                whole = self._keep_rest(folder, staging, {rel: info for rel, info in current.items() if rel not in stay},
                                {**view(base, self.arch), **here_now}, foreign & set(current) | set(aside) | {f"{unit}-shm" for unit in units},
                                        self.patterns_for(target))
            if not self.still_quiet(target.app):
                raise SnapshotAborted("the app opened during the update; it applies at the next quiet point")
            for path, dump in (manifest.get("dconf") or {}).items():
                dconf_load(path, carry_window_state(dump, dconf_dump(path)))
            self._note_next(target, staging, manifest, account, foreign)
            sync_tree(staging)                  # before it is seen: a name without its contents would be read as a change
            sync_tree(self.root / "manifests")
            if folder.exists():
                old = folder.parent / f".{folder.name}.luma-sync-old-{secrets.token_hex(4)}"
                self.set_info(target.app, swap=[old.name, staging.stat().st_ino, whole])
                os.rename(folder, old)
                os.rename(staging, folder)
                sync_folder(folder.parent)
                self._finish(target, old, whole)
                self._tidy_large(target)
            else:
                os.rename(staging, folder)
                sync_folder(folder.parent)
        except BaseException:
            if staging.is_dir():
                remove_tree(staging)
            self._recover(target)
            raise
        finally:
            if root is not None:
                os.close(root)
        applied = {key: value for key, value in manifest.items() if not key.startswith("_")}
        for rel, size in disk.items():
            entry = dict(applied["files"][rel])
            entry.pop("ds", None)
            if size != entry["s"]:
                entry["ds"] = size
            applied["files"] = {**applied["files"], rel: entry}
        if sent and "changed" in sent:
            # What was made under another account and is still here: a file where the account keeps a folder, another CPU's build.
            marks, now = self.local.get(f"apart:app:{target.app}", {}), manifest_state(applied, self.arch)
            for rel in sent["changed"]:
                with contextlib.suppress(OSError):
                    info = os.lstat(folder / rel)
                    if stat.S_ISREG(info.st_mode) and ["f", *_stat_key(info)][:3] != now.get(rel, [])[:3]:
                        marks[rel] = [info.st_ino, info.st_size, info.st_mtime_ns]
            self.local.put(f"apart:app:{target.app}", marks)
        others = apart(self.local, target.app)
        foreign, stay = foreign - others, stay | others
        if foreign:
            # Not what the folder holds: left out of the base, so this device's own copy goes out tagged next time.
            applied["files"] = {rel: entry for rel, entry in applied["files"].items() if rel not in foreign}
        if self.local.get(f"hollow:app_data:{target.app}") is not None:
            self.local.put(f"hollow:app_data:{target.app}", [_inode(folder.parent), _inode(folder)])
        before, earlier = view(base, self.arch), set(self.info(target.app).get("unseen") or ())
        here, others = {unit_of(rel) for rel in stay}, {unit_of(rel) for rel in others}

        def what(entry: dict | None) -> tuple:
            return tuple((entry or {}).get(key) for key in ("t", "h", "to"))
        self.set_info(target.app, unseen=sorted({unit_of(rel) for rel in {*mine, *before} if unit_of(rel) in here and
                                                 mine.get(rel, {}).get("large") != self.device and
                                                 (unit_of(rel) in earlier | others or what(mine.get(rel)) != what(before.get(rel)))}))
        if account is None:
            # The folder now holds exactly the manifest (mtimes included), so it becomes the base.
            self._keep_base(target, applied, manifest["_snapshot"])
        else:
            def as_here(rel: str, entry: dict) -> dict:
                new = applied["files"].get(rel)
                return new if new and [new.get(k) for k in ("t", "h", "to", "m")] == [entry.get(k) for k in ("t", "h", "to", "m")] else entry
            self._keep_base(target, {**{key: value for key, value in account.items() if not key.startswith("_")},
                                     "files": {rel: as_here(rel, entry) for rel, entry in account["files"].items() if rel not in foreign}},
                            account["_snapshot"])
        return applied

    # -- large files of states that aren't in use
    def _large_place(self, target: Target) -> Path:
        """Beside the app's folder, so that a file only changes its name: {digest: file}."""
        return target.folder.parent / f".{target.folder.name}.luma-sync-large"

    def _put_large(self, target: Target, root: int | None, aside: dict[str, dict]) -> None:
        """A second name for each, before the folder is swapped: the first one goes with the old folder."""
        place = self._large_place(target)
        for rel, entry in aside.items():
            place.mkdir(mode=0o700, exist_ok=True)
            os.close(open_verified(root, rel, os.lstat(target.folder / rel)))       # type: ignore[arg-type]
            if not (place / entry["h"]).exists():
                os.link(target.folder / rel, place / entry["h"], follow_symlinks=False)
            info = os.lstat(place / entry["h"])
            if info.st_size != entry["s"] or info.st_nlink > 1 and info.st_mtime_ns != entry["mt"]:
                if info.st_nlink > 1:
                    (place / entry["h"]).unlink()
                raise SnapshotAborted(f"{rel} changed during the update")

    def _tidy_large(self, target: Target) -> None:
        """What is in the app's folder (again) has no second name: the app may write in it."""
        place = self._large_place(target)
        twice = {path.stat().st_ino: path for path in place.glob("*") if path.stat().st_nlink > 1}
        if twice:
            left: dict[str, str] = {}
            for _ in walk(target.folder, self.patterns_for(target), left):
                pass
            for rel in left:
                if path := twice.pop(os.lstat(target.folder / rel).st_ino, None):
                    path.unlink()
                    if os.lstat(target.folder / rel).st_nlink > 1:
                        for opened in (self.versions_root / target.app).glob(".*"):
                            remove_tree(opened)         # unpacked again when it is asked for
        with contextlib.suppress(OSError):
            place.rmdir()

    def _prune_large(self, target: Target) -> None:
        """A large file goes with the last state that names it."""
        place = self._large_place(target)
        kept = {path.name for path in place.glob("*")} if target.syncs and self.info(target.app).get("owner") == target.owner else set()
        if kept:
            for path in place.glob("*"):
                if path.name in kept - self._large_named(target):
                    path.unlink()
            self._tidy_large(target)

    # -- conflicts
    def keep_version(self, target: Target, rel: str, source: Path, who: str) -> Path:
        if not safe_relative(rel):
            raise SnapshotAborted("a kept version names a path outside the app's folder")
        for same in sorted((self.versions_root / target.app).glob(f"* {glob.escape(who)}")):
            # An update that is stopped again and again keeps one copy, not one each time.
            if (same / rel).is_file() and not (same / rel).is_symlink() and filecmp.cmp(source, same / rel, shallow=False):
                os.utime(same)
                return same / rel
        stamp = time.strftime("%Y%m%d-%H%M")
        # A copy already kept is never replaced: another one in the same minute goes into a folder of its own.
        for number in range(1, 10_000):
            destination = self.versions_root / target.app / f"{stamp} {who}{f' {number}' if number > 1 else ''}" / rel
            if not os.path.lexists(destination):
                break
            if destination.is_file() and source.is_file() and filecmp.cmp(source, destination, shallow=False):
                return destination
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copy2(source, destination, follow_symlinks=False)
        return destination

    def kept_versions(self, app: str) -> list[dict]:
        """The copies of an app's files kept on this device after a conflict, newest first:
        [{label, device, at, kept_until, files}] (label is the version's folder name, "<stamp> <device>")."""
        root = self.versions_root / app
        if not root.is_dir():
            return []
        out = []
        for version in root.iterdir():
            if not version.is_dir() or version.is_symlink() or version.name.startswith("."):
                continue
            stamp, _, device = version.name.partition(" ")
            try:
                at = int(time.mktime(time.strptime(stamp, "%Y%m%d-%H%M")))
            except ValueError:
                at = int(version.stat().st_mtime)
            files = sorted(p.relative_to(version).as_posix() for p in version.rglob("*") if p.is_file() and not p.is_symlink())
            out.append({"label": version.name, "device": device, "at": at, "files": files[:50]})
        told = self.local.get(f"copies:{app}", {})
        now = {row["label"]: told.get(row["label"]) or self.now() for row in out}
        if now != told:
            self.local.put(f"copies:{app}", now)            # the person sees them in Settings from now on
        for row in out:
            row["kept_until"] = now[row["label"]] + VERSION_DAYS * 86400
        return sorted(out, key=lambda v: -v["at"])

    def use_copy(self, target: Target, label: str) -> list[str]:
        """Put a kept copy back in the app's folder (the app is closed); what it replaces is kept the same way."""
        root = self.versions_root / target.app
        version = root / label
        if not label or "/" in label or label.startswith(".") or version.parent != root or not version.is_dir() or version.is_symlink():
            raise SnapshotAborted("That copy isn't kept on this device any more.")
        replaced = []
        for source in sorted(p for p in version.rglob("*") if p.is_file() and not p.is_symlink()):
            rel = source.relative_to(version).as_posix()
            if not safe_relative(rel):
                raise SnapshotAborted("a kept version names a path outside the app's folder")
            current = target.folder / rel
            if current.is_symlink() or current.parent.resolve() != target.folder.resolve() / Path(rel).parent:
                raise SnapshotAborted("a kept version would write through a link")
            if current.is_file():
                self.keep_version(target, rel, current, self.device_name or "this device")
            current.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, current, follow_symlinks=False)
            replaced.append(rel)
        shutil.rmtree(version, ignore_errors=True)
        return replaced

    def prune_versions(self) -> None:
        """What the person saw VERSION_DAYS ago goes. A version nobody has seen the notice of stays."""
        aged = self._aged()
        cutoff = self.now() - VERSION_DAYS * 86400
        for app, target in targets(self.device).items():
            for label, told in self.local.get(f"copies:{app}", {}).items():
                if aged and told < cutoff and label and "/" not in label and not label.startswith("."):
                    remove_tree(self.versions_root / app / label)
            for row in self.versions(target) if target.syncs else ():
                if aged and row["until"] and row["until"] < self.now() and row["id"] != self._offered(app):
                    self._forget_version(target, row["id"])
            try:
                self._prune_large(target)
                self.sweep(target)
            except HubError as error:
                if error.status == 0 or error.code in ("quota", "stale_generation"):
                    raise
                log.warning("%s: what no state needs any more stays in the account: %s", app, error)
            except SnapshotAborted as error:
                log.warning("%s: what no state needs any more stays in the account: %s", app, error)
            for opened in (self.versions_root / app).glob(".*"):
                if opened.is_dir() and opened.name != f".{self._offered(app)}" and opened.stat().st_ctime < time.time() - 7 * 86400:
                    remove_tree(opened)         # unpacked again when it is asked for

    # -- the folder and the account as states (appstate.py)
    def now(self) -> int:
        """Seconds, by the Hub's clock when this device has measured it and its own agrees within a day; else by its own."""
        return int(self.use_log.now() / 1000) if self._clocks_agree() else int(time.time())        # type: ignore[operator]

    def _clocks_agree(self) -> bool:
        at = self.use_log.now()
        return at is not None and abs(at / 1000 - time.time()) < 86400

    def _aged(self) -> bool:
        """Whether anything may go by its age now: both clocks agree, and did on an earlier day, too (every sync looks). One
        jump of the Hub's clock or of this device's is never enough."""
        if not self._clocks_agree():
            return False
        today, days = self.now() // 86400, self.local.get("aged:app_data", [])
        days = [day for day in days if day <= today]
        if today not in days:
            days = [*days, today][-7:]
            self.local.put("aged:app_data", days)
        return len(days) > 1

    def last_use(self, app: str) -> dict | None:
        """The last time a person used the app here since this device's state was last the account's."""
        if self.use_log.count(app) == (self.info(app).get("use_synced") or 0):
            return None
        use = self.use_log.last(app)
        return use.record() if use else None

    @staticmethod
    def _latest(own: dict | None, common: dict | None) -> dict | None:
        """The last use in a state made here from the common one, which may hold a later one: two devices' changes were
        combined. Where the order can't be told, the use on this device came after what it had."""
        return common if own is None or later(_use(own), _use(common)) == -1 else own

    def _seen(self, target: Target) -> dict:
        """What look() read last: {path: [inode, size, time, mode], entry, content}."""
        try:
            return json.loads(self._manifest_path(target).with_suffix(".seen").read_text())
        except (OSError, ValueError):
            return {}

    def look(self, target: Target, base: dict | None) -> dict:
        """The app's folder as a manifest without pieces: what it holds, by digest, and what is left out and why."""
        folder, cache_path, seen = target.folder, self._manifest_path(target).with_suffix(".seen"), self._seen(target)
        account, left, beside = view(base, self.arch), {}, []
        here = dict(walk(folder, self.patterns_for(target), left, beside))
        left.update({rel: "device" for rel in device_files(folder, here, self.device_globs(target.app))})
        stay, others = self.left_out(target, account), apart(self.local, target.app)
        for rel, why in left.items():
            if why == "large":
                here[rel] = os.lstat(folder / rel)
        # Where another device put something else under the same name, that never arrived: both stay where they are.
        unseen = {unit for unit in self.info(target.app).get("unseen") or () if unit in {unit_of(rel) for rel in account}}
        large = {unit_of(rel) for rel, why in left.items() if why == "large" and rel not in others} - unseen
        regular = {rel: info for rel, info in here.items() if stat.S_ISREG(info.st_mode) and (rel not in stay or unit_of(rel) in large)}
        moved = self.info(target.app).get("folder") not in (None, _inode(folder))
        files: dict[str, dict] = {}
        reasons: dict[str, str] = {}
        for rel in stay:
            if rel in account and unit_of(rel) not in large and (account[rel]["t"] != "l" or safe_link(rel, account[rel]["to"])):
                files[rel] = dict(account[rel])             # as the account has it; a file too large here is as it is here, with its -wal or without
            if left.get(rel) != "large" and (rel in account or left.get(rel) in ("unreadable", "device")):
                reasons[rel] = {"unreadable": UNREADABLE, "device": DEVICE}.get(left.get(rel, ""), EXCLUDED)
        reasons.update({rel: DEVICE for rel in _device_names(account, self.device_globs(target.app)) if rel in stay})
        reasons.update({rel: UNREADABLE for rel, why in left.items() if why == "unreadable"})
        for rel, entry in account.items():
            if entry.get("large") and rel not in here and rel not in stay and (entry["large"] != self.device or moved):
                files[rel] = dict(entry)                    # it is on another device only: nobody deleted it
        never = {rel for rel in self.info(target.app).get("never") or () if rel in account and rel not in here}
        for rel in never - set(files):
            files[rel], reasons[rel] = dict(account[rel]), EXCLUDED     # it didn't sync here before, so nobody deleted it here
        # What nobody can read now may have landed here, and be deleted once it can be read again.
        never |= {rel for rel in stay if rel in files and rel not in here and not covered(rel, {name for name, why in left.items() if why == "unreadable"})}
        if sorted(never) != (self.info(target.app).get("never") or []):
            self.set_info(target.app, never=sorted(never))
        for rel, info in here.items():
            if rel in stay and rel not in regular:
                continue
            if stat.S_ISDIR(info.st_mode):
                files[rel] = {"t": "d", "m": stat.S_IMODE(info.st_mode)}
            elif stat.S_ISLNK(info.st_mode):
                files[rel] = {"t": "l", "to": os.readlink(folder / rel)}
        databases = database_files(folder, regular)
        keys = {rel: [info.st_ino, *_stat_key(info)] for rel, info in regular.items()}
        now_seen: dict[str, list] = {}
        root = open_folder(folder) if regular else None
        try:
            for rel, info in sorted(regular.items()):
                was = seen.get(rel)
                if was and was[0] == keys[rel]:
                    entry = dict(was[1])
                else:
                    entry = {"t": "f", "s": info.st_size, "mt": info.st_mtime_ns, "m": stat.S_IMODE(info.st_mode)}
                    digest = hashlib.sha256()
                    with os.fdopen(open_verified(root, rel, info), "rb") as stream:     # type: ignore[arg-type]
                        if maybe_binary(rel, info.st_mode) and elf_arch(os.pread(stream.fileno(), 20, 0)):
                            entry["arch"] = self.arch
                        while block := stream.read(BLOCK):
                            if rel in SETTINGS_KEYFILES:
                                block = strip_window_state((block + stream.read()).decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape")
                                if len(block) != info.st_size:
                                    entry["s"], entry["ds"] = len(block), info.st_size
                            digest.update(block)
                    entry["h"] = digest.hexdigest()
                if unit_of(rel) in large:
                    entry["large"] = self.device
                files[rel] = entry
                now_seen[rel] = [keys[rel], entry, None]
        finally:
            if root is not None:
                os.close(root)
        for rel in databases & set(regular):
            files[rel]["k"] = "db"
            if unit_of(rel) != rel and unit_of(rel) in regular:
                continue
            members = [rel, *(rel + suffix for suffix in SQLITE_SUFFIXES if rel + suffix in regular)]
            key, was = [keys[member] for member in members], seen.get(rel)
            if was and was[2] and was[2][0] == key:
                content = was[2][1]
            elif any(files[member].get("large") for member in members):
                content = None                              # too large to copy: by its bytes
            else:
                content = database_digest(folder, rel, members, self.root / f".db-{secrets.token_hex(4)}")
            content = content or hashlib.sha256("+".join(files[m]["h"] for m in members if not m.endswith("-shm")).encode()).hexdigest()
            files[rel]["c"] = content
            now_seen[rel][2] = [key, content]
        if now_seen != seen:
            temporary = cache_path.with_suffix(".seen-tmp")
            temporary.write_text(json.dumps(now_seen))
            temporary.chmod(0o600)
            temporary.replace(cache_path)
        arch_files = {arch: dict(rows) for arch, rows in ((base or {}).get("arch_files") or {}).items() if arch != self.arch}
        if own := {rel: entry for rel, entry in files.items() if entry.get("arch") == self.arch}:
            arch_files[self.arch] = own
        out = {"v": 3, "app": target.app, "owner": target.owner, "device": self.device, "files": files, "arch_files": arch_files,
               "left_out": reasons, "used": self._latest(self.last_use(target.app), (base or {}).get("used")),
               "dconf": {path: dconf_state(path) for path in (dconf_paths(target.app) if target.kind == "flatpak" else [])}}
        out["emptied"] = "unreadable" not in left.values() and self._emptied(target, base, here, [*beside, *left])
        out["state"] = state_of(out, None).id
        if (closed := next((rel for rel, why in sorted(left.items()) if why == "unreadable"), None)) != self.info(target.app).get("unreadable"):
            self.set_info(target.app, unreadable=closed)
        return out

    def _emptied(self, target: Target, base: dict | None, here: dict, beside: list[str]) -> bool:
        """Whether the person deleted the app's last files in the app: this is the folder synced last, the app ran since,
        and what never synced is all still there. Emptied any other way it is no change, also after the app ran in it."""
        app, info, inode = target.app, self.info(target.app), _inode(target.folder)
        if any(not stat.S_ISDIR(entry.st_mode) for entry in here.values()):
            values = {"beside": sorted(beside)[:200], "emptied": None, "wiped": None}
            if any(info.get(key) != value for key, value in values.items()):
                self.set_info(app, **values)
            return False
        if not inode or not any(entry["t"] != "d" for entry in view(base, self.arch).values()):
            return bool((base or {}).get("emptied")) and info.get("folder") == inode
        if info.get("emptied") == inode:
            return True
        opened, wiped = float(self.local.get(f"opened:{app}", 0) or 0), info.get("wiped")
        ran = opened >= float(info.get("last_synced") or 0) and bool(opened) or self.use_log.count(app) != (info.get("use_synced") or 0)
        if inode == info.get("folder") and not set(info.get("beside") or ()) - set(beside) and ran and (
                not wiped or opened <= wiped + QUIET_SECONDS * 2):       # the watcher may tell of the close a moment later
            self.set_info(app, emptied=inode, wiped=None)
            return True
        if not wiped:
            self.set_info(app, wiped=time.time())
        return False

    def _decide(self, target: Target, base: dict | None, look: dict, remote: dict | None) -> Decision:
        known: dict[str, str] = {}
        own = {path.name for path in self._large_place(target).glob("*")}
        for manifest in (base, look, remote):
            rows = view(manifest, self.arch)
            known.update({_bytes_key(rows, rel): entry["c"] for rel, entry in rows.items() if entry.get("c")})
        before, ours = (state_of(manifest, self.arch, here=self.device, known=known, own=own) for manifest in (base, look))
        theirs = state_of(remote, self.arch, known=known, own=own)      # also its own large file may be gone here: it can't come back from the account
        return decide(before, ours, theirs or State(""), app_open=False)

    def _fresh(self, target: Target, base: dict, look: dict) -> bool:
        """Another folder than was synced last, and nothing in it is from then (a reinstall): nobody deleted what it lacks."""
        if self.info(target.app).get("folder") in (None, _inode(target.folder)):
            return False
        mine, files = state_of(look, self.arch).files, state_of(base, self.arch).files      # type: ignore[union-attr]
        return not any(not entry.kind == "settings" and rel in mine and mine[rel].digest == entry.digest for rel, entry in files.items())

    # -- other versions: whole states in the account, found there by every device
    def _keep_state(self, target: Target, manifest: dict, *, winner: str, notice: bool = True, label: str | None = None,
                    picked: bool = False) -> None:
        """Keep a state whole before another takes its place. Nothing else has happened yet: stopped here, it is kept twice
        under one name at most."""
        state = manifest.get("state") or state_of(manifest, None).id          # type: ignore[union-attr]
        if self.engine.get(target.zone, f"version:{state}")[1] and self._readable(target, state):
            return
        if label and label != target.zone:
            manifest = self._carried(target, {**manifest, "state": state}, label)
        record = {"state": state, "snapshot": manifest["_snapshot"], "manifest": manifest["_blobs"], "device": manifest.get("device", ""),
                  "device_name": manifest.get("_device_name") or (self.device_name if manifest.get("device") == self.device else ""),
                  "time": ((manifest.get("used") or {}).get("at") or 0) // 1000 or manifest.get("created") or self.now(), "kept": self.now(), "size": travels(manifest), "winner": winner,
                  "seen": None if notice else self.now(), "picked": picked}
        if not travels(manifest) and not any(entry["t"] != "d" for entry in view(manifest, self.arch).values()):
            return                          # nothing in it
        ok, current = self.engine.save(target.zone, f"version:{state}", record)
        if not ok and not current:
            raise SnapshotAborted("the state that would be replaced couldn't be kept")
        self.changed(target.app)

    def _readable(self, target: Target, state: str) -> bool:
        """Whether every piece of a kept version is in the account: one that was kept while a sweep ran may lack some."""
        record, zone = self.engine.get(target.zone, f"version:{state}")[1], self.engine.zone(target.zone)["zone"]      # type: ignore[index]
        own = [blob for blob, _generation in (record or {}).get("manifest") or []]                                     # type: ignore[union-attr]
        if not own or self.engine.missing(zone, own):
            return False
        return not self.engine.missing(zone, sorted(pieces(json.loads(b"".join(self.engine.get_blob(zone, blob) for blob in own)))))

    def _carried(self, target: Target, manifest: dict, label: str) -> dict:
        """A state of the old place, piece by piece in the new one."""
        source, zone = (self.engine.zone(name, create=name == target.zone)["zone"] for name in (label, target.zone))     # type: ignore[index]
        uploads, moved = Uploads(self.engine, zone, self.root / f".spool-{secrets.token_hex(4)}"), {}
        manifest = json.loads(json.dumps({key: value for key, value in manifest.items() if key != "_blobs"}))
        try:
            for rows in (manifest["files"], *manifest["arch_files"].values()):
                for entry in rows.values():
                    for part in [*(entry.get("p") or []), *(entry.get("pad") or [])]:
                        if part[0] not in moved:
                            data = self.engine.get_blob(source, part[0])
                            moved[part[0]] = uploads.add(data, crypto.padme(len(data)))
                        part[:2] = moved[part[0]]
            name = manifest.get("_device_name")
            out = self.store_manifest(zone, manifest, None, uploads)
            uploads.send()
            return {**out, "_device_name": name}
        finally:
            uploads.close()

    def _versions(self, target: Target) -> dict[str, dict]:
        head = self.engine.get(target.zone, "head")[1] or {}
        return {name[8:]: value for name, (_v, value, _w) in self.engine.all(target.zone).items()
                if name.startswith("version:") and isinstance(value, dict) and name[8:] != head.get("state")}

    def _target(self, app) -> Target:
        found = app if isinstance(app, Target) else targets(self.device).get(app)
        if found is None:
            raise SyncStateError("unknown_app", "That app isn't on this device.")
        return found

    @contextlib.contextmanager
    def _asked(self, target: Target):
        """Something the person asked for: what stops it in words and with a code (SyncStateError)."""
        name = target.name or target.app
        try:
            yield
        except SnapshotAborted as error:
            if not self.still_quiet(target.app):
                raise SyncStateError("app_running", f"Close {name} first.") from None
            raise SyncStateError("failed", str(error)) from None
        except HubError as error:
            if error.code != "quota":
                raise
            raise SyncStateError("no_room", "There is no room in your account.") from None
        except OSError as error:
            if error.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise
            raise SyncStateError("no_room", "There is no room on this device.") from None

    def versions(self, app) -> list[dict]:
        """[{id, device, time, size, seen, until}], newest first. ``until``: when it goes by itself (s), VERSION_DAYS after its
        notice was seen; None: not while nobody has seen it, and the newest one kept of each device never does."""
        rows = self._versions(self._target(app))
        newest: dict[str, tuple[int, str]] = {}
        for state, row in rows.items():
            newest[row.get("device", "")] = max(newest.get(row.get("device", ""), (0, "")), (row.get("kept", 0), state))
        return sorted(({"id": state, "device": row.get("device_name") or row.get("device", ""), "time": row.get("time", 0),
                        "size": row.get("size", 0), "seen": bool(row.get("seen")),
                        "until": row["seen"] + VERSION_DAYS * 86400 if row.get("seen") and newest[row.get("device", "")][1] != state else None}
                       for state, row in rows.items()), key=lambda row: -row["time"])

    def _version(self, target: Target, state: str) -> dict:
        record = self._versions(target).get(state)
        if record is None:
            raise SyncStateError("no_version", "That version isn't kept any more.")
        return self.remote_manifest(target, {**record, "owner": target.owner})

    def use_version(self, app, state: str) -> list[str]:
        """Make another version the common one; the present one is kept. The app is closed. Sent with the next sync."""
        target = self._target(app)
        if not self.still_quiet(target.app):
            raise SyncStateError("app_running", f"Close {target.name or target.app} first.")
        if not re.fullmatch(r"[0-9a-f]{32}", state):
            return self.use_copy(target, state)
        with self._asked(target):
            for _attempt in range(3):
                used = self._use_version(target, state)
                if used is not None:
                    return used
            raise SnapshotAborted("The account is busy. Try again in a moment.")

    def _use_version(self, target: Target, state: str) -> list[str] | None:
        manifest = self._version(target, state)
        self._recover(target)
        self._settle(target)
        at, head = self.engine.get(target.zone, "head")
        if self._sweeping(head):                                    # type: ignore[arg-type]
            return None
        account = self.remote_manifest(target, head)                # type: ignore[arg-type]
        look = self.look(target, self.base_manifest(target))
        if self._decide(target, None, look, manifest).act is Act.HOLD:
            raise SyncStateError("large_database", "A large database of this version is only on another device.")
        if look["state"] and look["state"] != account.get("state"):
            _snapshot, mine = self.snapshot(target, None, self.base_manifest(target), look=look, now=account)
            self._keep_state(target, mine, winner=self.device_name, notice=False, picked=True)
        self._keep_state(target, {**account, "_blobs": head["manifest"], "_device_name": head.get("device_name")},     # type: ignore[index]
                         winner=self.device_name, notice=False, picked=True)
        if not self._steady(target, at):
            return None
        self.apply(target, manifest, sent=look, account=account)
        self.use_log.seen(target.app, front=True, input=True)       # the person chose it here, now
        if manifest.get("emptied"):
            self.set_info(target.app, emptied=_inode(target.folder))
        self.changed(target.app)
        return sorted(manifest["files"])

    def delete_version(self, app, state: str) -> None:
        """The person doesn't want it any more: its room in the account is free again."""
        target = self._target(app)
        if not re.fullmatch(r"[0-9a-f]{32}", state):
            if any(row["label"] == state for row in self.kept_versions(target.app)):
                remove_tree(self.versions_root / target.app / state)
                self.changed(target.app)
                return
            raise SyncStateError("no_version", "That version isn't kept any more.")
        if state not in self._versions(target):
            raise SyncStateError("no_version", "That version isn't kept any more.")
        with self._asked(target):
            if state == self._offered(target.app):
                self.local.delete(f"offered:{target.app}")
            self._forget_version(target, state)
            try:
                self._prune_large(target)
                self.sweep(target, force=True)
            except (HubError, SnapshotAborted) as error:
                log.info("%s: its room is freed later: %s", target.app, error)      # prune_versions, once a day

    def _forget_version(self, target: Target, state: str) -> None:
        self.engine.save(target.zone, f"version:{state}", None)
        self.local.delete(f"swept:{target.app}")
        opened = self.versions_root / target.app / f".{state}"
        if opened.is_dir():
            os.chmod(opened, 0o700)
            remove_tree(opened)
        self.changed(target.app)

    # -- pieces no state needs any more
    def _sweeping(self, head: dict | None) -> bool:
        """Another device deletes pieces of this zone now: nothing is uploaded here until it says it is done, since a piece
        that is there now may be gone when the state that names it is. One that never says so counts for SWEEP_LEASE."""
        sweep = (head or {}).get("sweep")
        if not isinstance(sweep, dict) or sweep.get("device") == self.device:
            return False
        now = self.use_log.now()
        if now is None or type(sweep.get("at")) is not int:
            return True
        return -AHEAD * 1000 < now - sweep["at"] < SWEEP_LEASE * 1000       # ahead of now: no time, and never an end

    def _steady(self, target: Target, at: int, state: str = "") -> bool:
        """Whether the account's state is still the one seen before ``state`` was kept: no sweep began since, so every piece
        of it is there and stays. Otherwise it is kept once more, and one that lacks pieces goes."""
        self.engine.fetch(target.zone)
        if self.engine.get(target.zone, "head")[0] == at:
            return True
        if state and self.engine.get(target.zone, f"version:{state}")[1] and not self._sweeping(self.engine.get(target.zone, "head")[1]) \
                and not self._readable(target, state):
            self.engine.save(target.zone, f"version:{state}", None)
        return False

    def _needed(self, target: Target) -> set[str]:
        """The pieces of every state in the account, the manifests' own included."""
        return {blob for own, manifest in self._states(target) for blob in (*own, *pieces(manifest))}

    def _large_named(self, target: Target) -> set[str]:
        return {entry["h"] for _own, manifest in self._states(target) for rows in (manifest["files"], *manifest["arch_files"].values())
                for entry in rows.values() if entry.get("large")}

    def _states(self, target: Target):
        """(its own pieces, the manifest) of every state in the account."""
        for name, (_version, record, _writer) in self.engine.all(target.zone).items():
            if not isinstance(record, dict) or not (name == "head" or name.startswith("version:")):
                continue
            own = [blob for blob, _generation in record["manifest"]]
            try:
                manifest = json.loads(b"".join(self.engine.get_blob(self.engine.zone(target.zone)["zone"], blob) for blob in own))      # type: ignore[index]
            except HubError as error:
                if error.status != 404 or name == "head":
                    raise
                continue                # stopped while it was kept, during a sweep: what it was is still where it came from
            yield own, manifest

    def sweep(self, target: Target, force: bool = False) -> int:
        """Delete the pieces no state in the account names. Returns how many.

        Another device may be sending at the same time: it was told a piece is there, and names it a moment later. So the
        head is written again first, saying that a sweep runs. Who is in the middle of sending can't publish any more (its
        head is an older one), who keeps a version looks at the head after it (_steady), and who comes now waits
        (_sweeping). What is needed is read after that. A sweep that isn't ended counts for SWEEP_LEASE, and no sweep
        deletes for longer than SWEEP_SECONDS."""
        info = self.engine.zone(target.zone, create=False) if target.syncs else None
        if info is None:
            return 0
        head = self.engine.get(target.zone, "head")[1]
        if not head or self._sweeping(head) or not force and not head.get("sweep") and self.local.get(f"swept:{target.app}") == head.get("snapshot"):
            return 0
        self.engine.fetch(target.zone)
        head, zone = self.engine.get(target.zone, "head")[1] or {}, info["zone"]
        plain = {key: value for key, value in head.items() if key != "sweep"}
        if not head or self._sweeping(head) or self.use_log.now() is None:
            return 0
        if not {row["id"] for row in self.engine.list_blobs(zone)} - self._needed(target):
            if plain != head:
                self.engine.save(target.zone, "head", plain)
            self.local.put(f"swept:{target.app}", head["snapshot"])
            return 0
        started, count = boottime(), 0
        if not self.engine.save(target.zone, "head", {**plain, "sweep": {"device": self.device, "at": self.use_log.now()}})[0]:
            return 0
        try:
            self.engine.fetch(target.zone)
            needed = self._needed(target)
            extra = sorted({row["id"] for row in self.engine.list_blobs(zone)} - needed)
            for start in range(0, len(extra), 500):
                if boottime() - started > SWEEP_SECONDS * 1000:
                    break
                self.engine.delete_blobs(zone, extra[start:start + 500])
                count += len(extra[start:start + 500])
        finally:
            self.engine.save(target.zone, "head", plain)
        if count == len(extra):
            self.local.put(f"swept:{target.app}", head["snapshot"])
        log.info("%s: %d pieces no state needs any more are gone from the account", target.app, count)
        return count

    def open_version(self, app, state: str) -> Path:
        """The version's files in a folder of their own, whole and read-only, with the times they had."""
        target = self._target(app)
        if not re.fullmatch(r"[0-9a-f]{32}", state):
            raise SyncStateError("no_version", "That version isn't kept any more.")
        place = self.versions_root / target.app / f".{state}"
        if place.is_dir():
            return place
        with self._asked(target):
            manifest = self._version(target, state)
            staging, cache = place.with_name(f".{state}-{secrets.token_hex(4)}"), {}
            staging.mkdir(mode=0o700, parents=True)
            try:
                for rel, entry in sorted(view(manifest, self.arch).items()):
                    path = staging / rel
                    (path if entry["t"] == "d" else path.parent).mkdir(mode=0o700, parents=True, exist_ok=True)
                    if entry["t"] == "l":
                        path.symlink_to(entry["to"])
                    elif entry.get("large") and (kept := self._large_place(target) / entry["h"]).is_file():
                        os.link(kept, path)             # on this device; _tidy_large ends it when the app writes in it again
                    elif entry["t"] == "f" and not entry.get("large"):
                        self._assemble(self.engine.zone(target.zone)["zone"], entry, path, cache)      # type: ignore[index]
                        os.utime(path, ns=(entry["mt"], entry["mt"]))
                        path.chmod(0o500 if entry["m"] & 0o100 else 0o400)
                staging.rename(place)
            except BaseException:
                remove_tree(staging)
                raise
        for root, _dirs, _files in os.walk(place, topdown=False):
            os.chmod(root, 0o500)
        return place

    def seen(self, app, state: str) -> None:
        """The person saw the notice: from now on the version goes after VERSION_DAYS."""
        target = self._target(app)
        records = self._versions(target)
        if state.startswith("both-"):
            self.engine.save(target.zone, f"said:{state}", {"at": self.now()})
            states = [row["state"] for row in records.values() if row.get("device") == self.device and not row.get("seen")]
        else:
            states = [state] if state in records and not records[state].get("seen") else []
        for one in states:
            self.engine.save(target.zone, f"version:{one}", {**records[one], "seen": self.now()})
        if states or state.startswith("both-"):
            self.changed(target.app)

    # -- what Luma's own pages show
    def _devices(self) -> dict[str, dict]:
        """Every device of the account, also one that was removed: {id: {device, name, class, last_seen (s)}}."""
        return {row["device"]: {"device": row["device"], "name": row.get("name", ""), "class": row.get("class", "computer"),
                                "last_seen": (row.get("last_seen_at") or 0) // 1000 or None}
                for row in (self.account_state() or {}).get("devices") or []}

    def _elsewhere(self, target: Target) -> list[dict]:
        """The large files of the state in use here that are on another device only: [{path, size, device}]."""
        if self.info(target.app).get("owner") != target.owner or not self.info(target.app).get("base"):
            return []
        return [{"path": rel, "size": entry["s"], "device": entry["large"]} for rel, entry in sorted(view(self.base_manifest(target), self.arch).items())
                if entry.get("large") and entry["large"] != self.device and unit_of(rel) == rel and not (target.folder / rel).is_file()]

    def only_elsewhere(self, app) -> list[tuple[str, str]]:
        """For the app (LeftOut): its files that are on another device only, with that device's name."""
        names = self._devices()
        return [(row["path"], (names.get(row["device"]) or {}).get("name", "")) for row in self._elsewhere(self._target(app))]

    def devices(self) -> list[dict]:
        """The devices that have what no other has and weren't seen for GONE_DAYS: [{device, name, class, last_seen,
        apps: [{app, name}]}]. Large files stay on their device; changes are there until they are sent (``unsent:``)."""
        known, out, now = self._devices(), {}, self.now()
        for app, target in sorted(targets(self.device).items()):
            if not target.syncs:
                continue
            records = self.engine.all(target.zone)
            only = {row["device"] for row in self._elsewhere(target)} | {name[7:] for name, row in records.items() if name.startswith("unsent:") and row[1]}
            for device in only - {self.device}:
                row = known.get(device)
                gone = (records.get(f"gone:{device}") or (0, None, ""))[1]
                if row is None or now - (row["last_seen"] or 0) < GONE_DAYS * 86400 or gone and gone["at"] >= (row["last_seen"] or 0):
                    continue
                out.setdefault(device, {**row, "apps": []})["apps"].append({"app": app, "name": target.name or app})
        return sorted(out.values(), key=lambda row: row["last_seen"] or 0)

    def remove_device(self, device: str) -> None:
        """Take a device off the list of devices(). It stays in the account, and is listed again if it comes back and goes."""
        row = next((row for row in self.devices() if row["device"] == device), None)
        if row is None:
            raise SyncStateError("unknown_device", "That device isn't in the list.")
        for app in row["apps"]:
            self.engine.save(targets(self.device)[app["app"]].zone, f"gone:{device}", {"at": self.now()})
            self.changed(app["app"])

    def _notice(self, target: Target, versions: dict[str, dict]) -> dict | None:
        """What to tell when the app is opened here: this device's state was replaced, or it keeps going back and forth."""
        mine = sorted((row for row in versions.values() if row.get("device") == self.device and not row.get("seen")), key=lambda row: -row["kept"])
        if not mine:
            return None
        lately = [row for row in versions.values() if not row.get("picked") and self.now() - row["kept"] < FLIP_DAYS * 86400]
        pair = {row["device"]: row.get("device_name", "") for row in lately}
        if len(lately) >= FLIPS and len(pair) > 1:
            both = "both-" + hashlib.sha256(" ".join(sorted(pair)).encode()).hexdigest()[:16]
            if not self.engine.get(target.zone, f"said:{both}")[1]:
                return {"kind": "both-open", "id": both, "devices": sorted(pair.values())}
        return {"kind": "replaced", "id": mine[0]["state"], "device": mine[0]["winner"], "time": mine[0]["time"]}

    def _words(self, target: Target, info: dict) -> tuple[str, str, dict]:
        """(status, reason, detail) as data/org.projectluma.ConnectSync1.AppData.xml names them."""
        state, reason, detail = info.get("state", "waiting"), info.get("reason") or "", dict(info.get("detail") or {})
        if denied(target.app):
            return "off", "syncs-itself", {}
        if not self.enabled(target.app):
            return "off", "off", {}
        if state == "local_only":
            return "held", "other-source", {}
        if state == "restoring":
            return "syncing", "", {}
        if state == "waiting_update":
            return "waiting", "app-update", detail
        if info.get("unreadable"):
            return "problem", "unreadable", {"path": info["unreadable"]}
        if state == "held":
            return {"no-room": "problem", "no-room-here": "problem", "unreadable": "problem", "large-database": "held"}.get(reason, "waiting"), reason, detail
        if state == "waiting":
            return "problem" if reason in ("missing-folder", "clock") else "waiting", reason, detail
        if large := self._elsewhere(target):
            names = self._devices()
            devices = sorted({(names.get(row["device"]) or {}).get("name", "") for row in large})
            return "held", "large-files", {"device": devices[0], "devices": devices, "count": len(large), "size": sum(row["size"] for row in large)}
        return "synced", "", {}

    def overview(self) -> list[dict]:
        """[{app, name, status, reason, since, detail, versions, until, notice}] of the apps on this device. ``until``: when the
        next version goes by itself, or None."""
        out = []
        for app, target in sorted(targets(self.device).items()):
            info = self.info(app)
            versions = self._versions(target) if target.syncs else {}
            status, reason, detail = self._words(target, info)
            out.append({"app": app, "name": target.name or app, "status": status, "reason": reason, "since": info.get("last_synced") or None,
                        "detail": detail, "versions": len(versions), "notice": self._notice(target, versions),
                        "until": min((row["until"] for row in self.versions(target) if row["until"]), default=None) if versions else None})
        return out

    # -- for apps that merge by themselves
    def other_state(self, app) -> dict | None:
        """The newest other version the app hasn't merged yet: {id, device, time}. The same one until merged(), whatever comes
        or is tidied away meanwhile: the app may be in the middle of it. Only a person's Delete here ends it early."""
        target = self._target(app)
        key, zone = f"offered:{target.app}", self.engine.zone_id(target.zone)
        given = self.local.get(key)
        if given and given["zone"] == zone and ((self.versions_root / target.app / f".{given['row']['id']}").is_dir() or
                                                given["row"]["id"] in self._versions(target)):
            return given["row"]
        done = self.local.get(f"merged:{target.app}", [])
        row = next(({name: row[name] for name in ("id", "device", "time")} for row in self.versions(target) if row["id"] not in done), None)
        if row:
            try:
                self.open_version(target, row["id"])    # whole on this device before it is promised
            except HubError as error:
                log.info("%s: the other state can't be read now: %s", target.app, error)
                return None
            self.local.put(key, {"zone": zone, "row": row})
        return row

    def merged(self, app, state: str) -> None:
        """The app's own folder holds both now. The version stays."""
        target = self._target(app)
        done = [known for known in self.local.get(f"merged:{target.app}", []) if known != state]
        self.local.put(f"merged:{target.app}", [*done, state][-200:])
        self.local.delete(f"offered:{target.app}")

    def _offered(self, app: str) -> str:
        return ((self.local.get(f"offered:{app}") or {}).get("row") or {}).get("id", "")

    # -- one app, start to finish
    def _move(self, target: Target) -> None:
        """The first time after the update: what this device last had in common with the old place is where it goes on."""
        info = self.info(target.app)
        if info.get("v") == 3:
            return
        base, old, values = info.get("base"), self._manifest_path(target, old=True), {"v": 3}
        if base and info.get("owner") == target.owner and old.is_file():
            self._manifest_path(target).write_bytes(old.read_bytes())
            self._manifest_path(target).chmod(0o600)
            values.update(base=f"old:{base}", old=base)
        self.set_info(target.app, **values)

    def _failed(self, target: Target, text: str = "", reason: str = "failed") -> None:
        """This pass came to no result, and the row says so: never "synced" from the pass before. The next one tries again."""
        with contextlib.suppress(OSError, sqlite3.Error):       # the disk may be full
            self.set_info(target.app, failed=int(time.time()))
            self._state(target.app, "waiting", reason=reason, detail={"text": text[:200]} if text else {})

    def _offline(self, target: Target) -> None:
        """The Hub can't be reached: what changed here since the last pass waits, and the row says so."""
        info = self.info(target.app)
        if info.get("state") != "synced":
            return
        with contextlib.suppress(OSError, sqlite3.Error):
            base = self.base_manifest(target) if info.get("base") and info.get("owner") == target.owner else None
            if self.local_changed(target, base):
                self._state(target.app, "waiting", reason="offline", detail={})

    def offline(self) -> None:
        """A cycle that didn't get as far as the apps, because the Hub can't be reached."""
        for app, target in targets(self.device).items():
            if target.syncs and self.enabled(app):
                self._offline(target)

    def _hold(self, target: Target, reason: str, state: str = "held", **detail) -> str:
        log.info("%s: nothing is changed this time (%s)", target.app, reason)
        return self._state(target.app, state, reason=reason, detail=detail)

    def sync_app(self, target: Target, *, quiet: bool, version_date: int = 0, version: str = "", progress=None) -> str:
        """Bring one app's folder and the account's state together: whole, combined or not at all. ``quiet``: closed long
        enough to touch. Returns the app's state: off | local_only | waiting | waiting_update | held | synced."""
        for again in (True, False):
            try:
                return self._sync_app(target, quiet, version_date, version)
            except NoRoomHere as error:
                return self._hold(target, "no-room-here", needed=error.args[0], free=error.args[1])
            except HubError as error:
                if error.status == 404 and error.code == "blob_unknown":
                    raise SnapshotAborted("the account's state was replaced while it was read") from None
                if error.code != "quota":
                    if error.code == "offline":
                        self._offline(target)
                    else:
                        self._failed(target, reason="clock" if error.code == "clock" else "failed")
                    raise
            except SnapshotAborted:
                self._failed(target)
                raise
            except (OSError, sqlite3.Error) as error:
                self._failed(target, str(error))
                raise
            at = self.info(target.app).get("swept_full") or 0
            if not again or self.now() - at < 86400:
                break
            self.set_info(target.app, swept_full=self.now())        # once a day: what it frees may be enough
            if not self.sweep(target, force=True):
                break
        usage = (self.account_state() or {}).get("usage") or {}
        free = {"free": max(0, usage["quota_bytes"] - usage["bytes"])} if {"quota_bytes", "bytes"} <= set(usage) else {}
        return self._hold(target, "no-room", needed=folder_bytes(target.folder, self.patterns_for(target)), **free)

    def _unsent(self, target: Target, unsent: bool) -> None:
        """Tell the account that this device has changes nobody else has, once they are there for an hour (an app left open):
        if it never comes back, the others can say so (devices())."""
        info, name = self.info(target.app), f"unsent:{self.device}"
        told = bool(self.engine.get(target.zone, name)[1])
        if not unsent:
            if info.get("unsent"):
                self.set_info(target.app, unsent=None)
            if told:
                self.engine.save(target.zone, name, None)
        elif not info.get("unsent"):
            self.set_info(target.app, unsent=self.now())
        elif not told and self.now() - info["unsent"] >= 3600 and self.engine.zone(target.zone, create=False) is not None:
            self.engine.save(target.zone, name, {"at": self.now()})

    def _sync_app(self, target: Target, quiet: bool, version_date: int, version: str) -> str:
        from . import portal_secrets
        app, flatpak = target.app, target.kind == "flatpak"
        self._uses = self.use_log.count(app)        # what comes after this belongs to the next sync
        self._aged()
        if not self.enabled(app):
            return self._state(app, "off")
        if not target.syncs:
            return self._state(app, "local_only")
        try:
            os.scandir(target.folder).close()
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError:                             # not an empty folder: nothing is known of it
            return self._hold(target, "unreadable", path=".")
        self._recover(target)
        self._move(target)
        for label in (target.zone, target.old_zone):
            if self.engine.zone(label, create=False) is not None:
                try:
                    self.engine.fetch(label)
                except HubError as error:
                    if error.code != "zone_unknown" or label == target.zone:
                        raise
                    self.engine.local.forget_zone(self.engine.zone_id(label))       # another device emptied it meanwhile
                    self.engine.refresh_zones()
        rows = self.engine.all(target.zone)
        shown = hashlib.sha256(json.dumps(sorted((name, version) for name, (version, _value, _writer) in rows.items() if name != "head")).encode()).hexdigest()[:16]
        if shown != self.info(app).get("shown"):
            self.set_info(app, shown=shown)
            self.changed(app)                   # a version was kept, seen or deleted somewhere
        if quiet:
            self._settle(target)
        head = self.engine.get(target.zone, "head")[1]
        if self.use_log.waiting(app):
            self.engine.refresh_zones()             # any answer of the Hub after the use gives it its time
        self._turned_up(target)
        back = app in self.local.get("foreign:app_data", [])
        if back and quiet:
            self._note_left(target, True)
            self._adopt(target)
        info = self.info(app)
        base_id = info.get("base") if info.get("owner") == target.owner else None
        old = self.engine.get(target.old_zone, "head")[1]
        new_old = bool(old) and old["snapshot"] not in (info.get("old"), (head or {}).get("old"))
        newest = head if head and head["snapshot"] != base_id else old if new_old else None
        if not quiet:
            used = self.use_log.count(app) != (info.get("use_synced") or 0)
            self._unsent(target, used)
            return self._state(app, "waiting", reason="app-open") if newest or used or not base_id or self.local_changed(target, self.base_manifest(target)) \
                else info.get("state", "synced")
        if newest and apps.newer_build(newest, version, version_date):
            return self._state(app, "waiting_update", reason="update")
        aside = self._set_aside(target, head) if back and base_id is None else None
        if back and base_id is None and aside is None:
            return self._state(app, "local_only")
        base = self.base_manifest(target) if base_id else None
        if base and self._away(target, base):
            return self._hold(target, "missing-folder", "waiting")
        if base and self.info(app).get("empty") is not None and not any(True for _ in walk(target.folder, self.patterns_for(target))):
            base = None                         # another folder, and still empty: new here, so the account's state comes back
        if not back:
            self._note_left(target, False)
        if flatpak and not newest:
            portal_secrets.restore(self.engine, self.local, target)     # a sign-in can change without the folder changing
        if flatpak and not (back and base_id is None) and portal_secrets.changed(self.engine, self.local, target):
            portal_secrets.publish(self.engine, self.local, target)
        if back and base_id is None:            # what was here is set aside: only the account's copy counts
            if head:
                self._take(target, head, self.remote_manifest(target, head), aside, None)
            self._returned(app, back)
            return self._state(app, "synced", reason="", from_device=(head or {}).get("device_name", ""))
        for _attempt in range(6):
            info, label = self.info(app), target.zone
            at, head = self.engine.get(target.zone, "head")
            fresh_head = bool(head) and head["snapshot"] != base_id
            unseen = {unit for unit in info.get("unseen") or ()} if base else set()
            if unseen:                          # what others put where this device had a file of its own never arrived here
                unseen -= {unit_of(rel) for rel in self.left_out(target, view(base, self.arch))}
                base = without(base, unseen)    # type: ignore[arg-type]
            look = self.look(target, base)
            if base and self._fresh(target, base, look):
                base, look = None, self.look(target, None)
            remote = self.remote_manifest(target, head) if head and (fresh_head or unseen or base is None) else base if head else None
            choice, source = self._decide(target, base, look, remote), head
            if choice.act is Act.NOTHING and (not head or head["snapshot"] == base_id or choice.reason in ("same-result", "unchanged") and view(remote, self.arch)):
                if head and fresh_head:         # the same here already (also: it was sent, only the answer was lost)
                    self._adopt_state(target, head, remote, look)
                    base_id, base = head["snapshot"], self.base_manifest(target)
                    continue
                if not head and look["state"] and base is not None and str(base_id).startswith("old:"):
                    choice = Decision(Act.SEND, reason="one-side")      # the first state in the new place
            if (choice.act is Act.NOTHING or not head) and old and old["snapshot"] not in (self.info(app).get("old"), (head or {}).get("old")):
                # A device from before version 3 wrote in the old place: a side of its own.
                label, source, remote = target.old_zone, old, self.remote_manifest(target, old, target.old_zone)
                remote = {**remote, "used": {"device": old.get("device", ""), "at": None, "sure": False} if old.get("opened", True) else None, "device": old.get("device", "")}
                before = self._old_base(target)
                choice = self._decide(target, before, look, remote) if before or not head else Decision(Act.SEND, "remote", reason="unknown-order")
                if choice.act is Act.NOTHING:
                    self._note_old(target, old, remote)
                    continue
            if choice.act is Act.NOTHING:
                self._empty_old_place(target, head)
                self._unsent(target, False)
                if info.get("folder") != _inode(target.folder):
                    self.set_info(app, folder=_inode(target.folder))
                if choice.reason == "missing-folder":
                    return self._hold(target, "missing-folder", "waiting")      # nothing is here, and the account has a state
                return self._state(app, "synced", reason="", detail={})
            if choice.act is Act.HOLD:
                self._unsent(target, self.use_log.count(app) != (info.get("use_synced") or 0))
                size = sum(e["s"] for e in view(remote, self.arch).values() if e.get("large") and e.get("k") == "db") if choice.reason == "large-database" else 0
                return self._hold(target, choice.reason, device=(source or {}).get("device_name", ""), **({"size": size} if size else {}))
            if (choice.keep or choice.act is Act.SEND) and self._sweeping(head):
                return self._state(app, "waiting", reason="")       # in a moment: the next cycle
            theirs = {**remote, "_blobs": source["manifest"], "_device_name": source.get("device_name")} if remote and source else None
            if choice.keep == "remote":
                self._keep_state(target, theirs, winner=self.device_name, label=label)      # type: ignore[arg-type]
            elif choice.keep == "local":
                _snapshot, mine = self.snapshot(target, None, base, version_date, version, look, remote if label == target.zone else None)
                self._keep_state(target, mine, winner=source.get("device_name", ""),        # type: ignore[union-attr]
                                 notice=choice.reason != "nobody-used" and (choice.reason != "first-sync" or bool(look["used"])))
            if choice.keep and not self._steady(target, at, (mine if choice.keep == "local" else theirs or {}).get("state", "")):
                continue
            if choice.act is Act.SEND:
                if not choice.keep and base and head and self._replaces_older(target, base, look):
                    self._keep_state(target, {**self.remote_manifest(target, head), "_blobs": head["manifest"],
                                              "_device_name": head.get("device_name")}, winner=self.device_name, notice=False)
                if label == target.old_zone:
                    self._note_old(target, old, remote)                                     # type: ignore[arg-type]
                self.set_info(app, since_new=(head or {}).get("since") or self.now())
                snapshot, manifest = self.snapshot(target, (head or {}).get("snapshot"), {**(base or {}), **({"state": head.get("state")} if head else {})}
                                                   if base or head else None, version_date, version, look,
                                                   remote if fresh_head and label == target.zone else None)
                if self.publish(target, snapshot, manifest):
                    self._adopt_state(target, {"snapshot": snapshot}, manifest, manifest)
                    base_id, base = snapshot, self.base_manifest(target)
                    continue
            else:
                taken = remote if choice.act is Act.TAKE else self._combined(look, remote, choice)      # type: ignore[arg-type]
                account = self.remote_manifest(target, head) if head and label == target.old_zone else \
                    {**remote, "_snapshot": source["snapshot"]} if choice.act is Act.COMBINE and label == target.zone else None      # type: ignore[index,dict-item]
                if account is None and label == target.old_zone:
                    taken["_snapshot"] = f"old:{source['snapshot']}"                        # type: ignore[index]
                if label == target.old_zone and choice.act is Act.COMBINE and account is None:
                    account = {**remote, "_snapshot": f"old:{source['snapshot']}"}          # type: ignore[dict-item,index]
                self._take(target, source, taken, look, account, label)                     # type: ignore[arg-type]
                if choice.act is Act.COMBINE and not any(entry["t"] != "d" for entry in view(taken, self.arch).values()):
                    self.set_info(app, emptied=_inode(target.folder))       # each deleted what the other still had
                if label == target.old_zone:
                    self._note_old(target, old, remote)                                     # type: ignore[arg-type]
                if flatpak:
                    portal_secrets.restore(self.engine, self.local, target)
                base_id, base = self.info(app)["base"], self.base_manifest(target)
                if choice.act is Act.TAKE and label == target.zone:
                    self.set_info(app, use_synced=self._uses, old=head.get("old") or info.get("old"))     # type: ignore[union-attr]
                    self._state(app, "synced", reason="", from_device=source.get("device_name") or source.get("device"))        # type: ignore[union-attr]
        return self._state(app, "waiting")

    def _take(self, target: Target, head: dict, manifest: dict, look: dict | None, account: dict | None, label: str | None = None) -> None:
        self._set_progress(target.app, "restoring", 0.0, total=travels(manifest))
        self.apply(target, manifest, sent=look, account=account, label=label, progress=lambda value: self._set_progress(target.app, "restoring", value))
        log.info("%s: state from %s applied", target.app, head.get("device_name") or head.get("device"))

    def _adopt_state(self, target: Target, head: dict, manifest: dict, look: dict) -> None:
        """The folder holds this state already: it is what this device and the account have in common now."""
        here = view(look, self.arch)

        def as_here(rel: str, entry: dict) -> dict:
            mine = here.get(rel)
            return {**entry, **{key: mine[key] for key in ("mt", "m") if key in mine}, **({"ds": mine["ds"]} if "ds" in mine else {})} \
                if mine and mine.get("h") == entry.get("h") and entry["t"] == "f" else entry
        base = {key: value for key, value in manifest.items() if not key.startswith("_")}
        base["files"] = {rel: as_here(rel, entry) for rel, entry in manifest["files"].items()}
        self._keep_base(target, base, head["snapshot"])
        self.set_info(target.app, use_synced=self._uses, last_synced=int(time.time()), old=head.get("old") or self.info(target.app).get("old"))

    def _combined(self, look: dict, remote: dict, choice: Decision) -> dict:
        """The manifest of both sides' files. No database changed, so a database's parts come with it from where it is."""
        ours, theirs = view(look, self.arch), view(remote, self.arch)
        files = {rel: entry for rows in (theirs, ours) for rel, entry in rows.items() if entry["t"] == "d"}
        dconf = {}
        for rel, side in choice.combined.items():
            rows, manifest = (ours, look) if side == "local" else (theirs, remote)
            if rel.startswith("dconf:") and rel.endswith("/"):
                dconf[rel[6:]] = manifest["dconf"][rel[6:]]
                continue
            files.update({name: rows[name] for name in (rel, *(rel + suffix for suffix in SQLITE_SUFFIXES)) if name in rows})
        arch_files = {arch: rows for arch, rows in {**look["arch_files"], **remote["arch_files"]}.items() if arch != self.arch}
        if own := {rel: entry for rel, entry in files.items() if entry.get("arch") == self.arch}:
            arch_files[self.arch] = own
        return {**remote, "files": files, "arch_files": arch_files, "dconf": dconf, "left_out": {**remote.get("left_out", {}), **look["left_out"]}}

    def _replaces_older(self, target: Target, base: dict, look: dict) -> bool:
        """What goes out is from another folder than was synced last, or an older file takes a newer one's place (a copy put
        back): the state before is kept."""
        now = view(look, self.arch)
        return self.info(target.app).get("folder") not in (None, _inode(target.folder)) or any(
            entry["t"] == "f" and rel in now and now[rel].get("h") != entry["h"] and now[rel].get("mt", 0) < entry["mt"]
            for rel, entry in view(base, self.arch).items())

    # -- the place older versions use
    def _old_base(self, target: Target) -> dict | None:
        for path in (self._manifest_path(target, old=True),):
            with contextlib.suppress(OSError, ValueError):
                return json.loads(path.read_text())
        return None

    def _note_old(self, target: Target, old: dict, manifest: dict) -> None:
        path = self._manifest_path(target, old=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({key: value for key, value in manifest.items() if not key.startswith("_")}))
        temporary.chmod(0o600)
        temporary.replace(path)
        self.set_info(target.app, old=old["snapshot"])

    def _empty_old_place(self, target: Target, head: dict | None) -> None:
        """OLD_PLACE_DAYS after the first state in the new place, once no device of the account uses an older Luma: that one
        can't do without it (zone_unknown at every sync), and a state without its pieces would be worse."""
        since = (head or {}).get("since")
        if since and not self.older_luma() and self._aged() and self.now() - since > OLD_PLACE_DAYS * 86400 and self.engine.zone(target.old_zone, create=False) is not None:
            old = self.engine.get(target.old_zone, "head")[1]
            if not old or self.now() - int(old.get("created") or 0) > OLD_PLACE_DAYS * 86400:
                self.engine.delete_zone(target.old_zone)
                log.info("%s: the place older versions used is emptied", target.app)

    # -- after another account was signed in here (device_data.py)
    def look_back(self, kind: str, apps_here: set[str]) -> None:
        """After another account was signed in here: every app with a folder here, installed or not, is compared before
        anything of it syncs (``foreign:app_data``, ``pending:sign_ins``). An app without one made nothing meanwhile."""
        root = Path.home() / ".var/app"
        folders = {path.name for path in root.iterdir()} if root.is_dir() else set()
        inode = _inode(root) or (-1 if root.is_symlink() else 0)
        was = self.local.get(f"empty:{kind}")
        if folders and was == inode:
            folders = set()                                 # the same folder was empty then: what is in it came after
        elif not folders and inode:
            self.local.put(f"empty:{kind}", inode)          # maybe a disk that isn't there now: look again
        if kind == "app_data":
            if was is None:
                stores = Path.home() / ".local/share/luma/apps-data"
                folders |= {path.name for path in stores.iterdir()} if stores.is_dir() else set()
                folders |= {spec["id"] for spec in native_apps() if native_folder(spec).exists()} | apps_here
            folders -= {app for app in folders if self.info(app).get("base")}       # compared by an earlier look
        mark = "foreign:app_data" if kind == "app_data" else "pending:sign_ins"
        self.local.put(mark, sorted({*self.local.get(mark, []), *folders}))
        if self.local.get(f"empty:{kind}") != inode or was == inode and any(root.iterdir()):
            self.local.delete(f"return:{kind}")
            self.local.delete(f"empty:{kind}")

    def _turned_up(self, target: Target) -> None:
        """The app's folder was empty when it was compared and is another folder now: its disk is there again."""
        key = f"hollow:app_data:{target.app}"
        was = self.local.get(key)
        if was is None or not target.folder.is_dir() or _inode(target.folder) == was[1]:
            return
        if not was[1] and _inode(target.folder.parent) == was[0]:
            self.local.delete(key)          # made since, where nothing was
            return
        self.local.put("foreign:app_data", sorted({*self.local.get("foreign:app_data", []), target.app}))
        self.local.put("pending:sign_ins", sorted({*self.local.get("pending:sign_ins", []), target.app}))
        self.set_info(target.app, base=None)
        self.local.delete(key)

    def _adopt(self, target: Target) -> None:
        """A folder that is still as this account last synced it here goes on from there."""
        old = self.local.get(f"base:app:{target.app}") or {}
        base = self.base_manifest(target)
        if old.get("base") and old.get("owner") == target.owner and base is not None and not self.local_changed(target, base):
            others = {unit_of(rel) for rel in apart(self.local, target.app)} & {unit_of(rel) for rel in view(base, self.arch)}
            self.set_info(target.app, base=old["base"], v=old.get("v"), old=old.get("old"), owner=target.owner, unseen=sorted({*(old.get("unseen") or []), *others}))
            self._returned(target.app, True)

    def _note_left(self, target: Target, back: bool) -> None:
        """Whose the files are that were never sent, kept per app: ``left:app:`` as this account last had them, ``apart:app:``
        what may be another account's. Those stay on this device and aren't sent, also once they could sync.

        ``back``: another account was signed in since. A file too large to sync that isn't as it was then is marked, and what
        lies behind a link out of the folder or in an unreadable folder, which nobody can compare, is as soon as it is here.
        A mark is the file's inode, size and time. It follows the file through renames and writes in place: a file that only
        shrank still holds what the other account put there. A new file under the name (how apps save) was written by the
        account signed in and syncs. A file that is gone keeps inode 0, so the same one is known when its disk is back."""
        left: dict[str, str] = {}
        here = dict(walk(target.folder, self.patterns_for(target), left))
        if not here and not left:
            return                              # maybe a disk that isn't there now
        for rel in left:
            with contextlib.suppress(OSError):
                here[rel] = os.lstat(target.folder / rel)
        marks, was = (self.local.get(f"{name}:app:{target.app}", {}) for name in ("apart", "left"))
        inodes, synced = {mark[0] for mark in marks.values()}, manifest_state(self.base_manifest(target), self.arch)
        units = {unit_of(rel) for rel, why in left.items() if why == "large"}
        new, mine, opened = {}, dict(was), []
        for rel, info in here.items():
            state, known = [info.st_ino, info.st_size, info.st_mtime_ns], marks.get(rel, [0])
            marked = info.st_ino in inodes or state[1:] == known[1:] or rel.startswith(tuple(opened))
            if left.get(rel) in ("link", "unreadable"):
                if back or marked or known[0] and len(known) == 1:
                    new[rel] = [info.st_ino]                # what is behind it can't be seen
            elif stat.S_ISDIR(info.st_mode):
                if marked or known[0] and len(known) == 1:
                    opened.append(f"{rel}/")                # now it can: what is in it may be the other account's
            elif not stat.S_ISREG(info.st_mode) or synced.get(rel, [])[:3] == ["f", *state[1:]]:
                continue
            elif marked or back and unit_of(rel) in units and state[1:] != was.get(rel, [0])[1:]:
                new[rel] = state
            elif unit_of(rel) in units and not back:
                mine[rel] = state
        units = {unit_of(rel) for rel, mark in new.items() if len(mark) > 1}
        new.update({rel: [info.st_ino, info.st_size, info.st_mtime_ns] for rel, info in here.items()     # a -wal goes into its database
                    if unit_of(rel) in units and stat.S_ISREG(info.st_mode)})
        closed = tuple(f"{rel}/" for rel, why in left.items() if why != "large")
        new.update({rel: mark if rel.startswith(closed) else [0, *mark[1:]] for rel, mark in marks.items()
                    if rel not in new and synced.get(rel, [])[:3] != ["f", *mark[1:]] and (len(mark) > 1 or rel.startswith(closed))})
        for name, before, now in (("apart", marks, new), ("left", was, mine)):
            if now != before:
                self.local.put(f"{name}:app:{target.app}", now)

    def _set_aside(self, target: Target, head: dict | None) -> dict | None:
        """The folder was changed while another account was signed in. What isn't as this account left it is copied to the
        kept versions (Settings lists them for VERSION_DAYS), then the account's copy is applied over it. Returns what may
        go then, as it was when it was copied: left in the folder, it would be sent to this account. None while the account
        has no copy of this app: the folder stays as it is and isn't sent."""
        stay = self.left_out(target)
        here = {rel: state for rel, state in quick_state(target.folder, self.patterns_for(target)).items() if rel not in stay}
        dconf = {path: dump for path in (dconf_paths(target.app) if target.kind == "flatpak" else []) if (dump := dconf_dump(path))}
        if not here and not dconf:
            if not target.folder.is_dir() or not os.listdir(target.folder):
                # Nothing at all: maybe a disk that isn't there now. The inodes tell when it is (_turned_up).
                self.local.put(f"hollow:app_data:{target.app}", [_inode(target.folder.parent), _inode(target.folder)])
            return {}
        if not head:
            return None
        left = manifest_state(self.base_manifest(target), self.arch)
        changed = [rel for rel, state in here.items() if left.get(rel) != state]
        who = f"{self.device_name or 'this device'} (another account)"
        for rel in changed:
            source = target.folder / rel
            if source.is_file() and not source.is_symlink():
                self.keep_version(target, rel, source, who)
        if dconf:
            folder = self.versions_root / target.app
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            for number, (path, dump) in enumerate(sorted(dconf.items())):
                text = f"# dconf load {path}\n{dump}"
                if any(other.read_text() == text for other in folder.glob("* settings *.dconf")):
                    continue                # kept before an update that was stopped
                kept = folder / f"{time.strftime('%Y%m%d-%H%M%S')} settings {number}.dconf"
                kept.write_text(text)
                kept.chmod(0o600)
        log.info("%s: changed while another account was signed in here; %d files kept as a version", target.app, len(changed))
        return {"changed": changed, "files": {rel: {"t": "f", "s": state[1], "mt": state[2], "m": state[3]} if state[0] == "f" else
                          {"t": "l", "to": state[1]} if state[0] == "l" else {"t": "d", "m": state[1]} for rel, state in here.items()}}

    def _returned(self, app: str, back: bool) -> None:
        if back:
            self.local.put("foreign:app_data", [other for other in self.local.get("foreign:app_data", []) if other != app])
            self.local.delete(f"base:app:{app}")

    def _state(self, app: str, state: str, **extra) -> str:
        values = {"state": state, "progress": None, **extra}
        if state == "synced":
            values["last_synced"] = int(time.time())
        before = self.info(app)
        self.set_info(app, **values)
        if any(before.get(key) != values.get(key, before.get(key)) for key in ("state", "reason", "detail")):
            self.changed(app)
        return state

    def _set_progress(self, app: str, state: str, value: float, **extra) -> None:
        self.set_info(app, state=state, progress=round(value, 3), **extra)

    def siblings(self, target: Target) -> list[dict]:
        """Kept versions of files that changed on two devices, newest first."""
        return sorted((value for name, (_v, value, _w) in self.engine.all(target.zone).items() if name.startswith("sibling:")),
                      key=lambda value: -value["at"])

    def delete_synced(self, target: Target) -> None:
        """Delete synced data: the zone goes from the Hub; this device's folder stays."""
        self.engine.delete_zone(target.zone)
        self.engine.delete_zone(target.old_zone)
        self.set_info(target.app, base=None, state="off", enabled=False)
        for old in (False, True):
            self._manifest_path(target, old).unlink(missing_ok=True)


def flatpak_name(app: str) -> str:
    """The app's name as its exported .desktop file gives it ("Depot"), else its ID."""
    try:
        import gi
        try:
            gi.require_version("GioUnix", "2.0")
            from gi.repository import GioUnix as desktop
        except (ImportError, ValueError):     # GLib before 2.86
            from gi.repository import Gio as desktop
        info = desktop.DesktopAppInfo.new(f"{app}.desktop")
        return (info.get_name() if info else "") or app
    except Exception:  # noqa: BLE001 - no GIO or no desktop file: the ID
        return app


def targets(device: str = "") -> dict[str, Target]:
    from . import apps
    out: dict[str, Target] = {}
    installed = apps.installed_flatpaks()
    for app in installed:
        out[app] = Target(app, "flatpak", Path.home() / ".var/app" / app, flatpak_name(app), flatpak_owner(app, installed, device))
    for record in apps.store_records():
        try:
            from luma_installer.desktop import read_record
            data_home = Path(str(read_record(str(record["id"])).get("data_home") or ""))
        except Exception:  # noqa: BLE001
            data_home = Path()
        if not str(data_home) or str(data_home) == ".":
            data_home = Path.home() / ".local/share/luma/apps-data" / str(record["id"])
        out[str(record["id"])] = Target(str(record["id"]), "store", data_home, str(record["name"]), store_owner(record, device))
    for spec in native_apps():
        if spec["id"] not in out and native_installed(spec):
            out[spec["id"]] = Target(spec["id"], "native", native_folder(spec), spec["name"], NATIVE_OWNER,
                                     exclude=list(spec["exclude"]))
    return out
