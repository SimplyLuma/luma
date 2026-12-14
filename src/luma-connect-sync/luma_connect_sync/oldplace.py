# SPDX-License-Identifier: Apache-2.0
"""App data that was on this device before, or in the place older versions of Luma used."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import stat
import time
from pathlib import Path

from .appfiles import _inode, apart, manifest_state, unit_of, view
from .appstate import Act, Decision
from .apptargets import Target, native_apps, native_folder

log = logging.getLogger("luma-connect-sync")

OLD_PLACE_DAYS = 90              # the place versions before 3 use is emptied this long after the first state in the new one


class OldPlace:
    """App data that was on this device before, or in the place older versions of Luma used."""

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

    def _old_head(self, target: Target, head: dict | None) -> dict | None:
        """The old place's state, if this device and the account's state don't know it yet."""
        old = self.engine.get(target.old_zone, "head")[1]
        return old if old and old["snapshot"] not in (self.info(target.app).get("old"), (head or {}).get("old")) else None

    def _old_side(self, target: Target, old: dict, head: dict | None, look: dict) -> tuple[dict, Decision]:
        """What a device from before version 3 wrote in the old place is a side of its own: (its state, what to do with it)."""
        remote = self.remote_manifest(target, old, target.old_zone)
        remote = {**remote, "used": {"device": old.get("device", ""), "at": None, "sure": False} if old.get("opened", True) else None, "device": old.get("device", "")}
        before = self._old_base(target)
        return remote, self._decide(target, before, look, remote, old_place=True) if before or not head else Decision(Act.SEND, "remote", reason="unknown-order")

    def _old_account(self, target: Target, old: dict, head: dict | None, remote: dict, taken: dict, act: Act) -> dict | None:
        """What this device and the account have in common once ``taken`` from the old place is in the folder: the account's
        state, so it goes on to the new place. Without one it is the old place's."""
        if head:
            return self.remote_manifest(target, head)
        taken["_snapshot"] = f"old:{old['snapshot']}"
        return {**remote, "_snapshot": f"old:{old['snapshot']}"} if act is Act.COMBINE else None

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
        from .appdata import walk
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
        from .appdata import dconf_dump, dconf_paths, quick_state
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
