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

import ctypes
import filecmp
import fnmatch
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

BLOCK = 1024 * 1024              # large files are cut into blocks of exactly this size
LARGE = 1024 * 1024              # files above this are blocks; smaller ones are packed
PACK_LIMIT = 3 * 1024 * 1024 + 512 * 1024   # a pack is flushed before it would pass this (its Padmé length stays under 4 MiB)
MANIFEST_PIECE = 1024 * 1024
MAX_FILE = 1024 ** 3             # ADR-054 §4.2: files over 1 GB never sync
BUDGET = 2 * 1024 ** 3           # §4.6: 2 GB per app folder unless the person opts in
QUIET_SECONDS = 20
VERSION_DAYS = 30
EARLIER = 8                      # folders of an app that went away: what was synced with that many of them is remembered
GONE = "gone"                    # instead of a base snapshot: the folder synced with it isn't the one here now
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


def walk(folder: Path, patterns: list[str], unread: list[str] | None = None):
    """(relative path, lstat) for everything that may sync, in a stable order. Never follows a symlink.

    An excluded folder is never entered, so each entry checks only its own name (and its path at that depth).
    ``unread`` gets what is there and couldn't be read ("" is the folder itself)."""
    if folder.is_symlink() or not folder.is_dir():
        return
    matcher = _matcher(patterns)
    stack: list[tuple[str, list[str]]] = [("", [])]
    while stack:
        relative, above = stack.pop()
        base = folder / relative if relative else folder
        try:
            entries = sorted(os.scandir(base), key=lambda entry: entry.name)
        except OSError as error:
            if unread is not None and not isinstance(error, (FileNotFoundError, NotADirectoryError)):
                unread.append(relative)
            continue
        for entry in entries:
            parts = above + [entry.name]
            if matcher.one(parts):
                continue
            rel = f"{relative}/{entry.name}" if relative else entry.name
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as error:
                if unread is not None and not isinstance(error, FileNotFoundError):
                    unread.append(rel)
                continue
            if stat.S_ISDIR(info.st_mode):
                yield rel, info
                stack.append((rel, parts))
            elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                if stat.S_ISREG(info.st_mode) and info.st_size > MAX_FILE:
                    continue
                yield rel, info


def quick_state(folder: Path, patterns: list[str], unread: list[str] | None = None) -> dict[str, list]:
    """Metadata only: enough to tell whether anything changed since a manifest."""
    out = {}
    for rel, info in walk(folder, patterns, unread):
        if stat.S_ISDIR(info.st_mode):
            out[rel] = ["d", stat.S_IMODE(info.st_mode)]
        elif stat.S_ISLNK(info.st_mode):
            out[rel] = ["l", os.readlink(folder / rel)]
        else:
            out[rel] = ["f", *_stat_key(info)]
    return out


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


def folder_bytes(folder: Path, patterns: list[str]) -> int:
    return sum(info.st_size for _rel, info in walk(folder, patterns) if stat.S_ISREG(info.st_mode))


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


def _born(path: Path) -> int:
    """When it was made, in ns (statx, which Python doesn't have); 0 where the file system doesn't say."""
    buffer = ctypes.create_string_buffer(256)
    try:
        if ctypes.CDLL(None, use_errno=True).statx(-100, os.fsencode(path), 0x100, 0x800, buffer):     # nofollow, BTIME
            return 0
    except AttributeError:
        return 0
    if not int.from_bytes(buffer[0:4], "little") & 0x800:
        return 0
    return int.from_bytes(buffer[80:88], "little", signed=True) * 10**9 + int.from_bytes(buffer[88:92], "little")


def place(folder: Path) -> str:
    """This very folder: another one at the same path, also a copy of it, has another place. "" where there is none.
    Not its file system's number, which is another one at each mount."""
    try:
        info = folder.lstat()
    except OSError:
        return ""
    return f"{info.st_ino}:{_born(folder)}" if stat.S_ISDIR(info.st_mode) else ""


def without_pieces(entry: dict) -> dict:
    """An entry of an older snapshot, to compare with: its pieces may be gone from the Hub."""
    return {key: value for key, value in entry.items() if key not in ("p", "pad")}


def file_hash(path: Path) -> str:
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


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

    def _manifest_path(self, target: Target) -> Path:
        return self.root / "manifests" / f"{hashlib.sha256(target.zone.encode()).hexdigest()[:24]}.json"

    def base_manifest(self, target: Target) -> dict | None:
        try:
            return json.loads(self._manifest_path(target).read_text())
        except (FileNotFoundError, ValueError):
            return None

    def _keep_base(self, target: Target, manifest: dict, snapshot: str, places: dict[str, str] | None = None, **marks) -> None:
        """What the folder holds now, and which folder that is. The file names its snapshot itself, so a stop between
        the two writes never pairs one snapshot's files with another's name."""
        clean = {key: value for key, value in manifest.items() if not key.startswith("_")}
        self._write(self._manifest_path(target), {**clean, **marks, "_base": snapshot,
                                                  "_places": self._places(target) if places is None else places})
        self.set_info(target.app, base=snapshot, owner=target.owner)

    @staticmethod
    def _write(path: Path, value: dict) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value))
        os.chmod(temporary, 0o600)
        temporary.replace(path)

    def _sending(self, target: Target, manifest: dict, snapshot: str, places: dict[str, str] | None = None) -> None:
        """Noted before it is sent: a stop right after the Hub took it must not make it look like another device's."""
        clean = {key: value for key, value in manifest.items() if not key.startswith("_")}
        self._write(self._manifest_path(target).with_suffix(".sending"), {**clean, "_base": snapshot,
                                                                         "_places": self._places(target) if places is None else places})

    def _sent(self, target: Target, head: dict | None) -> None:
        path = self._manifest_path(target).with_suffix(".sending")
        try:
            sent = json.loads(path.read_text())
        except (OSError, ValueError):
            return
        if head and sent["_base"] in (head["snapshot"], head.get("parent")) and self.info(target.app).get("base") != sent["_base"]:
            self._keep_base(target, sent, sent["_base"], sent["_places"])
        path.unlink(missing_ok=True)

    # -- which folder the base belongs to
    def _places(self, target: Target, folder: Path | None = None) -> dict[str, str]:
        """The app's folder ("") and the folders right in it."""
        folder = folder or target.folder
        out = {"": place(folder)}
        if not out[""]:
            return {}
        matcher = _matcher(self.patterns_for(target))
        try:
            names = [entry.name for entry in os.scandir(folder) if entry.is_dir(follow_symlinks=False)]
        except OSError:
            names = []
        out.update({name: place(folder / name) for name in names if not matcher.one([name])})
        return out

    def _in_place(self, base: dict, now: dict[str, str], here: dict[str, list]) -> bool:
        """Whether the folder here is the one ``base`` was synced with, so what is missing in it was deleted. Not a folder
        that is missing or empty, one made or put there since, or one whose folders with files are all others now."""
        was = base.get("_places")
        if was is None:
            return any(state[0] != "d" for state in here.values())      # kept by an older version
        if not here or not now or was.get("") != now[""]:
            return False
        tops = {rel.split("/", 1)[0] for rel, entry in view(base, self.arch).items() if entry["t"] != "d" and "/" in rel} & set(was)
        return not tops or any(was[name] == now.get(name) for name in tops)

    def _earlier(self, target: Target) -> list[tuple[Path, dict]]:
        """What was synced with this app's folders that went away, newest first."""
        out = []
        for path in self.root.glob(f"manifests/{self._manifest_path(target).stem}.gone-*.json"):
            try:
                out.append((path, json.loads(path.read_text())))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda row: -row[1].get("_at", 0))

    def _put_by(self, target: Target, base: dict, base_id: str) -> Path | None:
        """The folder of ``base`` isn't here now; should it come back, its files are compared with ``base``."""
        if not self._files(base):
            return None
        of = (base.get("_places") or {}).get("") or "unknown"
        path = self.root / "manifests" / f"{self._manifest_path(target).stem}.gone-{hashlib.sha256(of.encode()).hexdigest()[:12]}.json"
        self._write(path, {"_base": base_id, **base, "_at": time.time_ns()})
        for old, _value in self._earlier(target)[EARLIER:]:
            old.unlink(missing_ok=True)
        return path

    def _files(self, manifest: dict) -> dict[str, dict]:
        return {rel: entry for rel, entry in view(manifest, self.arch).items() if entry["t"] != "d"}

    def _weigh(self, target: Target, base: dict, base_id: str, here: dict[str, list]) -> dict:
        """The base to compare the folder with. A folder that is missing, empty or another one than the base's is never
        taken as deletions, and what comes back in it is compared with what was synced with it, not with what the
        account got since."""
        now = self._places(target)
        files = {rel: state for rel, state in here.items() if state[0] != "d"}
        earlier = self._earlier(target)
        if self._in_place(base, now, here):
            return self._older_files(target, base, earlier, files, now) if earlier else base
        if not files:
            empty = self._only(base, {rel: {"t": "d", "m": state[1]} for rel, state in here.items()})
            if base.get("_places") == {} and view(base, self.arch) == view(empty, self.arch):
                return base
            if self._files(base):
                self._put_by(target, base, base_id)
                log.info("%s: its folder is missing or empty; nothing is deleted elsewhere", target.app)
            self._keep_base(target, empty, GONE, {})
            return self.base_manifest(target)  # type: ignore[return-value]
        back = next(((path, value) for path, value in earlier if (value.get("_places") or {}).get("") == now[""] and
                     self._in_place(value, now, here)), None)
        self._put_by(target, base, base_id)
        if back:
            log.info("%s: the folder from before is back", target.app)
            self._keep_base(target, back[1], back[1]["_base"], back[1]["_places"],
                            **{mark: back[1][mark] for mark in ("_had", "_new") if mark in back[1]})
            if (base.get("_places") or {}).get("") != now[""]:
                back[0].unlink(missing_ok=True)
            return self.base_manifest(target)  # type: ignore[return-value]
        # Another folder: a file that was synced from here before is that one, anything else was made or changed in it.
        known = [view(value, self.arch) for value in (base, *(value for _path, value in earlier))]
        same: dict[str, dict] = {}
        dirs = {rel: {"t": "d", "m": state[1]} for rel, state in here.items() if state[0] == "d"}
        for rel, state in files.items():
            for entries in known:
                entry = entries.get(rel)
                if entry is None or entry["t"] != state[0]:
                    continue
                if manifest_state({"files": {rel: entry}})[rel] == state or state[0] == "f" and \
                        state[1] == entry.get("ds", entry["s"]) and file_hash(target.folder / rel) == entry["h"]:
                    same[rel] = without_pieces(entry) if state[0] == "l" else {**without_pieces(entry), "m": state[3]}
                    break
        log.info("%s: another folder is here now; %d of its %d files are known", target.app, len(same), len(files))
        # Nothing known in it: the app was set up anew, and what it made by itself doesn't replace the person's. Else a
        # file changed in it replaces contents this device had before; with any other the newest is used.
        had = {rel: [entries[rel]["h"] for entries in known if "h" in entries.get(rel, {})] for rel in files if rel not in same}
        self._keep_base(target, self._only(base, {**dirs, **same}), GONE, now, **({"_had": had} if same else {"_new": True}))
        return self.base_manifest(target)  # type: ignore[return-value]

    def _only(self, base: dict, files: dict[str, dict]) -> dict:
        others = {arch: entries for arch, entries in (base.get("arch_files") or {}).items() if arch != self.arch}
        return {**base, "files": files, "arch_files": others}

    def _older_files(self, target: Target, base: dict, earlier: list[tuple[Path, dict]], files: dict[str, list], now: dict) -> dict:
        """Files put back into the folder as an earlier one had them: older than the account's, not changed here."""
        mine = manifest_state(base, self.arch)
        older: dict[str, dict] = {}
        for _path, value in earlier:
            entries, states = view(value, self.arch), manifest_state(value, self.arch)
            older.update({rel: without_pieces(entries[rel]) for rel, state in files.items()
                          if rel not in older and state != mine.get(rel) and state == states.get(rel)})
        if not older:
            return base
        if self.opened_since_sync(target.app):              # or the person did that, in the app
            for rel in older:
                if files[rel][0] == "f":
                    self.keep_version(target, rel, target.folder / rel, self.device_name or "this device")
        self._keep_base(target, self._only(base, {**view(base, self.arch), **older}), GONE, now)
        return self.base_manifest(target)  # type: ignore[return-value]

    def _unreadable(self, base: dict | None, unread: list[str]) -> bool:
        """Something this device synced before is there and can't be read now: not deleted."""
        return "" in unread or any(rel == name or rel.startswith(f"{name}/") for name in unread for rel in view(base, self.arch))

    def _finish(self, target: Target) -> None:
        """An update of the folder that was cut off. Both folders are complete once the old one is moved away, so the new
        one goes into its place; before that, what never syncs goes back where it was."""
        folder, start = target.folder, f".{target.folder.name}.luma-sync-"
        try:
            left = [entry for entry in os.scandir(folder.parent) if entry.name.startswith(start) and entry.is_dir(follow_symlinks=False)]
        except OSError:
            return
        old = {entry.name[len(start) + 4:]: Path(entry.path) for entry in left if entry.name.startswith(f"{start}old-")}
        known = manifest_state(self.base_manifest(target), self.arch) if old else {}
        for entry in left:
            token, path = entry.name[len(start):], Path(entry.path)
            if token.startswith("old-"):
                continue
            if token in old and not os.path.lexists(folder):
                os.rename(path, folder)
                continue
            if token in old:
                # A folder was made there since: what was changed in the old one and may not have been sent is kept.
                for rel, state in quick_state(old[token], self.patterns_for(target)).items():
                    if state[0] == "f" and known.get(rel) != state:
                        self.keep_version(target, rel, old[token] / rel, self.device_name or "this device")
            if folder.is_dir() and not folder.is_symlink():
                self._carry_excluded(path, folder, patterns=self.patterns_for(target))
            shutil.rmtree(path, ignore_errors=True)
        for token, path in old.items():
            if os.path.lexists(folder) and not (folder.parent / f"{start}{token}").exists():
                shutil.rmtree(path, ignore_errors=True)

    def local_changed(self, target: Target, base: dict | None) -> bool:
        dconf = dconf_paths(target.app) if target.kind == "flatpak" else []
        if base is None:
            return bool(quick_state(target.folder, self.patterns_for(target))) or any(dconf_dump(p) for p in dconf)
        if quick_state(target.folder, self.patterns_for(target)) != manifest_state(base, self.arch):
            return True
        return any(dconf_state(path) != dump for path, dump in (base.get("dconf") or {}).items()) or \
            bool(set(dconf) - set((base.get("dconf") or {}).keys()))

    # -- snapshot (upload)
    def snapshot(self, target: Target, parent: str | None, base: dict | None, version_date: int = 0,
                 version: str = "") -> tuple[str, dict]:
        """Read the closed app's folder and upload what is new. Returns (snapshot id, manifest)."""
        if target.folder.is_symlink():
            raise SnapshotAborted("the app's data folder is a symlink")
        zone = self.engine.zone(target.zone)["zone"]  # type: ignore[index]
        previous = {rel: entry for rel, entry in view(base, self.arch).items() if entry["t"] == "f"}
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

        unread: list[str] = []
        where = place(target.folder)
        try:
            root = open_folder(target.folder) if target.folder.is_dir() else None
            units: dict[str, list[str]] = {}
            for rel, info in walk(target.folder, self.patterns_for(target), unread):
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
            still = quick_state(target.folder, self.patterns_for(target), unread)
            if self._unreadable(base, unread) or place(target.folder) != where or any(rel not in still for rel in files):
                raise SnapshotAborted("the app's folder was going away while it was read")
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
        head = {"snapshot": snapshot, "parent": manifest.get("_parent"), "manifest": manifest["_blobs"], "device": self.device,
                "owner": target.owner, "device_name": self.device_name, "created": manifest["created"],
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
        # What this device never syncs never lands here, whatever an older device's list let through (a linker
        # cache, a keyring, a cookie): the receiver's list wins, so a newer rule protects it at once.
        manifest["files"] = {rel: entry for rel, entry in manifest["files"].items() if not is_excluded(rel, self.patterns_for(target))}
        manifest["arch_files"] = {arch: {rel: entry for rel, entry in entries.items() if not is_excluded(rel, self.patterns_for(target))}
                                  for arch, entries in manifest["arch_files"].items()}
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

    def _carry_excluded(self, folder: Path, staging: Path, rel: str = "", patterns: list[str] | None = None) -> None:
        patterns = self.patterns if patterns is None else patterns
        base = staging.resolve()
        try:
            entries = list(os.scandir(folder / rel if rel else folder))
        except OSError:
            return
        for entry in entries:
            path = f"{rel}/{entry.name}" if rel else entry.name
            if is_excluded(path, patterns):
                destination = staging / path
                if os.path.lexists(destination):
                    continue
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                # Never into a link the manifest made: the parent must resolve inside the staging folder.
                parent = destination.parent.resolve()
                if parent != base and base not in parent.parents:
                    continue
                os.rename(entry.path, destination)
            elif entry.is_dir(follow_symlinks=False):
                self._carry_excluded(folder, staging, path, patterns)

    def apply(self, target: Target, manifest: dict, *, local_keep: set[str] | None = None, progress=None,
              merged_with: dict | None = None) -> dict:
        """Build the folder described by manifest beside the current one and swap it in. Returns the manifest as applied.

        It becomes the base, unless it is a merge the account doesn't have yet: until it does, what this device changed is
        told by ``merged_with``, the account's snapshot."""
        zone = self.engine.zone(target.zone, create=False)["zone"]  # type: ignore[index]
        manifest = check_manifest(target, manifest)
        folder = target.folder
        if folder.is_symlink():
            raise SnapshotAborted("the app's data folder is a symlink")
        folder.parent.mkdir(parents=True, exist_ok=True)
        token = secrets.token_hex(4)
        staging = folder.parent / f".{folder.name}.luma-sync-{token}"
        where = place(folder)
        staging.mkdir(mode=0o700)
        current = {rel: info for rel, info in walk(folder, self.patterns_for(target))}
        root = open_folder(folder) if folder.is_dir() else None
        base = self.base_manifest(target) or {}
        known = {rel: e for rel, e in view(base, self.arch).items() if e["t"] == "f"}
        mine = view(manifest, self.arch)
        cache: dict[str, bytes] = {}
        total = sum(e.get("s", 0) for e in mine.values() if e["t"] == "f") or 1
        done = 0
        foreign: set[str] = set()          # another CPU's binary from a device that doesn't tag them yet
        disk: dict[str, int] = {}          # settings keyfiles as written here (with this device's window state)
        try:
            entries = sorted(mine.items())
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
            if not self.still_quiet(target.app):
                raise SnapshotAborted("the app opened during the update; it applies at the next quiet point")
            for path, dump in (manifest.get("dconf") or {}).items():
                dconf_load(path, carry_window_state(dump, dconf_dump(path)))
            if place(folder) != where:
                raise SnapshotAborted("the app's folder was replaced during the update")
            # What never syncs (caches, locks, the app's own keyring file) stays as it was on this device, at any
            # depth: data/keyrings/default.keyring holds this device's sign-ins under its own portal secret.
            if folder.is_dir():
                self._carry_excluded(folder, staging, patterns=self.patterns_for(target))
            applied = {key: value for key, value in manifest.items() if not key.startswith("_")}
            for rel, size in disk.items():
                entry = dict(applied["files"][rel])
                entry.pop("ds", None)
                if size != entry["s"]:
                    entry["ds"] = size
                applied["files"] = {**applied["files"], rel: entry}
            base_id = (merged_with or manifest)["_snapshot"]
            base = applied if merged_with is None else {key: value for key, value in merged_with.items() if not key.startswith("_")}
            if foreign:
                # Not what the folder holds: left out of the base, so this device's own copy goes out tagged next time.
                base = {**base, "files": {rel: entry for rel, entry in base["files"].items() if rel not in foreign}}
            # Known before it is there: should this stop right after, or the folder go, its files aren't changes.
            coming = self._put_by(target, {**base, "_places": self._places(target, staging)}, base_id)
            if folder.is_dir():
                old = folder.parent / f".{folder.name}.luma-sync-old-{token}"
                os.rename(folder, old)
                os.rename(staging, folder)
                shutil.rmtree(old, ignore_errors=True)
            else:
                os.rename(staging, folder)
        except Exception:
            self._finish(target)
            raise
        finally:
            if root is not None:
                os.close(root)
        if self.local.get(f"hollow:app_data:{target.app}") is not None:
            self.local.put(f"hollow:app_data:{target.app}", [_inode(folder.parent), _inode(folder)])
        # The folder now holds exactly the manifest (mtimes included), so it becomes the base.
        self._keep_base(target, base, base_id)
        if coming is not None:
            coming.unlink(missing_ok=True)
        return {**applied, "files": {rel: entry for rel, entry in applied["files"].items() if rel not in foreign}}

    # -- conflicts
    def keep_version(self, target: Target, rel: str, source: Path, who: str) -> Path:
        if not safe_relative(rel):
            raise SnapshotAborted("a kept version names a path outside the app's folder")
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
            if not version.is_dir() or version.is_symlink():
                continue
            stamp, _, device = version.name.partition(" ")
            try:
                at = int(time.mktime(time.strptime(stamp, "%Y%m%d-%H%M")))
            except ValueError:
                at = int(version.stat().st_mtime)
            files = sorted(p.relative_to(version).as_posix() for p in version.rglob("*") if p.is_file() and not p.is_symlink())
            out.append({"label": version.name, "device": device, "at": at, "kept_until": at + VERSION_DAYS * 86400, "files": files[:50]})
        return sorted(out, key=lambda v: -v["at"])

    def use_version(self, target: Target, label: str) -> list[str]:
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
            if current.is_symlink():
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
                if version.stat().st_mtime < cutoff:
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
                had = (base or {}).get("_had") or {}
                if (base or {}).get("_new") and newest_r >= 0:
                    side = "remote"
                elif all(rf[r].get("h") in had.get(r, ()) for r in members if r in rf):
                    side = "local"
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
        if self.engine.zone(target.zone, create=False) is not None:
            self.engine.fetch(target.zone)
        _version, head = self.engine.get(target.zone, "head")
        self._turned_up(target)
        info = self.info(app)
        back = app in self.local.get("foreign:app_data", [])
        if back and quiet:
            self._adopt(target)
            info = self.info(app)
        if quiet:
            self._sent(target, None if back else head)
            info = self.info(app)
        base = self.base_manifest(target) if info.get("base") and info.get("owner") == target.owner else None
        base_id = (base.get("_base") or info["base"]) if base is not None else None     # its file names the snapshot since 2026-12
        remote_new = bool(head) and head["snapshot"] != base_id
        if not quiet:
            if remote_new:
                log.info("%s: newer state waits until the app closes", app)
            return self._state(app, "waiting" if remote_new else info.get("state", "synced"))
        if os.path.lexists(target.folder.parent) and not target.folder.parent.is_dir():
            log.info("%s: the disk its folder is on isn't there", app)
            return self._state(app, "waiting")
        self._finish(target)
        unread: list[str] = []
        here = quick_state(target.folder, self.patterns_for(target), unread)
        if (base is not None or head) and self._unreadable(base, unread):
            log.info("%s: its folder can't be read now", app)
            return self._state(app, "waiting")
        if base is not None and not target.folder.is_symlink():
            base = self._weigh(target, base, base_id, here)  # type: ignore[arg-type]
            base_id = base.get("_base") or base_id
            remote_new = bool(head) and head["snapshot"] != base_id
        if folder_bytes(target.folder, self.patterns_for(target)) > BUDGET and not info.get("large_ok"):
            return self._state(app, "over_budget")
        if remote_new and apps.newer_build(head, version, version_date):
            return self._state(app, "waiting_update")
        if back and base_id is None and not self._set_aside(target, head):
            return self._state(app, "local_only")
        opened_here = self.opened_since_sync(app)
        back = back and base_id is None         # what was here is set aside: only the account's copy counts
        local_new = not back and self.local_changed(target, base) or (target.kind == "flatpak" and portal_secrets.changed(self.engine, self.local, target))
        if target.kind == "flatpak" and not remote_new:
            # A sign-in can change without the folder changing (the keyring file never syncs).
            portal_secrets.restore(self.engine, self.local, target)
        if not local_new and not remote_new:
            if base is not None and base.get("_places") is None:
                self._keep_base(target, base, base_id)                  # an older version's: which folder it is
            self._returned(app, back)
            return self._state(app, "synced")
        if remote_new and not local_new:
            remote = self.remote_manifest(target, head)
            # Valet's restore row shows "180 of 410 MB": the size of what is being brought over.
            total = sum(e.get("s", 0) for e in remote["files"].values() if e["t"] == "f")
            self._set_progress(app, "restoring", 0.0, total=total)
            self.apply(target, remote, progress=lambda value: self._set_progress(app, "restoring", value))
            self._returned(app, back)
            log.info("%s: state from %s applied", app, head.get("device_name") or head.get("device"))
            if target.kind == "flatpak":
                portal_secrets.restore(self.engine, self.local, target)
            return self._state(app, "synced", from_device=head.get("device_name") or head.get("device"))
        for _attempt in range(3):
            if target.kind == "flatpak":
                portal_secrets.publish(self.engine, self.local, target)
            places = self._places(target)
            snapshot, manifest = self.snapshot(target, None if base_id == GONE else base_id, base, version_date, version)
            if not remote_new:
                self._sending(target, manifest, snapshot, places)
                if self.publish(target, snapshot, manifest):
                    self._keep_base(target, manifest, snapshot, places)
                    return self._state(app, "synced")
                _version, head = self.engine.get(target.zone, "head")
                remote_new = True
            remote = self.remote_manifest(target, head)  # type: ignore[arg-type]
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
            applied = self.apply(target, merged, local_keep=local_keep, merged_with={**remote, "_snapshot": head["snapshot"]})  # type: ignore[index]
            self._sending(target, applied, merged["_snapshot"])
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
            base_id, base = head["snapshot"], self.base_manifest(target)  # type: ignore[index]
            _version, head = self.engine.get(target.zone, "head")
            remote_new = bool(head) and head["snapshot"] != base_id
            if not remote_new:
                return self._state(app, "synced")
        return self._state(app, "waiting")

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
            self.set_info(target.app, base=old["base"], owner=target.owner)
            self._returned(target.app, True)

    def _set_aside(self, target: Target, head: dict | None) -> bool:
        """The folder was changed while another account was signed in. What isn't as this account left it is copied to the
        kept versions (Settings lists them for VERSION_DAYS), then the account's copy is applied over it. False while
        the account has no copy of this app: the folder stays as it is and isn't sent."""
        here = quick_state(target.folder, self.patterns_for(target))
        dconf = {path: dump for path in (dconf_paths(target.app) if target.kind == "flatpak" else []) if (dump := dconf_dump(path))}
        if not here and not dconf:
            if not target.folder.is_dir() or not os.listdir(target.folder):
                # Nothing at all: maybe a disk that isn't there now. The inodes tell when it is (_turned_up).
                self.local.put(f"hollow:app_data:{target.app}", [_inode(target.folder.parent), _inode(target.folder)])
            return True
        if not head:
            return False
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
                kept = folder / f"{time.strftime('%Y%m%d-%H%M%S')} settings {number}.dconf"
                kept.write_text(f"# dconf load {path}\n{dump}")
                kept.chmod(0o600)
        log.info("%s: changed while another account was signed in here; %d files kept as a version", target.app, len(changed))
        return True

    def _returned(self, app: str, back: bool) -> None:
        if back:
            self.local.put("foreign:app_data", [other for other in self.local.get("foreign:app_data", []) if other != app])
            self.local.delete(f"base:app:{app}")

    def _state(self, app: str, state: str, **extra) -> str:
        values = {"state": state, "progress": None, **extra}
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
