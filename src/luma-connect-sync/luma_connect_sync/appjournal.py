# SPDX-License-Identifier: Apache-2.0
"""What a stop in the middle leaves behind, and how the next start ends it."""
from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import logging
import os
import secrets
import stat
import time
from pathlib import Path

from .appdisk import sync_folder
from .appfiles import SnapshotAborted, _inode, _join, open_folder, open_verified, remove_tree, view
from .apptargets import carry_window_state, Target

log = logging.getLogger("luma-connect-sync")


class Journal:
    """What a stop in the middle leaves behind, and how the next start ends it."""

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
        self.set_info(target.app, base=note["snapshot"], own=note["snapshot"], back=None, owner=note["owner"], folder=note["folder"], next=None,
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
        from .appdata import quick_state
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
        self._settings(target)
        note = self.info(target.app).get("next")
        if note and not note["sent"]:
            if note["folder"] == _inode(target.folder) and note["owner"] == target.owner:
                self._done(target, note)
            else:
                self.set_info(target.app, next=None)
        self._tidy_large(target)

    def _settings(self, target: Target) -> None:
        """The settings that belong to the folder that was put in place, loaded after it: stopped before, they are loaded at
        the next start, ahead of everything; where the old folder came back, not at all."""
        from .appdata import dconf_dump, dconf_load
        if not (noted := self.info(target.app).get("settings")):
            return
        if noted[0] == _inode(target.folder):
            for path, dump in noted[1].items():
                dconf_load(path, carry_window_state(dump, dconf_dump(path)))
        self.set_info(target.app, settings=None)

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

    def _large_place(self, target: Target) -> Path:
        """Beside the app's folder, so that a file only changes its name: {digest: file}."""
        return target.folder.parent / f".{target.folder.name}.luma-sync-large"

    def _put_large(self, target: Target, root: int | None, aside: dict[str, dict]) -> None:
        """A second name for each, before the folder is swapped: the first one goes with the old folder."""
        place = self._large_place(target)
        if aside:
            self._note_large(target, lambda known: known | {entry["h"] for entry in aside.values()})
        for rel, entry in aside.items():
            place.mkdir(mode=0o700, exist_ok=True)
            before = os.lstat(target.folder / rel)
            os.close(open_verified(root, rel, before))      # type: ignore[arg-type]
            if not (place / entry["h"]).exists():
                os.link(target.folder / rel, place / entry["h"], follow_symlinks=False)
            info = os.lstat(place / entry["h"])
            self.digests.moved(before, info)
            if info.st_size != entry["s"] or info.st_nlink > 1 and info.st_mtime_ns != entry["mt"]:
                if info.st_nlink > 1:
                    (place / entry["h"]).unlink()
                raise SnapshotAborted(f"{rel} changed during the update")

    def _tidy_large(self, target: Target) -> None:
        """What is in the app's folder (again) has no second name: the app may write in it."""
        from .appdata import walk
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
                        for opened in self._opened(target).glob("*"):
                            remove_tree(opened)         # unpacked again when it is asked for
        with contextlib.suppress(OSError):
            place.rmdir()

    def _note_large(self, target: Target, change) -> tuple[set[str], set[str]]:
        """What each account used on this device keeps in the large place: (this account's before, the others')."""
        path, mine = self.versions_root.parent / "large" / f"{target.app}.json", hashlib.sha256(self.engine.bundle().account.encode()).hexdigest()[:24]
        book: dict[str, list[str]] = {}
        with contextlib.suppress(FileNotFoundError):
            book = json.loads(path.read_text())
        was = set(book.get(mine, []))
        if (now := change(was)) != was:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({**book, mine: sorted(now)}))
            temporary.chmod(0o600)
            temporary.replace(path)
        return was, {digest for account, digests in book.items() if account != mine for digest in digests}

    def _prune_large(self, target: Target) -> None:
        """A large file goes with the last state that names it, of every account that was used here: what this account never
        noted as its own isn't its to delete."""
        place = self._large_place(target)
        kept = {path.name for path in place.glob("*")} if target.syncs and self.info(target.app).get("owner") == target.owner else set()
        if kept:
            named = self._large_named(target)
            was, others = self._note_large(target, lambda _was: named & kept)
            for path in place.glob("*"):
                if path.name in kept & was - named - others:
                    path.unlink()
            self._tidy_large(target)
