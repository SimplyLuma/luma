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
import ctypes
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
import stat
import subprocess
import tempfile
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import apps, crypto
from .engine import Engine, LocalState
from .hub import HubError
from .room import NoRoom, pieces as pieces_of

BLOCK = 1024 * 1024              # large files are cut into blocks of exactly this size
LARGE = 1024 * 1024              # files above this are blocks; smaller ones are packed
PACK_LIMIT = 3 * 1024 * 1024 + 512 * 1024   # a pack is flushed before it would pass this (its Padmé length stays under 4 MiB)
MANIFEST_PIECE = 1024 * 1024
MAX_FILE = 1024 ** 3             # ADR-054 §4.2: files over 1 GB never sync
BUDGET = 2 * 1024 ** 3           # §4.6: 2 GB per app folder unless the person opts in
QUIET_SECONDS = 20
VERSION_DAYS = 30
SQLITE_SUFFIXES = ("-wal", "-shm", "-journal")
INSTALLED = 315_532_800 * 10 ** 9   # files dated before 1980 came with the app (Flatpak dates its files 1970), nobody made them
SETTINGS_COPY = ".luma-settings.json"   # in a kept version: the app's settings, {dconf path: dump}
PAST_STATES = 30                 # the states this device had or that came before those (_send_back)
ROOM = 256 * 1024 ** 2            # free space that a version leaves
USED_MEANWHILE = 3600            # the app installed again on another device may be in use while its data is on its way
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


def check_manifest(target: Target, manifest: dict) -> dict:
    """Refuse a manifest that names another owner or app, or a path that leaves the folder; drop links out of it and
    dconf paths that aren't the app's own."""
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
        if entry["t"] == "f":
            if not (isinstance(entry.get("s"), int) and 0 <= entry["s"] <= MAX_FILE and isinstance(entry.get("h"), str)
                    and all(_part_ok(p) for p in entry.get("p") or []) and all(_part_ok(p + [0, 0]) for p in entry.get("pad") or [])):
                raise SnapshotAborted("the manifest describes a file it can't hold")
            if sum(p[3] for p in entry.get("p") or []) != entry["s"]:
                raise SnapshotAborted("the manifest's pieces don't add up to the file")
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
            if not safe_relative(rel) or not isinstance(entry, dict) or entry.get("t") != "f" or not (
                    isinstance(entry.get("s"), int) and 0 <= entry["s"] <= MAX_FILE and isinstance(entry.get("h"), str)
                    and all(_part_ok(p) for p in entry.get("p") or []) and sum(p[3] for p in entry.get("p") or []) == entry["s"]):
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


def walk(folder: Path, patterns: list[str], left: dict[str, str] | None = None):
    """(relative path, lstat) for everything that may sync, in a stable order. Never follows a symlink.

    An excluded folder is never entered, so each entry checks only its own name (and its path at that depth).
    ``left`` collects what it can't take along: {path: "large" | "unreadable" | "link"}, a link being one that
    leaves the folder: every device drops those from a manifest (check_manifest)."""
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
            if matcher.one(parts):
                continue
            rel = f"{relative}/{entry.name}" if relative else entry.name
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


def left_out(folder: Path, patterns: list[str], known=(), apart=()) -> set[str]:
    """What doesn't sync here though the account may have it:
    - files too large (with the rest of their unit, a database's -wal), links that leave the folder, and ``apart``: files
      another account left here (AppData._note_left);
    - of those in ``known`` (the account's), what lies behind such a link (a data folder moved to another drive) or such
      a file, in a folder that can't be read, or on this device's never-sync list, which another Luma version may not have.
    It never lands here and is never read as deleted: this device passes it on as the account has it."""
    left: dict[str, str] = {}
    here = dict(walk(folder, patterns, left))
    for rel in apart:
        if rel in here:
            left.setdefault(rel, "apart")

    def behind() -> set[str]:
        own = {rel for rel, why in left.items() if why != "unreadable"}
        units, folders = {unit_of(rel) for rel in own}, tuple(f"{rel}/" for rel in left)
        return own | {rel for rel in here if unit_of(rel) in units} | {
            rel for rel in known if unit_of(rel) in units or rel.startswith(folders)
            # A -shm (on the list, its database isn't) is never passed on: it belongs to that database as it was.
            or is_excluded(rel, patterns) and is_excluded(unit_of(rel), patterns)}
    out = behind()
    # A file here where the account keeps a folder with such files: both can't be in one state, so the file stays here only.
    above = {"/".join(parts[:i]) for parts in (rel.split("/") for rel in out) for i in range(1, len(parts))}
    instead = {rel: "instead" for rel in above if rel in here and not stat.S_ISDIR(here[rel].st_mode)}
    if instead:
        left.update(instead)
        out = behind()
    return out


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


def made(state: list) -> bool:
    """A quick_state or manifest_state of a file with contents that were written on a device."""
    return state[0] == "f" and state[1] > 0 and state[2] >= INSTALLED


def sqlite_changes(head: bytes) -> int | None:
    """The change counter in a SQLite file's header. It only grows: a lower one is another database, not an edited one."""
    return int.from_bytes(head[24:28], "big") if head.startswith(b"SQLite format 3\0") and len(head) >= 28 else None


def counts_writes(head: bytes) -> bool:
    """Whether every write to this SQLite file changes its counter: with a log beside it (WAL) that only grows now and then."""
    return head[18:20] == b"\x01\x01"


def same_pages(ours: bytes, theirs: bytes) -> bool:
    """Whether two databases have half of the first one's pages in common, as one and the same has before and after a change."""
    size = int.from_bytes(ours[16:18], "big")
    size = 65536 if size == 1 else max(size, 512)
    pages = range(0, len(ours), size)
    return 2 * sum(ours[at:at + size] == theirs[at:at + size] for at in pages) >= len(pages)


def settings_rows(dumps: dict[str, str]) -> dict[tuple[str, str, str], str]:
    """Every setting the dumps hold, {(path, group, key): value}, without this device's window sizes."""
    out, group = {}, ""
    for path, dump in dumps.items():
        for line in strip_window_state(dump).splitlines():
            if line.startswith("["):
                group = line.strip()
            elif "=" in line:
                key, value = line.split("=", 1)
                out[(path, group, key.strip())] = value
    return out


def short_name(name: object, most: int = 120) -> str:
    """A device's name as a part of a folder's name."""
    return str(name or "another device").replace("/", "-").encode()[:most].decode("utf-8", "ignore")


@dataclass
class Compared:
    """What another device's state would do to this device's data (AppData.compare)."""
    files: set[str] = field(default_factory=set)        # here, and deleted or replaced by it
    gone: set[str] = field(default_factory=set)         # of those, the ones it has no more, or only a part or another database of
    settings: bool = False                              # it deletes settings
    much: bool = False                                  # more than half of what is here goes, or all of it is replaced
    empty: bool = False                                 # it holds nothing of what there was
    anew: bool = False                                  # it doesn't come from what was there: the app began anew
    databases: dict[str, int] = field(default_factory=dict)     # {file: changes} of those in it that are others than before


def remove_tree(folder: Path) -> None:
    """Delete a folder of this service's own, read-only folders in it too: what stayed would keep its files' space."""
    for root, dirs, _files in os.walk(folder):
        for name in dirs:
            if not os.path.islink(os.path.join(root, name)):
                with contextlib.suppress(OSError):
                    os.chmod(os.path.join(root, name), 0o700)
    shutil.rmtree(folder, ignore_errors=True)


def write_out(folder: Path) -> None:
    """Everything written so far on this folder's file system is on the disk, or OSError. sync(2) would wait for every
    other drive as well: a slow stick or a busy hard disk held an app's update for as long as that took."""
    libc = ctypes.CDLL(None, use_errno=True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        if libc.syncfs(fd) != 0:
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number), str(folder))
    finally:
        os.close(fd)


def without(manifest: dict, units: set[str]) -> dict:
    """The manifest with these units left out, for every CPU."""
    def rest(files: dict) -> dict:
        return {rel: entry for rel, entry in files.items() if unit_of(rel) not in units}
    return {**manifest, "files": rest(manifest.get("files") or {}),
            "arch_files": {arch: rest(files) for arch, files in (manifest.get("arch_files") or {}).items()}}


def folder_bytes(folder: Path, patterns: list[str]) -> int:
    return sum(info.st_size for _rel, info in walk(folder, patterns) if stat.S_ISREG(info.st_mode))


# ---------------------------------------------------------------- uploads: spooled, checked in one batch, sent in random order

class Gone(Exception):
    """Pieces of an earlier state that a new one was to use again aren't on the Hub any more (room.py)."""

    def __init__(self, blobs: set[str]) -> None:
        super().__init__(f"{len(blobs)} pieces")
        self.blobs = blobs


class Uploads:
    def __init__(self, engine: Engine, zone: str, spool: Path) -> None:
        self.engine, self.zone = engine, zone
        self.spool = spool
        spool.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.pending: dict[str, Path] = {}
        self.again: set[str] = set()        # pieces the state names that aren't read anew: they have to be there still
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
        ids = list(self.pending.keys() | self.again)
        random.SystemRandom().shuffle(ids)        # the check, too, doesn't show which pieces belong together (S6)
        missing = self.engine.missing(self.zone, ids)
        if gone := missing - self.pending.keys():
            raise Gone(gone)
        order = [blob for blob in ids if blob in missing]
        random.SystemRandom().shuffle(order)
        self.engine.room.check(sum(self.pending[blob].stat().st_size for blob in order))    # all of it, or none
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
        self.still_quiet: Callable[[str], bool] = lambda app: True    # the service sets this from its watcher

    def patterns_for(self, target: Target) -> list[str]:
        return self.patterns + target.exclude if target.exclude else self.patterns

    def left_out(self, target: Target, known=()) -> set[str]:
        return left_out(target.folder, self.patterns_for(target), known, apart(self.local, target.app))

    # -- local bookkeeping
    def info(self, app: str) -> dict:
        return self.local.get(f"app:{app}", {})

    def set_info(self, app: str, **values) -> dict:
        info = {**self.info(app), **values}
        if "folder" in values:
            info["folder_of"] = info.get("base")
        self.local.put(f"app:{app}", info)
        return info

    @staticmethod
    def _folder_noted(info: dict) -> int | None:
        """The folder synced last, if it was noted with the state synced last: an earlier version, run in between, makes
        new ones and doesn't note them."""
        return info.get("folder") if info.get("folder_of") == info.get("base") else None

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

    def _manifest_path(self, target: Target) -> Path:
        return self.root / "manifests" / f"{hashlib.sha256(target.zone.encode()).hexdigest()[:24]}.json"

    def base_manifest(self, target: Target) -> dict | None:
        try:
            return json.loads(self._manifest_path(target).read_text())
        except (FileNotFoundError, ValueError):
            return None

    def _keep_base(self, target: Target, manifest: dict, snapshot: str) -> None:
        path = self._manifest_path(target)
        before, now = manifest_state(self.base_manifest(target), self.arch), manifest_state(manifest, self.arch)
        if before and before != now:            # whether a change of this app leaves any of its files as it was, and what it wrote (compare)
            changed = [rel for rel, state in now.items() if made(state) and before.get(rel) != state]
            self.set_info(target.app, lasting=any(made(state) and now.get(rel) == state for rel, state in before.items()),
                          changed=changed if len(changed) <= 1000 else [])
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest))
        os.chmod(temporary, 0o600)
        temporary.replace(path)
        info = self.info(target.app)
        head = self.engine.get(target.zone, "head")[1] or {}
        parent = head.get("parent") if head.get("snapshot") == snapshot else None
        past = [one for one in (info.get("base"), parent, *(info.get("past") or ())) if isinstance(one, str) and one != snapshot]
        self.set_info(target.app, base=snapshot, owner=target.owner, folder=_inode(target.folder),
                      past=list(dict.fromkeys(past))[:PAST_STATES])

    def _away(self, target: Target, base: dict) -> bool:
        """The app's folder is missing, or another one than was synced last and without a file in it, while files were
        synced: a disk that isn't there, a reinstall, a copy on its way. Nothing is sent or applied then, so what comes
        back is compared with what it was. Empty in the next cycle too, the account's copy comes back (_installed_again);
        missing, it waits. Emptied in the very folder synced last, its files were deleted."""
        here, info = _inode(target.folder), self.info(target.app)
        if not any(entry["t"] != "d" for entry in view(base, self.arch).values()) or target.folder.is_symlink() or \
                any(not stat.S_ISDIR(entry.st_mode) for _rel, entry in walk(target.folder, self.patterns_for(target))):
            if info.get("empty") is not None:
                self.set_info(target.app, empty=None)
            return False
        if here and (self._folder_noted(info) in (None, here) or info.get("empty") == here):
            return False
        self.set_info(target.app, empty=here)
        return True

    def _installed_again(self, target: Target, base: dict) -> bool:
        """Another folder than was synced last, and most of the files of then aren't here as they were: the app was installed
        again after its data was deleted. What it wrote at its first start, or that it wrote nothing yet, replaces and
        deletes nothing of the account's."""
        if self._folder_noted(self.info(target.app)) in (None, _inode(target.folder)):
            return False
        here = quick_state(target.folder, self.patterns_for(target))
        synced = {rel: state for rel, state in manifest_state(base, self.arch).items() if state[0] != "d"}
        return 2 * sum(here.get(rel) == state for rel, state in synced.items()) < len(synced)

    def _keep_replaced(self, target: Target, base: dict | None, local: dict, account: dict | None) -> None:
        """Before this device's files go out: what they delete or replace on the account is kept as a version if this is
        another folder than was synced last (set up anew, or from before), and what is replaced by an older file always."""
        files, theirs = view(local, self.arch), view(account, self.arch)
        moved = self._folder_noted(self.info(target.app)) not in (None, _inode(target.folder))
        cache: dict[str, bytes] = {}
        for rel, entry in view(base, self.arch).items():
            now = files.get(rel, {})
            if entry["t"] != "f" or now.get("h") == entry["h"] or theirs.get(rel, {}).get("h") != entry["h"] or \
                    not (moved or now and now.get("mt", 0) < entry["mt"]):
                continue
            temporary = self.root / f".version-{secrets.token_hex(4)}"
            try:
                self._assemble(self.engine.zone(target.zone, create=False)["zone"], entry, temporary, cache)  # type: ignore[index]
                if not any(filecmp.cmp(temporary, kept / rel, shallow=False) for kept in (self.versions_root / target.app).glob("*") if (kept / rel).is_file()):
                    self.keep_version(target, rel, temporary, f"{self.device_name or 'this device'} (replaced)")
            except (SnapshotAborted, crypto.CryptoError, HubError) as error:
                if isinstance(error, HubError) and error.status != 404:
                    raise
                log.warning("%s: a file can't be kept as a version, the account hasn't all of it: %s", target.app, error)
            finally:
                temporary.unlink(missing_ok=True)

    # -- a state that would empty this device
    def compare(self, target: Target, manifest: dict, pieces: dict[str, bytes], follows: bool) -> Compared:
        """What ``manifest`` would leave of what is here. The same line for all apps.

        Much: more than half of the files, of their bytes or of the settings goes (a file is gone, or has less than half of
        its size), or every file is replaced, large ones by more than half.

        Empty: files were synced and it has none; for an app without files, the same of its settings.

        Anew: not one file is as it was, most of the contents are nowhere in it, and it can't come from what was there: a
        database has fewer changes than it had, or as many and was written again all the same, and none has more. Or, right
        after the state synced last (``follows``), a database that doesn't count every write has most pages others; or half of the files are gone by name, of an app that leaves
        some alone when it is used. An earlier version may have put that together with the change this device made last: the
        files of that change don't count then, if half are others. What an app writes the same at each start is no content that was kept, if a
        database with other content says that it began anew. An app without files: most settings are gone, and no other is as
        it was. Any doubt says no: then it is applied, with a version of what is here."""
        out, base = Compared(), self.base_manifest(target) or {}
        before, there = view(base, self.arch), view(manifest, self.arch)
        was, synced, stay = manifest_state(base, self.arch), manifest_state(manifest, self.arch), self.left_out(target, there)

        def counts(rel: str) -> bool:           # not this CPU's own binaries, which every device sends along, nor logs
            return not (rel in stay or rel.endswith(SQLITE_SUFFIXES) or before.get(rel, {}).get("arch") or there.get(rel, {}).get("arch")
                        or (manifest["files"].get(rel) or {}).get("arch"))

        def start(entry: dict) -> bytes:
            if not entry.get("p"):
                return b""
            blob, _generation, offset, length = entry["p"][0]
            if blob not in pieces:
                pieces[blob] = self.engine.get_blob(self.engine.zone(target.zone, create=False)["zone"], blob)  # type: ignore[index]
            return pieces[blob][offset:offset + length]
        here = {rel: state for rel, state in quick_state(target.folder, self.patterns_for(target)).items() if made(state) and counts(rel)}
        replaced, more, other = set(), False, False
        for rel, state in here.items():
            new = synced.get(rel)
            if new == was.get(rel) or new and new[:3] == state[:3]:        # only changed here, which a merge keeps, or the same
                continue
            out.files.add(rel)
            if new is None or new[0] != "f" or 2 * new[1] < state[1]:
                out.gone.add(rel)
            if new is None or new[0] != "f":
                continue
            blocks = {piece[0] for piece in before.get(rel, {}).get("p") or []}
            if state[1] <= LARGE or 2 * len(blocks & {piece[0] for piece in there[rel].get("p") or []}) < len(blocks) or not blocks:
                replaced.add(rel)
            with (target.folder / rel).open("rb") as stream:
                ours = stream.read(LARGE)
            if rel not in before or sqlite_changes(ours) is None:
                continue
            theirs, ours = start(there[rel]), ours if state[:3] == was[rel][:3] else start(before[rel])
            after, counted = sqlite_changes(theirs), sqlite_changes(ours)
            if after is None or counted is None:
                continue
            more |= after > counted
            if after <= counted:                # the same number says nothing: its changes may still be in its log
                out.gone.add(rel)
            written = after == counted and counts_writes(ours) and counts_writes(theirs) and \
                not any((files.get(f"{rel}-journal") or {}).get("s") for files in (before, there))      # one cut off in the middle
            if after < counted or written or follows and after == counted and not same_pages(ours, theirs):
                out.databases[rel] = after
                other |= there[rel]["h"] != before[rel]["h"]

        def most(files: set[str], of: dict[str, int]) -> bool:
            return 2 * len(files) > len(of) or 2 * sum(of[rel] for rel in files) > sum(of.values())
        size = {rel: state[1] for rel, state in here.items()}
        mine = settings_rows({path: dump for path in (dconf_paths(target.app) if target.kind == "flatpak" else []) if (dump := dconf_state(path))})
        had, left = settings_rows(base.get("dconf") or {}), settings_rows(manifest.get("dconf") or {})
        unset = {key for key in mine.keys() & had.keys() if key not in left}
        out.settings = bool(unset)
        out.much = most(out.gone, size) or bool(here) and out.gone | replaced == here.keys() or 2 * len(unset) > len(mine)
        held = {rel: entry["s"] for rel, entry in before.items() if rel in was and made(was[rel]) and counts(rel)}
        if held:
            contents = {entry.get("h") for entry in there.values()}
            lasting = self.info(target.app).get("lasting")
            if lasting is None:                 # no change seen yet: a file that wasn't written on the last day it was used
                dates = [was[rel][2] for rel in held]
                lasting = max(dates) - min(dates) > 86400 * 10 ** 9

            def anew(files: set[str]) -> bool:
                lost = {rel for rel in files if before[rel]["h"] not in contents}
                told = {rel for rel in files if not other or there.get(rel, {}).get("h") != before[rel]["h"]}
                return 2 * len(files) >= len(held) and not any(synced.get(rel) == was[rel] for rel in files) and 2 * len(lost) > len(told) and \
                    2 * sum(held[rel] for rel in lost) > sum(held[rel] for rel in told) and (
                        bool(out.databases) and not more
                        or follows and bool(lasting) and 2 * sum(not made(synced.get(rel) or ["d"]) for rel in files) >= len(files))
            out.empty = bool(here) and not any(made(state) and counts(rel) for rel, state in synced.items())
            out.anew = bool(here) and (anew(set(held)) or follows and anew(held.keys() - set(self.info(target.app).get("changed") or ())))
        elif had:
            out.empty = not left and not any(made(state) for state in synced.values())
            out.anew = 2 * len(had.keys() - left.keys()) > len(had) and not had.items() & left.items()
        return out

    def _keep_state(self, target: Target, who: str, fill: Callable[[Path], None]) -> None:
        """One kept version of many files. It gets its name when all of it is there; the same one isn't kept twice."""
        who = who.replace("/", "-")
        root = self.versions_root / target.app
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = root / f".new-{secrets.token_hex(4)}"
        new.mkdir(mode=0o700)

        def held(folder: Path) -> dict[str, Path]:
            return {path.relative_to(folder).as_posix(): path for path in folder.rglob("*") if path.is_file() and not path.is_symlink()}
        try:
            fill(new)
            files = held(new)
            if not files:
                return
            for same in root.glob(f"* {glob.escape(who)}*"):
                kept = held(same)
                if kept.keys() == files.keys() and all(filecmp.cmp(files[rel], kept[rel], shallow=False) for rel in files):
                    os.utime(same)
                    return
            write_out(new)                      # whole on the disk before anything it replaces goes
            stamp = time.strftime("%Y%m%d-%H%M")
            number = next(n for n in range(1, 10_000) if not os.path.lexists(root / f"{stamp} {who}{f' {n}' if n > 1 else ''}"))
            os.replace(new, root / f"{stamp} {who}{f' {number}' if number > 1 else ''}")
        finally:
            if new.exists():
                remove_tree(new)

    def _keep_first(self, target: Target, compared: Compared, known: bool) -> None:
        """Before a state is applied that replaces much: what it replaces is a version. Unless the other device's word is
        there that it was deleted in the folder that held it (``known``), any of it is.

        Of the versions made here the five newest stay, the largest of each day, and every one with a file that is neither
        in the folder nor in a newer one; together no more than an app may take in the account. The newest and the largest
        stay in any case."""
        if not compared.much and (known or not compared.gone):
            return
        who = f"{short_name(self.device_name or 'this device')} (replaced by another device)"
        self._keep_here(target, compared.files, compared.settings, who)
        kept = sorted((self.versions_root / target.app).glob(f"* {glob.escape(who)}*"), key=lambda one: -one.stat().st_mtime)
        files = {one: {path.relative_to(one).as_posix(): path.stat().st_size for path in one.rglob("*") if path.is_file()} for one in kept}
        size = {one: sum(rows.values()) for one, rows in files.items()}
        largest = {day: max((one for one in kept if one.name[:8] == day), key=size.__getitem__) for day in {one.name[:8] for one in kept}}
        always = {kept[0], max(kept, key=size.__getitem__)} if kept else set()
        total, held = sum(size[one] for one in always), set(quick_state(target.folder, self.patterns_for(target))) - compared.files
        for number, version in enumerate(kept):
            if version not in always:
                only = bool(files[version].keys() - held)
                if total + size[version] > BUDGET or not (number < 5 or only or version == largest[version.name[:8]]):
                    remove_tree(version)
                    continue
                total += size[version]
            held |= files[version].keys()

    def _keep_here(self, target: Target, files: set[str], settings: bool, who: str) -> None:
        """This device's own data as a version, databases with their logs."""
        units = {unit_of(rel) for rel in files}

        sizes = {rel: state[1] for rel, state in quick_state(target.folder, self.patterns_for(target)).items()
                 if state[0] == "f" and unit_of(rel) in units}
        self.versions_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if shutil.disk_usage(self.versions_root).free < sum(sizes.values()) + ROOM:
            raise SnapshotAborted("there isn't enough free space to keep what another device's state replaces")

        def fill(folder: Path) -> None:
            for rel in sizes:
                (folder / rel).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copy2(target.folder / rel, folder / rel, follow_symlinks=False)
            dumps = {path: dconf_dump(path) for path in (dconf_paths(target.app) if settings else [])}
            if dumps:
                (folder / SETTINGS_COPY).write_text(json.dumps(dumps))
        self._keep_state(target, who, fill)

    def _say_started_over(self, target: Target, head: dict) -> None:
        """Once for each such state: Settings shows it on App data and opens the app's versions."""
        said = self.local.get("conflicts", [])
        if any(row.get("state") == head["snapshot"] for row in said):
            return
        who = str(head.get("device_name") or head.get("device") or "another device")
        self.local.put("conflicts", [*said, {"app": target.app, "name": target.name or target.app, "from": who, "at": int(time.time()),
                                             "files": [], "lost": True, "state": head["snapshot"]}][-50:])
        log.warning("%s: the state from %s started over without the data that is here", target.app, who)

    def _judge(self, target: Target, head: dict, remote: dict, pieces: dict[str, bytes]) -> tuple[Compared, str]:
        """What to do with another device's state: "refuse" it, "join" it (put it together without taking what it lacks for
        deleted), or go on as with any. A device with this version says whether a state was made in the very folder that held
        the one before it (``own``); one that can't say may have installed the app again and sent that as a change."""
        info = self.info(target.app)
        base, sent = info.get("base"), info.get("sent_back") or {}
        compared = self.compare(target, remote, pieces, head.get("parent") == base)
        again = head.get("again") if isinstance(head.get("again"), list) else []
        if again and base not in again and again[0] in (info.get("past") or ()):
            return compared, "join"             # the data sent again is from before the state this device has
        if head.get("own") is True or not (compared.empty or compared.anew or compared.databases):
            return compared, ""
        recent = bool(sent) and time.time() - sent["at"] < USED_MEANWHILE
        if recent and head.get("parent") == sent["state"] and compared.databases.keys() & sent["databases"].keys():
            return compared, "refuse"           # used before its data was back: the new database is newer and won there
        if compared.empty or compared.anew and (not sent or recent):
            return compared, "refuse"
        # Sent back before, and for an hour: one that went on since is what the person there uses now.
        went_on = any(compared.databases.get(rel, 0) > count for rel, count in sent["databases"].items()) if sent and sent["databases"] \
            else bool(sent) and sent["contents"] != self._contents(remote)
        return compared, "refuse" if compared.anew and not went_on else ""

    def _contents(self, manifest: dict) -> str:
        return hashlib.sha256(json.dumps([sorted((rel, entry["h"]) for rel, entry in view(manifest, self.arch).items() if entry["t"] == "f"),
                                          manifest.get("dconf") or {}], sort_keys=True).encode()).hexdigest()

    def _send_back(self, target: Target, head: dict, remote: dict, databases: dict[str, int], base: dict, unseen: set[str],
                   version_date: int, version: str, pieces: dict[str, bytes]) -> str:
        """``remote`` began anew: it isn't applied, what it holds is kept as a version, and what is here becomes the
        account's state again, so that the other device gets it back."""
        from . import portal_secrets
        zone, had = self.engine.zone(target.zone, create=False)["zone"], view(base, self.arch)  # type: ignore[index]
        theirs = {rel: entry for rel, entry in view(remote, self.arch).items() if entry["t"] == "f" and entry["s"]}
        units = {unit_of(rel) for rel, entry in theirs.items() if entry["mt"] >= INSTALLED and entry["h"] != had.get(rel, {}).get("h")}

        def fill(folder: Path) -> None:
            for rel, entry in theirs.items():
                if unit_of(rel) in units:
                    (folder / rel).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    self._assemble(zone, entry, folder / rel, pieces)
                    os.utime(folder / rel, ns=(entry["mt"], entry["mt"]))
            if settings_rows(remote.get("dconf") or {}):
                (folder / SETTINGS_COPY).write_text(json.dumps(remote["dconf"]))
        self._keep_state(target, f"{short_name(head.get('device_name'))} (started over)", fill)
        if target.kind == "flatpak":
            portal_secrets.publish(self.engine, self.local, target)
        base_id = self.info(target.app).get("base")
        snapshot, manifest = self.snapshot(target, head["snapshot"], base, version_date, version, unseen)
        manifest["_again"] = [base_id, head["snapshot"]]
        if not self.publish(target, snapshot, manifest):
            raise SnapshotAborted("another device was faster")
        self._keep_base(target, {k: v for k, v in manifest.items() if not k.startswith("_")}, snapshot)
        sent = self.info(target.app).get("sent_back")
        self.set_info(target.app, sent_back={"at": sent["at"] if sent and time.time() - sent["at"] < USED_MEANWHILE else time.time(),
                                             "state": snapshot, "databases": databases, "contents": self._contents(remote)})
        return self._state(target.app, "synced")

    def local_changed(self, target: Target, base: dict | None) -> bool:
        dconf = dconf_paths(target.app) if target.kind == "flatpak" else []
        if base is None:
            return bool(quick_state(target.folder, self.patterns_for(target))) or any(dconf_dump(p) for p in dconf)
        here, there = quick_state(target.folder, self.patterns_for(target)), manifest_state(base, self.arch)
        for rel in self.left_out(target, there):
            here.pop(rel, None), there.pop(rel, None)
        if here != there:
            return True
        return any(dconf_state(path) != dump for path, dump in (base.get("dconf") or {}).items()) or \
            bool(set(dconf) - set((base.get("dconf") or {}).keys()))

    # -- snapshot (upload)
    def snapshot(self, target: Target, parent: str | None, base: dict | None, version_date: int = 0,
                 version: str = "", unseen: set[str] = frozenset()) -> tuple[str, dict]:
        gone = set(self.local.get(f"resend:{target.app}", []))
        for _attempt in range(3):
            try:
                done = self._snapshot(target, parent, base, version_date, version, unseen, gone)
                self.local.delete(f"resend:{target.app}")
                return done
            except Gone as error:
                log.info("%s: %s of its earlier state were freed on the Hub; its files are read again", target.app, error)
                gone |= error.blobs
        raise SnapshotAborted("pieces of its earlier state went while it was read")

    def _snapshot(self, target: Target, parent: str | None, base: dict | None, version_date: int,
                  version: str, unseen: set[str], gone: set[str]) -> tuple[str, dict]:
        """Read the closed app's folder and upload what is new. Returns (snapshot id, manifest). ``unseen``: files of
        ``base`` that never arrived here; they stay as the account has them."""
        if target.folder.is_symlink():
            raise SnapshotAborted("the app's data folder is a symlink")
        zone = self.engine.zone(target.zone)["zone"]  # type: ignore[index]
        account = view(base, self.arch)
        previous = {rel: entry for rel, entry in account.items() if entry["t"] == "f"}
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
            stay, left = self.left_out(target, account) | unseen, {}
            files.update({rel: dict(account[rel]) for rel in stay if rel in account         # as the account has them
                          and (account[rel]["t"] != "l" or safe_link(rel, account[rel]["to"]))})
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
                if old and [old.get("ds", old["s"]), old["mt"], old["m"]] == key and old.get("p") is not None \
                        and not (used := {part[0] for part in (*old["p"], *(old.get("pad") or ()))}) & gone:
                    uploads.again |= used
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
                if len(members) > 1:
                    for rel in members:
                        files[rel]["u"] = unit
            if not self.still_quiet(target.app):
                raise SnapshotAborted("the app opened while it was read")
            # Native binaries per CPU: this device's from the walk, the other CPUs' as they were.
            arch_files = {arch: dict(entries) for arch, entries in ((base or {}).get("arch_files") or {}).items() if arch != self.arch}
            own = {rel: entry for rel, entry in files.items() if entry.get("arch") == self.arch}
            if own:
                arch_files[self.arch] = own
            manifest = {"v": 2, "app": target.app, "owner": target.owner, "kind": target.kind, "files": files,
                        "arch_files": arch_files,
                        "dconf": {path: dconf_state(path) for path in (dconf_paths(target.app) if target.kind == "flatpak" else [])},
                        "version_date": version_date, "version": version, "device": self.device, "created": int(time.time())}
            manifest = self.store_manifest(zone, manifest, parent, uploads)
            manifest["_uploaded"] = uploads.send()
        finally:
            uploads.close()
        return manifest["_snapshot"], manifest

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
        """``own``: what this state lacks of the one before it was deleted or replaced in the very folder that held it, by the
        app or the person. ``again``: the state whose data this one brought back, and the one it took the place of."""
        parent = manifest.get("_parent")
        own = bool(parent) and self._folder_noted(self.info(target.app)) == _inode(target.folder)
        again = manifest.get("_again")
        head = {"own": own, **({"again": again} if again else {}), "snapshot": snapshot, "parent": parent,
                "manifest": manifest["_blobs"], "device": self.device, "owner": target.owner,
                "device_name": self.device_name, "created": manifest["created"],
                "version_date": manifest.get("version_date", 0), "version": manifest.get("version", ""), "opened": self.opened_since_sync(target.app),
                "bytes": sum(e.get("s", 0) for e in manifest["files"].values() if e["t"] == "f")}
        ok, _current = self.engine.save(target.zone, "head", head)
        return ok

    def remote_manifest(self, target: Target, head: dict) -> dict:
        if head.get("owner") != target.owner:
            raise SnapshotAborted("the snapshot belongs to another publisher of this app")
        zone = self.engine.zone(target.zone, create=False)["zone"]  # type: ignore[index]
        pieces = head.get("manifest") or []
        if not all(isinstance(p, list) and len(p) == 2 and _part_ok(p + [0, 0]) for p in pieces) or len(pieces) > 64:
            raise SnapshotAborted("the snapshot's manifest list is malformed")
        body = b"".join(self.engine.get_blob(zone, blob) for blob, _generation in pieces)
        if hashlib.sha256(body).hexdigest()[:32] != head["snapshot"]:
            raise SnapshotAborted("the snapshot's manifest does not match its id")
        manifest = check_manifest(target, json.loads(body))
        manifest["_snapshot"] = head["snapshot"]
        return manifest

    def named(self, target: Target) -> set[str]:
        """The pieces the account's state of this app and its kept siblings name, as last fetched. The state's own, when one
        of them is missing."""
        head = self.engine.get(target.zone, "head")[1] or {}
        own = {blob for blob, _generation in head.get("manifest") or []}
        siblings = {part[0] for row in self.siblings(target) if isinstance(row.get("file"), dict)
                    for part in (*(row["file"].get("p") or ()), *(row["file"].get("pad") or ()))}
        try:
            return own | siblings | pieces_of(self.remote_manifest(target, head))
        except HubError as error:
            if error.status != 404:
                raise
            base = self.base_manifest(target) if self.info(target.app).get("base") == head.get("snapshot") else None
            if base is None:
                raise SnapshotAborted("its newest state isn't whole on the Hub, and this device hasn't got it") from None
            return own | siblings | pieces_of(base)

    def send_again(self, target: Target, blobs: set[str]) -> None:
        """The account's newest state misses pieces. This device has the files, if it is the state synced here last."""
        head = self.engine.get(target.zone, "head")[1] or {}
        if head.get("snapshot") and self.info(target.app).get("base") == head["snapshot"]:
            self.local.put(f"resend:{target.app}", sorted(blobs))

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
        stays = False
        for rel in whole:
            source, destination = old / rel, target.folder / rel
            try:
                mode = stat.S_IMODE(os.lstat(source).st_mode)
            except FileNotFoundError:
                continue                    # moved before an update was stopped
            if os.path.lexists(destination):
                log.warning("%s: the app made %s again; the one before stays in %s", target.app, rel, old.name)
                stays = True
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
        if not stays:
            remove_tree(old)
        self.set_info(target.app, swap=None)

    def _recover(self, target: Target) -> None:
        """An update that was stopped between its two renames left the app without its folder: the old one goes back."""
        folder, before = target.folder, self.local.get(f"base:app:{target.app}") or {}
        if before.get("swap"):              # stopped under an earlier sign-in of this account
            self.set_info(target.app, swap=before["swap"])
            self.local.put(f"base:app:{target.app}", {**before, "swap": None})
        info = self.info(target.app)
        swap, last = info.get("swap"), self._folder_noted(info)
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
                # What isn't in the app's new folder was never deleted by anyone: without a base it comes back.
                log.warning("%s: an update was stopped and the app made a new folder since; the one before is %s", target.app, old.name)
                sent = manifest_state(self.base_manifest(target), self.arch)
                for rel, state in quick_state(old, self.patterns_for(target)).items():
                    if state[0] == "f" and state != sent.get(rel):      # Settings lists it: only there and in the old folder
                        self.keep_version(target, rel, old / rel, f"{self.device_name or 'this device'} (replaced)")
                self.set_info(target.app, base=None)
        self.set_info(target.app, swap=None)

    def apply(self, target: Target, manifest: dict, *, local_keep: set[str] | None = None, sent: dict | None = None,
              account: dict | None = None, pieces: dict[str, bytes] | None = None, progress=None) -> dict:
        """Build the folder described by manifest beside the current one and swap it in. Returns the manifest as applied.

        ``sent``: what this device had when it was merged, kept by the merge, or what _set_aside kept. ``account``: what the
        account has while the merged state isn't published. It becomes the base: what only this device has is new then, not
        deleted there."""
        zone = self.engine.zone(target.zone, create=False)["zone"]  # type: ignore[index]
        manifest = check_manifest(target, manifest)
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
        cache: dict[str, bytes] = {} if pieces is None else pieces
        total = sum(e.get("s", 0) for e in mine.values() if e["t"] == "f") or 1
        done = 0
        foreign: set[str] = set()          # another CPU's binary from a device that doesn't tag them yet
        disk: dict[str, int] = {}          # settings keyfiles as written here (with this device's window state)
        try:
            entries = sorted((rel, entry) for rel, entry in mine.items() if rel not in stay)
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
                    (local_keep and rel in local_keep)
                    or (known.get(rel, {}).get("h") == entry["h"] and [known[rel].get("ds", known[rel]["s"]), known[rel]["mt"], known[rel]["m"]] == _stat_key(here)))
                if same and root is not None:
                    # Copied from the verified descriptor, never linked by path through the live folder.
                    source = open_verified(root, rel, here)  # type: ignore[arg-type]
                    with os.fdopen(source, "rb") as reader, open(path, "xb") as writer:
                        shutil.copyfileobj(reader, writer, 1024 * 1024)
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
            for rel, entry in entries:
                if entry["t"] == "d":
                    os.chmod(staging / rel, (int(entry["m"]) & 0o777) | 0o700)
            # On the disk before the old folder goes: after a power cut, files without their contents would go out as a change.
            write_out(staging)
            whole: list[str] = []
            if folder.is_dir():
                whole = self._keep_rest(folder, staging, {rel: info for rel, info in current.items() if rel not in stay},
                                {**view(base, self.arch), **view(sent, self.arch)}, foreign & set(current),
                                        self.patterns_for(target))
            if not self.still_quiet(target.app):
                raise SnapshotAborted("the app opened during the update; it applies at the next quiet point")
            for path, dump in (manifest.get("dconf") or {}).items():
                dconf_load(path, carry_window_state(dump, dconf_dump(path)))
            if folder.exists():
                old = folder.parent / f".{folder.name}.luma-sync-old-{secrets.token_hex(4)}"
                self.set_info(target.app, swap=[old.name, staging.stat().st_ino, whole])
                os.rename(folder, old)
                os.rename(staging, folder)
                self._finish(target, old, whole)
            else:
                os.rename(staging, folder)
        except BaseException:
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
        if self.info(target.app).get("sent_back") is not None:
            self.set_info(target.app, sent_back=None)
        before, earlier = view(base, self.arch), set(self.info(target.app).get("unseen") or ())
        here, others = {unit_of(rel) for rel in stay}, {unit_of(rel) for rel in others}

        def what(entry: dict | None) -> tuple:
            return tuple((entry or {}).get(key) for key in ("t", "h", "to"))
        self.set_info(target.app, unseen=sorted({unit_of(rel) for rel in {*mine, *before} if unit_of(rel) in here and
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
            files = sorted("settings" if p.name == SETTINGS_COPY else p.relative_to(version).as_posix()
                           for p in version.rglob("*") if p.is_file() and not p.is_symlink())
            out.append({"label": version.name, "device": device, "at": at, "kept_until": at + VERSION_DAYS * 86400, "files": files[:50]})
        return sorted(out, key=lambda v: -v["at"])

    def use_version(self, target: Target, label: str) -> list[str]:
        """Put a kept copy back in the app's folder (the app is closed); what it replaces is kept the same way."""
        root = self.versions_root / target.app
        version = root / label
        if not label or "/" in label or label.startswith(".") or version.parent != root or not version.is_dir() or version.is_symlink():
            raise SnapshotAborted("That copy isn't kept on this device any more.")
        replaced = []
        sources = {p.relative_to(version).as_posix(): p for p in sorted(version.rglob("*")) if p.is_file() and not p.is_symlink()}
        settings = sources.pop(SETTINGS_COPY, None)
        if settings is not None:
            dumps = {path: dump for path, dump in json.loads(settings.read_text()).items() if path in allowed_dconf(target.app)}
            self._keep_here(target, set(), True, self.device_name or "this device")
            for path, dump in dumps.items():
                dconf_load(path, carry_window_state(dump, dconf_dump(path)))
        for rel in sources:
            for suffix in SQLITE_SUFFIXES:      # the log of the database that goes would be read into this one
                log_here = target.folder / f"{rel}{suffix}"
                if f"{rel}{suffix}" not in sources and safe_relative(rel) and log_here.is_file() and not log_here.is_symlink():
                    self.keep_version(target, f"{rel}{suffix}", log_here, self.device_name or "this device")
                    log_here.unlink()
        for rel, source in sources.items():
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
        root = self.versions_root
        if not root.is_dir():
            return
        cutoff = time.time() - VERSION_DAYS * 86400
        for app in root.iterdir():
            for version in app.iterdir():
                if version.stat().st_mtime < (time.time() - 86400 if version.name.startswith(".new-") else cutoff):
                    shutil.rmtree(version, ignore_errors=True)

    def merge(self, target: Target, base: dict | None, local: dict, remote: dict, remote_name: str) -> tuple[dict, list[str]]:
        """File-by-file merge of two snapshots over their common base. Returns (merged manifest, kept versions)."""
        # Merged as this device sees them: its own CPU's binaries from either side, other CPUs' left as they are.
        base_files, lf, rf = view(base, self.arch), view(local, self.arch), view(remote, self.arch)
        merged: dict[str, dict] = {}
        kept: list[str] = []

        def key(entry: dict | None):
            if entry is None:
                return None
            return (entry["t"], entry.get("h"), entry.get("to"), entry.get("m"))

        # SQLite units move together: decide per unit, then apply to every member.
        units: dict[str, set[str]] = {}
        for files in (base_files, lf, rf):
            for rel in files:
                units.setdefault(unit_of(rel), set()).add(rel)
        for unit, members in sorted(units.items()):
            l_changed = any(key(lf.get(rel)) != key(base_files.get(rel)) for rel in members)
            r_changed = any(key(rf.get(rel)) != key(base_files.get(rel)) for rel in members)
            if r_changed and not l_changed:
                side = "remote"
            elif l_changed and not r_changed:
                side = "local"
            elif not l_changed:
                side = "local"
            else:
                newest_l = max((lf[r].get("mt", 0) for r in members if r in lf), default=-1)
                newest_r = max((rf[r].get("mt", 0) for r in members if r in rf), default=-1)
                side = "local" if newest_l >= newest_r else "remote"
                if all(key(lf.get(r)) == key(rf.get(r)) for r in members):
                    side = "local"
                else:
                    loser = "remote" if side == "local" else "local"
                    for rel in members:
                        source = (rf if loser == "remote" else lf).get(rel)
                        if source and source["t"] == "f":
                            kept.append(f"{loser}:{rel}")
            chosen = lf if side == "local" else rf
            for rel in members:
                if rel in chosen:
                    merged[rel] = chosen[rel]
        result = dict(local)
        result["files"] = merged
        arch_files = {arch: dict(entries) for arch, entries in (local.get("arch_files") or {}).items() if arch != self.arch}
        arch_files.update({arch: dict(entries) for arch, entries in (remote.get("arch_files") or {}).items() if arch != self.arch})
        own = {rel: entry for rel, entry in merged.items() if entry.get("arch") == self.arch}
        if own:
            arch_files[self.arch] = own
        result["arch_files"] = arch_files
        result["dconf"] = {**(remote.get("dconf") or {}), **(local.get("dconf") or {})}
        return result, kept

    # -- one app, start to finish
    def sync_app(self, target: Target, *, quiet: bool, version_date: int = 0, version: str = "", progress=None) -> str:
        """Upload, apply or merge one app's folder. ``quiet``: closed long enough to touch.

        Returns the app's state: off | local_only | over_budget | waiting | waiting_update | synced.
        """
        from . import portal_secrets
        app = target.app
        if not self.enabled(app):
            return self._state(app, "off")
        if not target.syncs:
            return self._state(app, "local_only")
        self._recover(target)
        if self.engine.zone(target.zone, create=False) is not None:
            self.engine.fetch(target.zone)
        _version, head = self.engine.get(target.zone, "head")
        self._turned_up(target)
        info = self.info(app)
        back = app in self.local.get("foreign:app_data", [])
        if back and quiet:
            self._note_left(target, True)
            self._adopt(target)
            info = self.info(app)
        base_id = info.get("base") if info.get("owner") == target.owner else None
        remote_new = bool(head) and head["snapshot"] != base_id
        if not quiet:
            if remote_new:
                log.info("%s: newer state waits until the app closes", app)
            return self._state(app, "waiting" if remote_new else info.get("state", "synced"))
        if folder_bytes(target.folder, self.patterns_for(target)) > BUDGET and not info.get("large_ok"):
            return self._state(app, "over_budget")
        if remote_new and apps.newer_build(head, version, version_date):
            return self._state(app, "waiting_update")
        aside = self._set_aside(target, head) if back and base_id is None else {}
        if aside is None:
            return self._state(app, "local_only")
        base = self.base_manifest(target) if base_id else None
        if base and self._away(target, base):
            log.info("%s: its folder is missing or empty; nothing is changed this time", app)
            return self._state(app, "waiting") if remote_new else info.get("state", "synced")
        if base and head and not back and self._installed_again(target, base):
            log.info("%s: installed again here; the account's copy comes back", app)
            if target.kind == "flatpak" and portal_secrets.changed(self.engine, self.local, target):
                portal_secrets.publish(self.engine, self.local, target)
            self.apply(target, self.remote_manifest(target, head), sent=self._set_aside(target, head, "before its data came back"))
            if target.kind == "flatpak":
                portal_secrets.restore(self.engine, self.local, target)
            return self._state(app, "synced")
        if not back:
            self._note_left(target, False)
        unseen = set(info.get("unseen") or ()) if base else set()
        if unseen:
            # What others put where this device had a file too large to sync never arrived here. Now that the file syncs
            # again or is gone, that is another device's change, not something this one replaced or deleted.
            unseen -= {unit_of(rel) for rel in self.left_out(target, view(base, self.arch))}
            whole, base, remote_new = base, without(base, unseen), remote_new or bool(unseen and head)
        pieces: dict[str, bytes] = {}
        remote = None
        if base and head and head["snapshot"] != base_id:
            remote = self.remote_manifest(target, head)
            compared, act = self._judge(target, head, remote, pieces)
            if act == "refuse":
                self._say_started_over(target, head)
                absent = {rel for rel in view(whole, self.arch) if unit_of(rel) in unseen} if unseen else set()
                return self._send_back(target, head, remote, compared.databases, whole if unseen else base, absent, version_date, version, pieces)
            if act == "join":
                base = base_id = None
            self._keep_first(target, compared, head.get("own") is True and head.get("parent") == base_id)
        opened_here = self.opened_since_sync(app)
        back = back and base_id is None         # what was here is set aside: only the account's copy counts
        local_new = not back and (self.local_changed(target, base) or bool(self.local.get(f"resend:{app}"))) or (target.kind == "flatpak" and portal_secrets.changed(self.engine, self.local, target))
        if target.kind == "flatpak" and not remote_new:
            # A sign-in can change without the folder changing (the keyring file never syncs).
            portal_secrets.restore(self.engine, self.local, target)
        if not local_new and not remote_new:
            self._returned(app, back)
            if base and self._folder_noted(info) != _inode(target.folder):
                self.set_info(app, folder=_inode(target.folder))
            return self._state(app, "synced")
        if remote_new and not local_new:
            remote = remote or self.remote_manifest(target, head)
            # Valet's restore row shows "180 of 410 MB": the size of what is being brought over.
            total = sum(e.get("s", 0) for e in remote["files"].values() if e["t"] == "f")
            self._set_progress(app, "restoring", 0.0, total=total)
            self.apply(target, remote, sent=aside, pieces=pieces, progress=lambda value: self._set_progress(app, "restoring", value))
            self._returned(app, back)
            log.info("%s: state from %s applied", app, head.get("device_name") or head.get("device"))
            if target.kind == "flatpak":
                portal_secrets.restore(self.engine, self.local, target)
            return self._state(app, "synced", from_device=head.get("device_name") or head.get("device"))
        self._room_for(target)
        for _attempt in range(3):
            if target.kind == "flatpak":
                portal_secrets.publish(self.engine, self.local, target)
            snapshot, manifest = self.snapshot(target, base_id, base, version_date, version)
            if not remote_new:
                self._keep_replaced(target, base, manifest, base)
                if self.publish(target, snapshot, manifest):
                    self._keep_base(target, {k: v for k, v in manifest.items() if not k.startswith("_")}, snapshot)
                    return self._state(app, "synced")
                _version, head = self.engine.get(target.zone, "head")
                remote_new = True
            if remote is None or remote["_snapshot"] != head["snapshot"]:  # type: ignore[index]
                remote = self.remote_manifest(target, head)  # type: ignore[arg-type]
                if base is not None:
                    compared, act = self._judge(target, head, remote, pieces)  # type: ignore[arg-type]
                    if act:
                        raise SnapshotAborted("another device's state can't just be merged")       # the next time
                    self._keep_first(target, compared, head.get("own") is True and head.get("parent") == base_id)  # type: ignore[union-attr]
            self._keep_replaced(target, base, manifest, remote)
            merged, kept = self.merge(target, base, manifest, remote, head.get("device_name") or "another device")  # type: ignore[union-attr]
            zone = self.engine.zone(target.zone, create=False)["zone"]  # type: ignore[index]
            who = head.get("device_name") or head.get("device") or "another device"  # type: ignore[union-attr]
            stamp = time.strftime("%-d %b")
            for item in kept:
                side, rel = item.split(":", 1)
                # The losing copy stays in the zone as a labelled sibling every device can list and restore
                # (ADR-054 §5a: unmergeable conflicts keep both), and as a file here for 30 days.
                entry = (manifest if side == "local" else remote)["files"][rel]
                owner = (self.device_name or "this device") if side == "local" else who
                self.engine.save(target.zone, f"sibling:{rel}:{entry['h'][:16]}", {
                    "path": rel, "label": f"Version from {owner}, {stamp}", "device": self.device if side == "local" else head.get("device"),
                    "at": int(time.time()), "file": entry, "current": head["snapshot"]})  # type: ignore[index,union-attr]
                if side == "local":
                    self.keep_version(target, rel, target.folder / rel, self.device_name or "this device")
                else:
                    temporary = self.root / f".version-{secrets.token_hex(4)}"
                    try:
                        self._assemble(zone, remote["files"][rel], temporary, {})
                        self.keep_version(target, rel, temporary, who)
                    finally:
                        temporary.unlink(missing_ok=True)
            if target.kind == "flatpak":
                portal_secrets.restore(self.engine, self.local, target)
            merged = self.store_manifest(zone, merged, head["snapshot"])  # type: ignore[index]
            local_keep = {rel for rel, entry in merged["files"].items() if manifest["files"].get(rel) == entry}
            applied = self.apply(target, merged, local_keep=local_keep, sent=manifest, account=remote)
            if self.publish(target, merged["_snapshot"], merged):
                self._keep_base(target, applied, merged["_snapshot"])
                # Both copies are kept either way; the card only when the person used the app on both devices.
                # A device before this field counts as opened (the card it always had).
                if kept and opened_here and head.get("opened", True):  # type: ignore[union-attr]
                    conflicts = self.local.get("conflicts", [])
                    conflicts.append({"app": app, "name": target.name or app, "from": who, "at": int(time.time()),
                                      "files": [item.split(":", 1)[1] for item in kept][:50]})
                    self.local.put("conflicts", conflicts[-50:])
                if kept and not (opened_here and head.get("opened", True)):  # type: ignore[union-attr]
                    log.info("%s: changed by the app on two devices; the newest copy is in use, the other kept for %d days",
                             app, VERSION_DAYS)
                return self._state(app, "synced", conflict=bool(kept) and opened_here and bool(head.get("opened", True)))  # type: ignore[union-attr]
            # Another device was faster: what was merged here is this device's change to the state it was merged with.
            base_id, base = remote["_snapshot"], self.base_manifest(target)
            _version, head = self.engine.get(target.zone, "head")
            if head and head["snapshot"] == merged["_snapshot"]:        # it was sent, only the answer was lost
                self._keep_base(target, applied, merged["_snapshot"])
                return self._state(app, "synced")
            remote_new = bool(head) and head["snapshot"] != base_id
        return self._state(app, "waiting")

    def _room_for(self, target: Target) -> None:
        """Before anything is read: the Hub was full a moment ago, or this folder didn't fit and is still the same."""
        if code := self.engine.room.closed():
            raise NoRoom(code)
        before, free = self.info(target.app).get("no_room") or {}, self.engine.room.free()
        if before and free is not None and before.get("needs", 0) > free and before.get("of") == self._folder_print(target):
            raise NoRoom("quota", before["needs"])

    def _folder_print(self, target: Target) -> str:
        return hashlib.sha256(json.dumps(fingerprint(target.folder, self.patterns_for(target)), sort_keys=True).encode()).hexdigest()

    def no_room(self, target: Target, error: HubError) -> None:
        """Its newest changes stay here. The app goes on, and so does everything else."""
        needs = getattr(error, "needs", 0)
        self.set_info(target.app, state="no_room", progress=None, no_room={"needs": needs, "of": self._folder_print(target)})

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
        info = self.info(target.app)
        noted = self._folder_noted(info)
        if info.get("base") and (noted == _inode(target.folder) or noted is None and _inode(target.folder.parent) == was[0] and
                                 target.folder.stat().st_dev == target.folder.parent.stat().st_dev):
            # No disk that came back: the folder synced last (an update was stopped before it was noted here), or one that
            # an earlier version made, which doesn't note them.
            self.local.put(key, [_inode(target.folder.parent), _inode(target.folder)])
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
            self.set_info(target.app, base=old["base"], owner=target.owner, folder=_inode(target.folder),
                          unseen=sorted({*(old.get("unseen") or []), *others}))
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

    def _set_aside(self, target: Target, head: dict | None, when: str = "another account") -> dict | None:
        """The folder was changed while another account was signed in. What isn't as this account left it is copied to the
        kept versions (Settings lists them for VERSION_DAYS), then the account's copy is applied over it. Returns what may
        go then, as it was when it was copied: left in the folder, it would be sent to this account. None while the account
        has no copy of this app: the folder stays as it is and isn't sent."""
        stay = self.left_out(target)
        here = {rel: state for rel, state in quick_state(target.folder, self.patterns_for(target)).items() if rel not in stay}
        dconf = {path: dump for path in (dconf_paths(target.app) if target.kind == "flatpak" else []) if (dump := dconf_dump(path))}
        if not here and not dconf:
            if when != "another account" or not target.folder.is_dir() or not os.listdir(target.folder):
                # Nothing at all: maybe a disk that isn't there now. The inodes tell when it is (_turned_up).
                self.local.put(f"hollow:app_data:{target.app}", [_inode(target.folder.parent), _inode(target.folder)])
            return {}
        if not head:
            return None
        left = manifest_state(self.base_manifest(target), self.arch)
        changed = [rel for rel, state in here.items() if left.get(rel) != state]
        who = f"{self.device_name or 'this device'} ({when})"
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
        log.info("%s: %d files that were here are kept as a version (%s)", target.app, len(changed), when)
        return {"changed": changed, "files": {rel: {"t": "f", "s": state[1], "mt": state[2], "m": state[3]} if state[0] == "f" else
                          {"t": "l", "to": state[1]} if state[0] == "l" else {"t": "d", "m": state[1]} for rel, state in here.items()}}

    def _returned(self, app: str, back: bool) -> None:
        if back:
            self.local.put("foreign:app_data", [other for other in self.local.get("foreign:app_data", []) if other != app])
            self.local.delete(f"base:app:{app}")

    def _state(self, app: str, state: str, **extra) -> str:
        values = {"state": state, "progress": None, "no_room": None, **extra}
        if state == "synced":
            values["last_synced"] = int(time.time())
        self.set_info(app, **values)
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
        self.set_info(target.app, base=None, state="off", enabled=False)
        self._manifest_path(target).unlink(missing_ok=True)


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
