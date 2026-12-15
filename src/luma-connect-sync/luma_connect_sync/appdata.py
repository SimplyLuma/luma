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
import hashlib
import json
import os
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
from dataclasses import replace
from pathlib import Path

from . import appdata_records as records, apps, crypto, digests
from .startedover import habit, sqlite_changes
from .appdisk import sync_folder, sync_tree, which_file, write_note
from .account import SyncStateError
from .appstate import Act, covered, decide, Decision, DEVICE, EXCLUDED, State, UNREADABLE
from .appuse import later, parse as parse_use, UseLog
from .apptargets import (
    _matcher, allowed_dconf, carry_window_state, denied, excludes, flatpak_name, is_excluded, native_apps,
    native_folder, native_installed, NATIVE_OWNER, safe_link, safe_relative, SETTINGS_KEYFILES, SQLITE_SUFFIXES,
    strip_window_state, Target, TOP_ONLY
)
from .appfiles import (
    _bytes_key, _device_names, _inode, _names, _part_ok, _stat_key, AHEAD, apart, BLOCK, database_digest, ENOUGH, replaced_library, share, shares, shrunk_library,
    device_files, elf_arch, everything, LARGE, MANIFEST_PIECE, manifest_state, maybe_binary, open_beneath, open_folder,
    open_verified, PACK_LIMIT, passed_on, pieces, remove_tree, SnapshotAborted, state_of, travels, unit_of, Uploads, view, without
)
from .appjournal import Journal
from .appversions import Versions
from .oldplace import OLD_PLACE_DAYS, OldPlace
from .engine import Engine, LocalState
from .hub import HubError

MAX_FILE = 1024 ** 3             # a larger file is in the state by name, size and digest, and stays where it is
QUIET_SECONDS = 20
LOCKS = re.compile(r"(?i)\.?lock(file)?|journal|.*[-.](lock|lck|journal|wal|shm)|.*\.mdb-lock")
PLACE = 3                        # which place in the account app data uses; every device's list of apps says it (sync.py)
LINE = 40                        # how many states before it the account's state names: a device that was stopped finds its own


class NoRoomHere(Exception):
    """The state doesn't fit on this device's disk: (bytes needed, bytes free)."""


log = logging.getLogger("luma-connect-sync")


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


def dconf_paths(app: str) -> list[str]:
    return [path for path in sorted(allowed_dconf(app)) if dconf_dump(path)]


def dconf_dump(path: str) -> str:
    """"" = none. Settings that can't be read are no settings the person deleted: then nothing is synced this time."""
    try:
        return subprocess.run(["dconf", "dump", path], capture_output=True, text=True, timeout=20, check=True).stdout
    except FileNotFoundError:
        return ""                       # no dconf on this system
    except (OSError, subprocess.SubprocessError) as error:
        raise SnapshotAborted(f"the app's settings can't be read: {type(error).__name__}") from None


# ---------------------------------------------------------------- window state in an app's own settings (REVIEW row 14)


def dconf_state(path: str) -> str:
    return strip_window_state(dconf_dump(path))


def dconf_load(path: str, dump: str) -> None:
    subprocess.run(["dconf", "reset", "-f", path], capture_output=True, timeout=20, check=False)
    if dump.strip():
        subprocess.run(["dconf", "load", path], input=dump, text=True, capture_output=True, timeout=20, check=True)


# ---------------------------------------------------------------- manifest rules (review finding 4, L1, L3)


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


def check_manifest(target: Target, manifest: dict | bytes, here=(), snapshot: str | None = None) -> dict:
    """A state of this app as the account or this device has it, checked completely (appdata_records). ``here``: files of
    this device's own folder, which have no pieces yet."""
    try:
        return records.read_state(manifest, app=target.app, owner=target.owner, dconf=allowed_dconf(target.app) if target.kind == "flatpak" else (),
                                  here=here, snapshot=snapshot)     # type: ignore[return-value]
    except records.BadRecord as error:
        raise SnapshotAborted(str(error)) from None


# ---------------------------------------------------------------- opening files beneath the folder (review M3)


# ---------------------------------------------------------------- reading a folder


@contextlib.contextmanager
def _told():
    """What digests.py says, as the rest of this module says it."""
    try:
        yield
    except digests.Changed as error:
        raise SnapshotAborted(str(error)) from None
    except digests.Unreadable as error:
        raise UnreadableHere(error.errno or errno.EACCES, f"{records.shown(error.rel)} can't be read", error.rel) from None


class UnreadableHere(PermissionError):
    """A part of the app's folder that can't be read (``filename``): the folder is held whole until it can be."""


class TooMuchHere(SnapshotAborted):
    """A folder with more in it, or deeper, than any app's data: "levels" | "entries"."""


def walk(folder: Path, patterns: list[str], left: dict[str, str] | None = None, beside: list[str] | None = None):
    """(relative path, lstat) for everything that may sync, in a stable order. Never follows a symlink.

    An excluded folder is never entered, so each entry checks only its own name (and its path at that depth).
    ``left`` collects what it can't take along: {path: "large" | "unreadable" | "link"}, a link being one that
    leaves the folder: every device drops those from a manifest (check_manifest). ``beside`` collects the folders that
    never sync."""
    if folder.is_symlink() or not folder.is_dir():
        return
    try:
        yield from digests.walk(folder, _matcher(patterns).one, safe_link, left, beside, largest=MAX_FILE)
    except digests.TooMuch as error:
        raise TooMuchHere(error.reason) from None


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


def folder_bytes(folder: Path, patterns: list[str]) -> int:
    return sum(info.st_size for _rel, info in walk(folder, patterns) if stat.S_ISREG(info.st_mode))


# ---------------------------------------------------------------- a manifest as the state the rule sees (appstate.py)


# ---------------------------------------------------------------- uploads: spooled, checked in one batch, sent in random order


# ---------------------------------------------------------------- the sync of one app


def _arrived(manifest: dict, folder: Path) -> dict:
    """A chosen version as it is in the folder: a large file it waited for and that came back is held. Deleted after that, it is deleted."""
    return {**manifest, "files": {rel: {key: value for key, value in entry.items() if key != "wanted"}
                                  if entry.get("wanted") and (folder / rel).is_file() and not (folder / rel).is_symlink() else entry
                                  for rel, entry in manifest["files"].items()}}


class AppData(Journal, Versions, OldPlace):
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
        self.digests = digests.Digests(self.root / "digests.db")
        self._uses = 0
        self.use_log = UseLog(local, device)        # appuse_source.py tells it, the Hub's answers give it the time
        engine.hub.on_time = self.use_log.server_time
        self.still_quiet: Callable[[str], bool] = lambda app: True    # the service sets this from its watcher
        self.changed: Callable[[str], None] = lambda app: None        # something overview(), versions() or devices() says
        self.device_globs: Callable[[str], list[str]] = lambda app: []          # what the app keeps here (SetDeviceFiles)
        self.older_luma: Callable[[], bool] = lambda: True          # whether a device of the account may still use the old place
        self.older_devices: Callable[[], list[str]] = lambda: []    # the names of those that are known to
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
        if "folder" in values:
            info["folder_of"] = info.get("base")
        self.local.put(f"app:{app}", info)
        return info

    @staticmethod
    def _folder_noted(info: dict) -> int | None:
        """The folder synced last, if it was noted with the state synced last: an earlier version, run in between, makes
        new ones and doesn't note them. "old:": the same state, after the app moved to its new place in the account."""
        of, base = (str(info.get(key) or "").removeprefix("old:") for key in ("folder_of", "base"))
        return info.get("folder") if of == base else None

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
        known = habit(view(self.base_manifest(target), self.arch), view(manifest, self.arch))
        write_note(self._manifest_path(target), json.dumps(manifest))
        self.set_info(target.app, **({"habit": known} if known else {}), base=snapshot, own=snapshot, back=None, owner=target.owner, folder=_inode(target.folder), next=None)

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
        if here and (self._folder_noted(info) in (None, here) or info.get("empty") == here):
            return False
        self.set_info(target.app, empty=here)
        return True

    def _made_anew(self, target: Target, head: dict | None, base: dict) -> tuple[str | None, dict | None]:
        """The folder is gone and the settings (dconf) aren't, they lie elsewhere. The account's state is put there; settings
        changed here since the common state stay and go out, unless others changed them, too: then both are kept."""
        look, common = self.look(target, None), base.get("dconf") or {}
        remote = self.remote_manifest(target, head) if head else None
        if remote is None or any(entry["t"] != "d" for entry in view(look, self.arch).values()) or look["left_out"] or \
                self._decide(target, None, look, remote).act is not Act.TAKE:
            return self.info(target.app).get("base"), None
        changed, there = look["dconf"] != common, remote.get("dconf") or {}
        if changed and there != common:
            if look["dconf"] != there:
                self._keep_as_it_was(target, base, look, remote, head)      # type: ignore[arg-type]
            self.local.delete(f"merged:{target.app}")
            changed = False
        self._take(target, head, {**remote, "dconf": look["dconf"]} if changed else remote, look, remote if changed else None)     # type: ignore[arg-type]
        self.set_info(target.app, line=head.get("line") or [], **({} if changed else {"use_synced": self._uses}))       # type: ignore[union-attr]
        return self.info(target.app)["base"], self.base_manifest(target)

    def _keep_as_it_was(self, target: Target, base: dict, look: dict, remote: dict, head: dict) -> None:
        """Keep this device's state while its folder is missing. That is no change to the files, so its state is the files as
        they were synced last with the settings as they are now. Where those files are nowhere any more: with the account's, if
        both can be combined, else the settings alone, and the version says so ("part")."""
        zone = self.engine.zone(target.zone)["zone"]                        # type: ignore[index]

        def with_settings(files: dict) -> dict:
            out = {key: value for key, value in files.items() if not key.startswith("_")} | {key: look[key] for key in ("dconf", "device", "used")} | \
                {"created": int(time.time()), "parent": base.get("state") or "", "state": ""}
            return {**out, "state": state_of(out, None).id}                 # type: ignore[union-attr]
        mine = with_settings(passed_on(base))                               # type: ignore[arg-type]
        if gone := self.engine.missing(zone, sorted(pieces(mine))):         # others changed these files since, and nobody here did
            again = self._without_gone(mine, gone, remote)
            mine = again if again["state"] == mine["state"] else with_settings(remote) \
                if self._decide(target, base, mine, remote).act is Act.COMBINE else look
        for _attempt in range(3):
            at, now = self._head(target.zone)
            if self._sweeping(now) or (now or {}).get("snapshot") != head["snapshot"]:
                break
            self._keep_state(target, self.store_manifest(zone, mine, None), winner=head.get("device_name", ""), notice=bool(look["used"]))
            if self._steady(target, at, mine["state"]):
                return
        raise SnapshotAborted("the account changed meanwhile")

    @staticmethod
    def _above(target: Target) -> list[int] | None:
        """The folder the app's is in, and its disk."""
        with contextlib.suppress(OSError):
            info = os.stat(target.folder.parent)
            return [info.st_ino, info.st_dev]
        return None

    def _to_be_made(self, target: Target) -> bool:
        """No disk is missing, the folder alone is: it was deleted, and the app, installed here, makes it at its first start."""
        return not os.path.lexists(target.folder) and (above := self._above(target)) is not None and \
            above == self.info(target.app).get("above") and target.app in targets(self.device)

    def local_changed(self, target: Target, base: dict | None) -> bool:
        dconf = dconf_paths(target.app) if target.kind == "flatpak" else []
        if base is None:
            return bool(quick_state(target.folder, self.patterns_for(target))) or any(dconf_dump(p) for p in dconf)
        if base.get("chosen"):
            return True                         # a version the person chose here, not sent yet
        left: dict[str, str] = {}
        here, there, account = quick_state(target.folder, self.patterns_for(target), left), manifest_state(base, self.arch), view(base, self.arch)
        # A file too large to travel belongs to the state, too (look()), but for those that stay here only.
        large = {unit_of(rel) for rel, why in left.items() if why == "large" and rel not in apart(self.local, target.app)} \
            - set(self.info(target.app).get("unseen") or ())
        for rel in self.left_out(target, there):
            if unit_of(rel) not in large:
                here.pop(rel, None), there.pop(rel, None)
        for rel in (rel for rel, why in left.items() if why == "large" and unit_of(rel) in large):
            info = os.lstat(target.folder / rel)
            here[rel] = ["f", *_stat_key(info)]
            if rel in account and (self._known(target.folder, info) or {}).get("h") == account[rel].get("h"):
                if account[rel].get("wanted"):
                    return True                     # the others wait for it
                there[rel] = here[rel]              # the same bytes, whoever brought them
        if self.info(target.app).get("given_up"):
            return True
        for rel, entry in account.items():
            if entry.get("large") and (entry["large"] != self.device or entry.get("wanted")) and rel not in here:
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
        if (base or {}).get("chosen"):
            base = {**passed_on(base), "state": base.get("state")}      # type: ignore[dict-item,union-attr]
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
                        "merged": look["merged"], "tied": look["tied"],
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
        body = records.write_state(clean)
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

    def publish(self, target: Target, snapshot: str, manifest: dict, notice: bool = False) -> bool:
        """The one place where a state becomes the account's. What it replaces is kept first wherever it held anything this one
        lacks (45 a): the head, or before the first state in the new place, the old place's (decision 1). ``notice``: the person
        hears of it (45 b); else it is kept automatically."""
        head = {"snapshot": snapshot, "parent": manifest.get("_parent"), "manifest": manifest["_blobs"], "device": self.device,
                "owner": target.owner, "device_name": self.device_name, "created": manifest["created"],
                "version_date": manifest.get("version_date", 0), "version": manifest.get("version", ""), "state": manifest.get("state", ""), "old": self.info(target.app).get("old"),
                "since": self.info(target.app).get("since_new") or self.now(),
                "bytes": travels(manifest)}
        if last := self._head(target.zone)[1]:
            head["line"] = [last["snapshot"], *(last.get("line") or [])][:LINE]
            self._keep_replaced(target, last, manifest, notice)
            self._keep_served(target, last, manifest, notice)
        elif old := self._old_copy(target):
            self._keep_replaced(target, old, manifest, notice, target.old_zone)
        self._note(target, manifest, snapshot, _inode(target.folder), self._uses, sent=True)
        ok, _current = self.engine.save(target.zone, "head", head)
        return ok

    def remote_manifest(self, target: Target, head: dict, label: str | None = None) -> dict:
        if head.get("owner") != target.owner:
            raise SnapshotAborted("the snapshot belongs to another publisher of this app")
        there = self.engine.zone(label or target.zone, create=False)
        if there is None:
            raise SnapshotAborted("the account doesn't have this app's place any more")
        zone = there["zone"]
        pieces = head.get("manifest") or []
        if not all(isinstance(p, list) and len(p) == 2 and _part_ok(p + [0, 0]) for p in pieces) or len(pieces) > 64:
            raise SnapshotAborted("the snapshot's manifest list is malformed")
        body = b"".join(self.engine.get_blob(zone, blob) for blob, _generation in pieces)
        manifest = check_manifest(target, body, snapshot=head["snapshot"])
        manifest["_snapshot"] = head["snapshot"]
        return self._judged(manifest)       # type: ignore[return-value]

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

    def _second(self, root: int, twin: str, staging: Path, rel: str, entry: dict) -> None:
        """A file that is in the folder under another name, too: each gets its own, the app may write in either."""
        path = staging / rel
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.parent.resolve() != staging.resolve() / Path(rel).parent:
            raise SnapshotAborted("the manifest would write through a symlink")
        with _told(), os.fdopen(open_beneath(root, twin), "rb") as reader, open(path, "xb") as writer:
            digests.copy_open(reader.fileno(), writer.fileno(), entry["h"])
        os.chmod(path, int(entry["m"]) & 0o777)
        os.utime(path, ns=(entry["mt"], entry["mt"]))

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
        aside = {rel: entry for rel, entry in here_now.items() if entry.get("large") == self.device and not entry.get("wanted") and mine.get(rel, {}).get("h") != entry["h"]} \
            if manifest.get("v") == 3 else {}
        units = {unit_of(rel) for rel in aside}
        stay = {rel for rel in stay if unit_of(rel) not in units}
        cache: dict[str, bytes] = {}

        def unchanged(rel: str, entry: dict) -> bool:
            here = current.get(rel)
            return here is not None and stat.S_ISREG(here.st_mode) and bool(
                (here_now.get(rel, {}).get("h") == entry["h"] and manifest_state({"files": {rel: here_now[rel]}})[rel][1:] == _stat_key(here))
                or (local_keep and rel in local_keep)
                or (known.get(rel, {}).get("h") == entry["h"] and [known[rel].get("ds", known[rel]["s"]), known[rel]["mt"], known[rel]["m"]] == _stat_key(here)))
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
            if (refused := digests.refused_name(folder.parent, mine)) is not None:
                raise digests.NameRefused(refused)
            same = {rel for rel, entry in entries if entry["t"] == "f" and unchanged(rel, entry)}
            with _told():
                digests.copy_tree(folder, staging, {rel: digests.Same(current[rel], int(mine[rel]["m"]) & 0o777, mine[rel]["mt"]) for rel in same}, self.digests) \
                    if same else None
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
                if rel in same:
                    if rel in SETTINGS_KEYFILES:
                        disk[rel] = path.stat().st_size
                    done += entry["s"]
                    continue
                if "p" not in entry:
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
                if rel in SETTINGS_KEYFILES and here is not None and stat.S_ISREG(here.st_mode) and root is not None:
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
                if rel not in SETTINGS_KEYFILES:
                    with open(path, "rb") as reader:
                        self.digests.made(reader.fileno(), entry["h"])      # the next look doesn't read it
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
                elif entry.get("large") and rel not in stay and (entry.get("wanted") or entry["large"] == self.device) and here_now.get(rel, {}).get("h") != entry["h"] and \
                        (twin := next((name for name, one in here_now.items() if one.get("large") == self.device and one["h"] == entry["h"] and (folder / name).is_file()), None)) and \
                        shutil.disk_usage(folder.parent).free > total + entry["s"]:
                    self._second(root, twin, staging, rel, entry)       # type: ignore[arg-type]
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
            settings = {path: "" for path in (dconf_paths(target.app) if target.kind == "flatpak" else [])} | (manifest.get("dconf") or {})
            if settings:                        # what the state has none of goes here, too
                self.set_info(target.app, settings=[staging.stat().st_ino, settings])
            if account and account.get("chosen"):
                account = {**account, "chosen": _arrived(account["chosen"], staging)}
            self._note_next(target, staging, manifest, account, foreign)
            sync_tree(staging)                  # before it is seen: a name without its contents would be read as a change
            sync_tree(self.root / "manifests")
            if folder.exists():
                old = folder.parent / f".{folder.name}.luma-sync-old-{secrets.token_hex(4)}"
                self.set_info(target.app, swap=[old.name, staging.stat().st_ino, whole])
                os.rename(folder, old)
                os.rename(staging, folder)
                sync_folder(folder.parent)
                self._settings(target)
                self._finish(target, old, whole)
                self._tidy_large(target)
            else:
                os.rename(staging, folder)
                sync_folder(folder.parent)
                self._settings(target)
        except BaseException:
            if staging.is_dir():
                remove_tree(staging)
            self._recover(target)
            raise
        finally:
            if root is not None:
                os.close(root)
            self.digests.flush()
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
                                     "files": {rel: as_here(rel, entry) for rel, entry in account["files"].items() if rel not in foreign},
                                     **({"chosen": _arrived({key: value for key, value in applied.items() if key != "chosen"}, folder)} if account.get("chosen") else {})},
                            account["_snapshot"])
        return applied

    # -- large files of states that aren't in use

    # -- conflicts

    # -- the folder and the account as states (appstate.py)
    def now(self) -> int:
        """Seconds, by the Hub's clock when this device has measured it and its own agrees within a day; else by its own."""
        return int(self.use_log.now() / 1000) if self._clocks_agree() else int(time.time())        # type: ignore[operator]

    def _clocks_agree(self) -> bool:
        at = self.use_log.now()
        return at is not None and abs(at / 1000 - time.time()) < 86400

    def _moment(self) -> int:
        """Seconds, for what others compare: the Hub's clock, also where this device's own is another."""
        at = self.use_log.now()
        return int(at / 1000) if at is not None else int(time.time())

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
        return common if own is None or later(parse_use(own), parse_use(common)) == -1 else own

    def _judged(self, manifest: dict | None) -> dict | None:
        """A state with its time of use only where it can be one: not ahead of the Hub's time now. Never by this device's
        clock, so that every device judges alike; without any time of the Hub, none is known."""
        used, now = (manifest or {}).get("used"), self.use_log.now()
        if not isinstance(used, dict) or type(used.get("at")) is not int or now is not None and used["at"] <= now + AHEAD * 1000:
            return manifest
        return {**manifest, "used": {**used, "at": None}}        # type: ignore[dict-item]

    def look(self, target: Target, base: dict | None) -> dict:
        """The app's folder as a manifest without pieces: what it holds, by digest, and what is left out and why."""
        folder = target.folder
        common, base = base, passed_on(base)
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
        moved = self._folder_noted(self.info(target.app)) not in (None, _inode(folder))
        files: dict[str, dict] = {}
        reasons: dict[str, str] = {}
        for rel in stay:
            if rel in account and unit_of(rel) not in large and (account[rel]["t"] != "l" or safe_link(rel, account[rel]["to"])):
                files[rel] = dict(account[rel])             # as the account has it; a file too large here is as it is here, with its -wal or without
            if left.get(rel) != "large" and (rel in account or left.get(rel) in ("unreadable", "device")):
                reasons[rel] = {"unreadable": UNREADABLE, "device": DEVICE}.get(left.get(rel, ""), EXCLUDED)
        reasons.update({rel: DEVICE for rel in _device_names(account, self.device_globs(target.app)) if rel in stay})
        reasons.update({rel: UNREADABLE for rel, why in left.items() if why == "unreadable"})
        given_up = set(self.info(target.app).get("given_up") or ())
        for rel, entry in account.items():
            if entry.get("large") and rel not in here and rel not in stay and (entry["large"] != self.device or moved or entry.get("wanted")) and \
                    not (entry.get("wanted") and entry["h"] in given_up):
                files[rel] = {**entry, **({"wanted": True} if entry["large"] == self.device else {})}       # it is on another device only: nobody deleted it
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
        heads: dict[str, bytes] = {}
        contents: dict[str, list] = {}          # databases: [what is in it, which file it is, some of its rows, how many, changes counted, size]
        root = open_folder(folder) if regular else None
        try:
            for rel, info in sorted(regular.items()):
                found = self._read_file(root, rel, info)        # type: ignore[arg-type]
                entry = {"t": "f", "s": found.size, "mt": info.st_mtime_ns, "m": stat.S_IMODE(info.st_mode), "h": found.h}
                if found.size != info.st_size:
                    entry["ds"] = info.st_size
                if maybe_binary(rel, info.st_mode) and elf_arch(found.head):
                    entry["arch"] = self.arch
                if unit_of(rel) in large:
                    entry["large"] = self.device
                files[rel], heads[rel] = entry, found.head
        finally:
            self.digests.flush()                # what was read isn't read again, also if this pass ends here
            if root is not None:
                os.close(root)
        for rel in digests.database_files(heads):
            files[rel]["k"] = "db"
            if unit_of(rel) != rel and unit_of(rel) in regular:
                continue
            members = [rel, *(rel + suffix for suffix in SQLITE_SUFFIXES if rel + suffix in regular)]
            content, sample, count = None, None, 0
            if not any(files[member].get("large") for member in members):       # too large to read: by its bytes
                content, sample, count = self._read_database(folder, rel, {member: regular[member] for member in members})
            old = account.get(rel) or {}
            if not content and old.get("c") and [(account.get(m) or {}).get("h") for m in members if not m.endswith("-shm")] == [files[m]["h"] for m in members if not m.endswith("-shm")]:
                content = old["c"]          # the same bytes, only too costly to read here: no change
            content = content or hashlib.sha256("+".join(files[m]["h"] for m in members if not m.endswith("-shm")).encode()).hexdigest()
            files[rel]["c"] = content
            contents[rel] = [content, which_file(folder / rel), sample, count, sqlite_changes(heads[rel]), regular[rel].st_size]
        arch_files = {arch: dict(rows) for arch, rows in ((base or {}).get("arch_files") or {}).items() if arch != self.arch}
        if own := {rel: entry for rel, entry in files.items() if entry.get("arch") == self.arch}:
            arch_files[self.arch] = own
        out = {"v": 3, "app": target.app, "owner": target.owner, "device": self.device, "files": files, "arch_files": arch_files,
               "left_out": reasons, "used": self._latest(*((self._judged({"used": used}) or {}).get("used") for used in (self.last_use(target.app), (common or {}).get("used")))),
               "dconf": {path: dconf_state(path) for path in (dconf_paths(target.app) if target.kind == "flatpak" else [])}}
        # What the app merged here (Merged) is in this state; other devices aren't offered it once they have it.
        out["merged"] = list(dict.fromkeys([*((common or {}).get("merged") or []), *(self.local.get(f"merged:{target.app}", []) if base else [])]))[-200:]
        # Files beside a lock, a journal or a write-ahead file may be parts of one database, whatever its format.
        out["tied"] = [above for above in sorted({rel.rpartition("/")[0] for rel, entry in files.items() if entry["t"] != "d"})
                       if any(LOCKS.fullmatch(name) for name in _names(folder / above))][:1000]
        out["_rows"] = contents
        if common is not None:
            self._remember_rows(target, common, out, moved)
        out["emptied"] = "unreadable" not in left.values() and (
            self._emptied(target, common, here, [*beside, *left]) or bool(given_up) and not any(entry["t"] != "d" for entry in files.values()) and
            all(entry["t"] == "d" or bool(entry.get("wanted")) and entry["h"] in given_up for entry in account.values()))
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
            return bool((base or {}).get("emptied")) and self._folder_noted(info) == inode
        if info.get("emptied") == inode:
            return True
        opened, wiped = float(self.local.get(f"opened:{app}", 0) or 0), info.get("wiped")
        if inode == self._folder_noted(info) and not set(info.get("beside") or ()) - set(beside) and self._ran(app) and (
                not wiped or opened <= wiped + QUIET_SECONDS * 2):       # the watcher may tell of the close a moment later
            self.set_info(app, emptied=inode, wiped=None)
            return True
        if not wiped:
            self.set_info(app, wiped=time.time())
        return False

    def _decide(self, target: Target, base: dict | None, look: dict, remote: dict | None, old_place: bool = False) -> Decision:
        base, look, remote = self._judged(base), self._judged(look), self._judged(remote)       # type: ignore[assignment]
        known: dict[str, str] = {}
        own = {path.name for path in self._large_place(target).glob("*")}
        for manifest in (base, look, remote):
            rows = view(manifest, self.arch)
            known.update({_bytes_key(rows, rel): entry["c"] for rel, entry in rows.items() if entry.get("c")})
        before, ours = (state_of(manifest, self.arch, here=self.device, known=known, own=own, judged=True) for manifest in (base, look))
        theirs = state_of(remote, self.arch, known=known, own=own, judged=True)      # also its own large file may be gone here: it can't come back from the account
        return decide(before, ours, theirs or State(""), app_open=False, old_place=old_place)

    def _read_file(self, root: int, rel: str, info: os.stat_result) -> digests.Digest:
        """A file's digest, read only if it isn't known yet; of settings, without where windows were."""
        def strip(data: bytes) -> bytes:
            return strip_window_state(data.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape")
        with _told():
            return self.digests.file(root, rel, info, change=strip if rel in SETTINGS_KEYFILES else None)

    def _known(self, folder: Path, info: os.stat_result) -> dict | None:
        """What was read in a file that is as it was then."""
        fd = open_folder(folder)
        try:
            self.digests.system(fd)
            return self.digests.get(info, "file")
        finally:
            os.close(fd)

    def _read_database(self, folder: Path, rel: str, members: dict[str, os.stat_result]) -> tuple[str | None, list[str] | None, int]:
        """(what is in it, some of its rows, how many it has), or None for both where that can't be told: then its bytes count."""
        root = open_folder(folder)
        try:
            with _told():
                found = self.digests.database(root, rel, members)
        except PermissionError:
            return None, None, 0
        finally:
            os.close(root)
        if found.why == digests.NO_ROOM:
            raise OSError(errno.ENOSPC, "no room to read a database")
        return (found.digest, list(found.sample), found.rows) if found.digest else (None, None, 0)

    def _rows(self, target: Target) -> dict[str, list]:
        """The databases of the common state, when they were last seen here as they are in it: {rel: [content, which file, sample, rows, changes, size]}."""
        try:
            return json.loads(self._manifest_path(target).with_suffix(".rows").read_text())
        except (OSError, ValueError):
            return {}

    def _remember_rows(self, target: Target, base: dict, look: dict, moved: bool) -> None:
        """Notes the databases of the common state, and which of them the app saves as a new file ("renews": the contents of the
        first two seen, or True and one that proves it). Only a library that goes on shows that: in the same folder, with
        nothing else missing. No app that begins anew has all the known rows in the new file; anything else has to be seen
        twice, and says nothing when the app writes into its file after the first."""
        account, contents, was, now = view(base, self.arch), look["_rows"], self._rows(target), {}
        renews = {rel: list(seen) for rel, seen in (self.info(target.app).get("renews") or {}).items() if rel in account}
        goes_on = not moved and not self._gone(base, look)[0]
        for rel, entry in account.items():
            if entry.get("c") and rel in contents and contents[rel][0] == entry["c"]:
                now[rel] = contents[rel]
            elif rel in was and was[rel][0] == entry.get("c"):
                now[rel], here = was[rel], contents.get(rel)            # the app wrote since: into this file, or as a new one
                if here and here[1] == was[rel][1] and len(renews.get(rel, ())) < 2:
                    renews.pop(rel, None)
                elif here and goes_on and 2 * here[3] > was[rel][3] and len(seen := renews.setdefault(rel, [])) < 2 and here[0] not in seen:
                    if here[3] >= was[rel][3] and here[2] and share(was[rel][2], here[2]) == 1:
                        seen[:] = [True, here[0]]
                    elif here[3] >= was[rel][3] or was[rel][3] >= ENOUGH:
                        seen.append(here[0])
        if renews != (self.info(target.app).get("renews") or {}):
            self.set_info(target.app, renews=renews)
        if now != was:
            write_note(self._manifest_path(target).with_suffix(".rows"), json.dumps(now))

    def _ran(self, app: str) -> bool:
        """Whether the app ran here since this device synced it last."""
        opened, info = float(self.local.get(f"opened:{app}", 0) or 0), self.info(app)
        return bool(opened) and opened >= float(info.get("last_synced") or 0) or self.use_log.count(app) != (info.get("use_synced") or 0)

    def _gone(self, base: dict, look: dict) -> tuple[list[str], list[str], int]:
        """What of the common state isn't in the folder any more, not under another name either; what is another file now;
        and how many it had."""
        was, now = view(base, self.arch), view(look, self.arch)

        def what(rows: dict[str, dict], rel: str) -> set[str]:
            entry = rows[rel]       # a database's own file says nothing without its log
            return {"l:" + entry["to"]} if entry["t"] == "l" else {entry["c"], _bytes_key(rows, rel)} if entry.get("c") else {entry["h"]}
        files = {rel: entry for rel, entry in was.items() if entry["t"] != "d" and (unit_of(rel) == rel or unit_of(rel) not in was)}
        have = {one for rel, entry in now.items() if entry["t"] != "d" for one in what(now, rel)}
        there = {rel for rel in files if rel in now and now[rel]["t"] != "d"}
        return ([rel for rel in files if rel not in there and not what(was, rel) & have],
                [rel for rel in there if not what(was, rel) & what(now, rel)], len(files))

    def _libraries(self, target: Target, base: dict, look: dict) -> set[str]:
        """What became of the databases of the common state: the words of replaced_library(). A reset app may keep its
        settings, cookies and logs, so nothing but the database says it."""
        now, was, renews = look.get("_rows") or {}, view(base, self.arch), self.info(target.app).get("renews") or {}
        rows = {rel: row for rel, row in self._rows(target).items() if rel in was and row[0] == was[rel].get("c")}
        return {replaced_library([*row, renews.get(rel)], now[rel], sum(one[3] for one in rows.values())) for rel, row in rows.items() if rel in now and now[rel][0] != row[0]}

    def _tells(self, target: Target, base: dict, look: dict) -> bool:
        """Whether the person hears that the account's state was replaced (45 b): most of the files or of a database are gone. It
        is kept in any case where it held something the new one lacks (publish)."""
        gone, libraries = self._gone(base, look), self._libraries(target, base, look)
        return 2 * len(gone[0]) > gone[2] and not look["emptied"] or bool(libraries & {"most", "anew", "small"}) or shrunk_library(view(base, self.arch), view(look, self.arch))

    def _fresh(self, target: Target, base: dict, look: dict) -> bool:
        """Whether the app began anew here (installed again, reset): then nobody deleted what the folder lacks, and there is
        no common state. In another folder than was synced last, everything of that state has to be there, or a database
        with every row of its (what an app puts into a new library is in both: some of the rows prove nothing). In the same
        one: a database says so by itself (replaced_library), whatever other files stayed; one with few rows only if nothing
        else is as it was, and where most of its rows are still there, if files are gone, too; or most of the files are gone
        while the app didn't run; an empty one has its own rule (_emptied)."""
        base = base.get("given") or base.get("chosen") or base          # what the folder was given last
        gone, changed, count = self._gone(base, look)
        moved = self._folder_noted(self.info(target.app)) not in (None, _inode(target.folder))
        changed = [rel for rel in changed if rel not in SETTINGS_KEYFILES or moved and count == 1]     # settings say it only where they are all there was
        if not gone and not changed or not moved and not any(entry["t"] != "d" for entry in view(look, self.arch).values()):
            return False
        if not moved:
            libraries = self._libraries(target, base, look)
            few = bool(libraries & {"small", "tiny"} or gone and "less" in libraries)
            return "anew" in libraries or few and len(gone) + len(changed) >= count or 2 * len(gone) > count and not self._ran(target.app)
        now, rows = look.get("_rows") or {}, self._rows(target)
        return bool(gone) or any(not (now.get(rel) and rows.get(rel) and rows[rel][2] and shares(rows[rel][2], now[rel][2], 1)) for rel in changed)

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
        except UnreadableHere as error:
            raise SyncStateError("failed", str(error.strerror)) from None
        except HubError as error:
            if error.code != "quota":
                raise
            raise SyncStateError("no_room", "There is no room in your account.") from None
        except OSError as error:
            if error.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise
            raise SyncStateError("no_room", "There is no room on this device.") from None

    # -- pieces no state needs any more

    def _steady(self, target: Target, at: int, state: str = "") -> bool:
        """Whether the account's state is still the one seen before ``state`` was kept: no sweep began since, so every piece
        of it is there and stays. Otherwise it is kept once more, and one that lacks pieces goes."""
        self.engine.fetch(target.zone)
        if self._head(target.zone)[0] == at:
            return True
        if state and self.engine.get(target.zone, f"version:{state}")[1] and not self._sweeping(self._head(target.zone)[1]) \
                and not self._readable(target, state):
            self.engine.save(target.zone, f"version:{state}", None)
        return False

    # -- what Luma's own pages show

    # -- for apps that merge by themselves

    # -- one app, start to finish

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
        with contextlib.suppress(OSError, sqlite3.Error, SnapshotAborted):
            base = self.base_manifest(target) if info.get("base") and info.get("owner") == target.owner else None
            if self.engine.behind(target.zone) or self.local_changed(target, base):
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
            except digests.NameRefused as error:
                return self._hold(target, "name-refused", what=records.shown(error.rel))
            except TooMuchHere as error:
                return self._hold(target, "too-much", what=str(error))
            except UnreadableHere as error:
                return self._hold(target, "unreadable", path=records.shown(error.filename or "."))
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
        free = {"free": left} if (left := records.read_room(self.account_state())) is not None else {}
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
            try:
                self.engine.fetch(label)
            except HubError as error:
                if error.code != "zone_unknown" or label == target.zone:
                    raise
                self.engine.local.forget_zone(self.engine.zone_id(label))       # another device emptied it meanwhile
                self.engine.refresh_zones()
        try:
            self._zone(target).stop()
        except records.BadRecord as error:
            raise SnapshotAborted(str(error)) from None
        again = self._again(target)
        rows = self.engine.all(target.zone)
        shown = hashlib.sha256(json.dumps(sorted((name, version) for name, (version, _value, _writer) in rows.items() if name != "head")).encode()).hexdigest()[:16]
        if shown != self.info(app).get("shown"):
            self.set_info(app, shown=shown)
            self.changed(app)                   # a version was kept, seen or deleted somewhere
        if quiet:
            self._settle(target)
        head = self._head(target.zone)[1]
        if self.use_log.waiting(app):
            self.engine.refresh_zones()             # any answer of the Hub after the use gives it its time
        self._turned_up(target)
        back = app in self.local.get("foreign:app_data", [])
        if back and quiet:
            self._note_left(target, True)
            self._adopt(target)
        info = self.info(app)
        base_id = info.get("base") if info.get("owner") == target.owner else None
        newest = head if head and head["snapshot"] != base_id else self._old_head(target, head)
        if not quiet:
            used = self.use_log.count(app) != (info.get("use_synced") or 0)
            self._unsent(target, used)
            return self._state(app, "waiting", reason="app-open") if newest or used or again or not base_id or self.local_changed(target, self.base_manifest(target)) \
                else info.get("state", "synced")
        if newest and apps.newer_build(newest, version, version_date):
            return self._state(app, "waiting_update", reason="update")
        aside = self._set_aside(target, head or self._old_copy(target)) if back and base_id is None else None
        if back and base_id is None and aside is None:
            if flatpak:                         # its sign-ins are compared by themselves (portal_secrets.kept_apart)
                portal_secrets.restore(self.engine, self.local, target)
                if portal_secrets.changed(self.engine, self.local, target):
                    portal_secrets.publish(self.engine, self.local, target)
            return self._state(app, "local_only")
        base = self.base_manifest(target) if base_id else None
        if base and self._away(target, base):
            if not self._to_be_made(target):
                return self._hold(target, "missing-folder", "waiting")
            anew = True                         # installed again and not opened yet: the account's state comes ahead of the first start
        else:                                   # another folder, and still empty: new here, so the account's state comes back
            anew = bool(base) and self.info(app).get("empty") is not None and not any(True for _ in walk(target.folder, self.patterns_for(target)))
        if not back:
            self._note_left(target, False)
        if flatpak and not newest:
            portal_secrets.restore(self.engine, self.local, target)     # a sign-in can change without the folder changing
        if flatpak and not (back and base_id is None) and portal_secrets.changed(self.engine, self.local, target):
            portal_secrets.publish(self.engine, self.local, target)
        if back and base_id is None:            # what was here is set aside: only the account's copy counts
            if head:
                self._take(target, head, self.remote_manifest(target, head), aside, None)
            elif old := self._old_copy(target):
                self._take_old(target, old, aside)
            self._returned(app, back)
            return self._state(app, "synced", reason="", from_device=(head or {}).get("device_name", ""))
        if anew:
            base_id, base = self._made_anew(target, head, base)     # type: ignore[arg-type]
        for _attempt in range(6):
            info, label = self.info(app), target.zone
            at, head = self._head(target.zone)
            fresh_head = bool(head) and head["snapshot"] != base_id
            if base and base_id == f"old:{info.get('old')}":
                base = self.base_manifest(target)
            unseen = {unit for unit in info.get("unseen") or ()} if base else set()
            if unseen:                          # what others put where this device had a file of its own never arrived here
                unseen -= {unit_of(rel) for rel in self.left_out(target, view(base, self.arch))}
                base = without(base, unseen)    # type: ignore[arg-type]
            look = self.look(target, base)
            began = bool(base) and self._fresh(target, base, look)       # type: ignore[arg-type]
            if began and info.get("taken_back") == base_id and not fresh_head:
                began = False                   # 45 c, k: taken back once; the same again, nothing synced since, goes out without another notice
            if began:
                self.local.delete(f"merged:{app}")      # that was in the folder that is gone
                base, look = None, self.look(target, None)
            elif base:
                was, base = base, self._common(target, base_id, base, head, look)
                fresh_head = fresh_head or bool(head) and base is not was       # what both had isn't what the account has now
            remote = self.remote_manifest(target, head) if head and (fresh_head or unseen or base is None) else base if head else None
            if any(entry.get("large") and not entry.get("wanted") and entry["h"] in (info.get("given_up") or ()) for entry in view(remote, self.arch).values()):
                self.set_info(app, given_up=None)       # it came back meanwhile
                continue
            found = self._found(look, remote)
            choice, source = self._decide(target, base, look, remote), head
            if choice.act is Act.NOTHING and (not head or head["snapshot"] == base_id or choice.reason in ("same-result", "unchanged") and view(remote, self.arch)):
                if head and fresh_head:         # the same here already (also: it was sent, only the answer was lost)
                    self._adopt_state(target, head, remote, look)
                    base_id, base = head["snapshot"], self.base_manifest(target)
                    continue
                if (again or found) and head and head["snapshot"] == base_id:
                    choice = Decision(Act.SEND, reason="one-side")      # what is here is newer than what the Hub has: it gets it again
                if not head and look["state"] and base is not None and str(base_id).startswith("old:"):
                    choice = Decision(Act.SEND, reason="one-side")      # the first state in the new place
                if base and base.get("chosen") and head and head["snapshot"] == base_id and look["state"] and look["state"] != (remote or {}).get("state"):
                    choice = Decision(Act.SEND, reason="one-side")      # 7: the version chosen here goes out, also one only the app's own writes tell apart
            if (choice.act is Act.NOTHING or not head) and (old := self._old_head(target, head)):
                label, source, (remote, choice) = target.old_zone, old, self._old_side(target, old, head, look)
                if choice.act is Act.NOTHING:
                    self._note_old(target, old, remote)
                    continue
            line = [head["snapshot"], *(head.get("line") or [])] if head else []
            told = True
            if choice.act is Act.TAKE and not choice.keep and base and label == target.zone and base_id not in line and f"old:{info.get('old')}" != base_id:     # type: ignore[union-attr]
                if head["snapshot"] in (info.get("line") or []):        # type: ignore[index]
                    choice = Decision(Act.SEND, reason="one-side")      # the Hub went back to a state this one came from
                elif len(line) <= LINE and later(parse_use(look["used"]), parse_use((self._judged(remote) or {}).get("used"))) == 1:
                    choice = Decision(Act.SEND, keep="remote", reason="used-last")      # made on top of an older state a restored Hub had
                else:                       # it doesn't come from what is here: that stays in the account
                    choice, told = replace(choice, keep="local"), len(line) <= LINE
            if choice.act is Act.NOTHING:
                self._empty_old_place(target, head)
                self._unsent(target, False)
                if self._folder_noted(info) != _inode(target.folder):
                    self.set_info(app, folder=_inode(target.folder))
                if info.get("above") != (above := self._above(target)):
                    self.set_info(app, above=above)
                if info.get("given_up"):
                    self.set_info(app, given_up=None)
                if base and base.get("chosen"):     # the version the person chose is what the account has
                    self._keep_base(target, {key: value for key, value in base.items() if key != "chosen"}, base_id)   # type: ignore[arg-type]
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
                self._keep_state(target, theirs, winner=self.device_name, label=label, notice=choice.reason not in ("still-apart", "started-over-kept"))      # type: ignore[arg-type]
            elif choice.keep == "local":
                _snapshot, mine = self.snapshot(target, None, base, version_date, version, look, remote if label == target.zone else None)
                self._keep_state(target, mine, winner=source.get("device_name", ""),        # type: ignore[union-attr]
                                 notice=told and self._worth_telling(choice, look, remote))
            if choice.keep and not self._steady(target, at, (mine if choice.keep == "local" else theirs or {}).get("state", "")):
                continue
            if choice.keep == "local" and head:
                self._tell_old(target, head)        # the old state this folder comes from is in what was kept
            if choice.act is Act.SEND:
                notice = bool(not choice.keep and base and not base.get("chosen") and not base.get("given") and head and info.get("taken_back") != base_id
                              and self._tells(target, base, look))      # type: ignore[arg-type]
                if label == target.old_zone:
                    self._note_old(target, source, remote)                                  # type: ignore[arg-type]
                self.set_info(app, since_new=(head or {}).get("since") or self.now())
                snapshot, manifest = self.snapshot(target, (head or {}).get("snapshot"), {**(base or {}), **({"state": head.get("state")} if head else {})}
                                                   if base or head else None, version_date, version, look,
                                                   remote if fresh_head and label == target.zone else None)
                if self.publish(target, snapshot, manifest, notice):
                    again = False
                    self._adopt_state(target, self._head(target.zone)[1], manifest, manifest)      # type: ignore[arg-type]
                    base_id, base = snapshot, self.base_manifest(target)
                    continue
            else:
                taken = remote if choice.act is Act.TAKE else self._combined(look, remote, choice)      # type: ignore[arg-type]
                if label == target.old_zone:
                    account = self._old_account(target, source, head, remote, taken, choice.act)        # type: ignore[arg-type]
                else:
                    account = {**remote, "_snapshot": source["snapshot"]} if choice.act is Act.COMBINE else None        # type: ignore[index,dict-item]
                if choice.act is Act.TAKE and choice.keep:
                    self.local.delete(f"merged:{app}")
                self._take(target, source, taken, look, account, label)                     # type: ignore[arg-type]
                if choice.act is Act.COMBINE and not any(entry["t"] != "d" for entry in view(taken, self.arch).values()):
                    self.set_info(app, emptied=_inode(target.folder))       # each deleted what the other still had
                if label == target.old_zone:
                    self._note_old(target, source, remote)                                  # type: ignore[arg-type]
                if flatpak:
                    portal_secrets.restore(self.engine, self.local, target)
                base_id, base = self.info(app)["base"], self.base_manifest(target)
                if choice.act is Act.TAKE and label == target.zone:
                    self.set_info(app, use_synced=self._uses, line=head.get("line") or [], **({"taken_back": base_id} if began else {}))     # type: ignore[union-attr]
                    self._state(app, "synced", reason="", from_device=source.get("device_name") or source.get("device"))        # type: ignore[union-attr]
        return self._state(app, "waiting")

    @staticmethod
    def _worth_telling(choice: Decision, look: dict, remote: dict | None) -> bool:
        """Whether the person hears that this device's state was replaced. Not where only the app itself wrote on both since
        uses are counted, nor where the first sync replaced nothing but settings nobody made."""
        if choice.reason == "replaces-much":
            return False                    # a change made in the app on a device with an older Luma, kept to be safe
        if choice.reason == "nobody-used":
            return not look["used"] and not (remote or {}).get("used")
        return choice.reason != "first-sync" or bool(look["used"]) or any(entry["t"] != "d" for rows in (look["files"], *look["arch_files"].values())
                                                                          for rel, entry in rows.items() if rel not in SETTINGS_KEYFILES)

    def _again(self, target: Target) -> bool:
        """The Hub went back to an earlier state (engine.behind): it gets what is newer here again, as far as its pieces are
        there. Whether the app's state itself has to be sent again, from the folder."""
        behind = self.engine.behind(target.zone)
        if not behind:
            return False
        rows, sound, gone = self.engine.all(target.zone), [], []
        base, head = self.info(target.app).get("base"), rows.get("head")
        for name in set(behind) - {"head"}:
            if name.startswith("version:") and name not in rows and behind[name]:
                # 45 a, j: deleted here, and the Hub serves one: it holds that state, maybe kept anew by another device after the Hub
                # went back. The deletion sent again would drop it unkept (hub 102); it goes by its own dates, or the person's Delete.
                gone.append(name)
                continue
            (sound if name not in rows or not name.startswith("version:") or self._whole(target, rows[name][1]) else gone).append(name)
        if "head" in behind and head and head[1]["snapshot"] != base and self.engine.zone(target.zone, create=False) is not None:
            (sound if self._whole(target, head[1]) else gone).append("head")
        if gone:
            self.engine.take_back(target.zone, gone)        # pieces nobody can give it from here
        if "head" in sound:
            self._keep_served(target, head[1], self.remote_manifest(target, {"owner": target.owner, **head[1]}), False)     # type: ignore[index]
        if sound:
            self.engine.send_again(target.zone, sound)
        return "head" in self.engine.behind(target.zone)

    def _keep_served(self, target: Target, mine: dict, manifest: dict, notice: bool) -> None:
        """45 a, j: a Hub put back (23): the head it has now, which this device refused as older than ``mine`` (another device
        may have written it on top of the older one meanwhile), is what a write of the head replaces. Kept like the head is."""
        if "head" in self.engine.behind(target.zone) and (served := self.engine.served(target.zone, "head")) and \
                type(served) is dict and served.get("snapshot") not in (None, mine.get("snapshot")):
            try:
                served = records.read_head(served, owner=target.owner)
            except records.BadRecord:
                return
            self._keep_replaced(target, served, manifest, notice)

    def _whole(self, target: Target, record: dict) -> bool:
        try:
            manifest = self.remote_manifest(target, {"owner": target.owner, **record})
            return not self.engine.missing(self.engine.zone_id(target.zone), sorted(pieces(manifest)))
        except (SnapshotAborted, HubError) as error:
            if isinstance(error, HubError) and error.status != 404:
                raise
            return False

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
        self.set_info(target.app, use_synced=self._uses, last_synced=int(time.time()), line=head.get("line") or [])

    def _found(self, look: dict, remote: dict | None) -> bool:
        """Whether the folder has a large file the account's state only waits for. What this device passes on is, for the same
        file, as that state says: another device may have shown by now that it has it."""
        theirs, found = view(remote, self.arch), False
        for rel, entry in look["files"].items():
            there = theirs.get(rel) or {}
            if entry.get("large") and there.get("h") == entry["h"]:
                if entry["large"] == self.device and not entry.get("wanted"):
                    found = found or bool(there.get("wanted"))
                elif there["large"] != self.device:
                    look["files"][rel] = dict(there)
        return found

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
        out = {**remote, "files": files, "arch_files": arch_files, "dconf": dconf, "left_out": {**remote.get("left_out", {}), **look["left_out"]},
                "merged": list(dict.fromkeys([*(remote.get("merged") or []), *look["merged"]]))[-200:], "tied": sorted({*(remote.get("tied") or []), *look["tied"]})[:1000]}
        return {**out, "state": state_of({**out, "state": ""}, None).id}        # type: ignore[union-attr]

    # -- the place older versions use

    # -- after another account was signed in here (device_data.py)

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
