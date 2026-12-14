# SPDX-License-Identifier: Apache-2.0
"""App data that was on this device before, or in the place older versions of Luma used."""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import stat
import time
from dataclasses import replace
from pathlib import Path

from . import appdata_records as records
from .appdisk import write_note
from .appfiles import SnapshotAborted, _inode, apart, manifest_state, pieces, plain, state_of, unit_of, view
from .appstate import Act, Decision
from .apptargets import Target, native_apps, native_folder
from .crypto import CryptoError
from .hub import HubError
from .startedover import LARGE, Compared, compare

log = logging.getLogger("luma-connect-sync")

OLD_PLACE_DAYS = 90              # the place versions before 3 use is emptied this long after the first state in the new one
OWN_FOLDER = ".luma-connect-sync"  # in ~/.var/app: opened versions, no app
OLD_IDS = 200                    # how many settled states of the old place the account's record names


class OldPlace:
    """App data that was on this device before, or in the place older versions of Luma used.

    The old place's states follow each other: each was made by a device that had the one before. What became of them is in
    the new place's record "old", for as long as the app has data:

    * ``ids``: the old states that are settled: in the line of the account's state, or kept as another version
    * ``old``: the newest of them; ``snapshot`` and ``manifest``: its list of files, which is what a device that still comes
      from a later old state has in common with the account
    * ``apart``: those that began anew or follow such a one, and weren't taken (startedover.py). While the newest is one of
      them, ``manifest`` stays the list of the last one before them
    * ``era``: which old place: one that was emptied can be made again by a device that was away, and starts anew

    On the device, ``old`` in the app's info is the newest old state its folder comes from or it has settled, and its list of
    files is in the old place's manifest. It is told to the account once this device and the account agree (_tell_old)."""

    def _move(self, target: Target) -> None:
        """The first time after the update: what this device last had in common with the old place is where it goes on."""
        info = self.info(target.app)
        if info.get("v") != 3:
            self.set_info(target.app, v=3, **self._moved(target, info))
        elif info.get("own") and (base := str(info.get("base") or "").removeprefix("old:")) and base not in (info["own"], info.get("old")):
            mirrored = self._head(target.old_zone)[1] or {}
            if base in (mirrored.get("snapshot"), mirrored.get("parent")):
                # An older Luma ran here again meanwhile. It went on from the old place and from this folder.
                self.set_info(target.app, base=info["own"], back=info["own"], old=base, olds=self._olds(base, mirrored))

    def _moved(self, target: Target, info: dict) -> dict:
        base, old = str(info.get("base") or "").removeprefix("old:"), self._manifest_path(target, old=True)     # "old:": signed in anew (device_data.py)
        if not base or info.get("owner") != target.owner or not old.is_file():
            return {}
        write_note(self._manifest_path(target), old.read_bytes())
        mirrored = self._head(target.old_zone)[1] or {}
        ran = float(self.local.get(f"opened:{target.app}", 0) or 0) >= float(info.get("last_synced") or 0) > 0
        return {"base": f"old:{base}", "old": base, "olds": self._olds(base, mirrored),
                "ran": [mirrored.get("snapshot") != base or bool(mirrored.get("opened", True)), ran]}

    @staticmethod
    def _olds(base: str, mirrored: dict) -> list:
        """[an old state, the one before it, a later one this device has seen but not had], as far as they are known."""
        if mirrored.get("snapshot") == base:
            return [base, mirrored.get("parent"), None]
        return [base, None, mirrored.get("snapshot")]

    def _settled_olds(self, target: Target, head: dict | None) -> tuple[dict, set[str]]:
        """(the account's record of the old place, every old state that is settled). Without a state in the new place none is."""
        record = self._old_record(self.engine.get(target.zone, "old")[1]) if head else {}
        return record, {one for one in (*record.get("ids", ()), (head or {}).get("old")) if isinstance(one, str)}

    @staticmethod
    def _old_record(value: object) -> dict:
        """A bad one counts as none, and is written anew."""
        try:
            return dict(records.read_old(value)) if value is not None else {}
        except records.BadRecord as error:
            log.warning("%s", error)
            return {}

    def _era(self, target: Target) -> dict[str, str]:
        """Tells the old place from one that was made again after it was emptied: the keys differ."""
        zone = self.engine.zone(target.old_zone, create=False)
        if zone is None:
            return {}
        every = sorted({entry["generation"] for entry in zone.get("keys") or [] if isinstance(entry, dict) and isinstance(entry.get("generation"), int)})
        out = {}
        for generation in {*every[:2], *every[-2:]}:
            with contextlib.suppress(CryptoError, HubError, ValueError, KeyError):
                out[str(generation)] = hashlib.sha256(b"luma-old-place\0" + self.engine.key(zone["zone"], generation)).hexdigest()[:16]
        return out

    def _follows(self, target: Target, old: str, parent: str | None, record: dict) -> bool:
        """Whether an old state that isn't settled was made from the newest one that is."""
        if not record.get("old"):
            return False
        if parent and parent == record["old"]:
            return True
        newest = self._head(target.old_zone)[1] or {}
        was = record.get("era")
        return newest.get("snapshot") == old and isinstance(was, dict) and any(was.get(key) == value for key, value in self._era(target).items())

    @staticmethod
    def _apart(record: dict) -> bool:
        """Whether the newest settled old state doesn't come from the account's."""
        return record.get("old") in (record.get("apart") or ())

    def _sent_again(self, target: Target, old: str) -> list:
        """[the state whose data it is, the one that began anew] of an old state with which a device gave the account its data
        again (Luma Connect 1.luma.51), as far as the old place still says so."""
        newest = self._head(target.old_zone)[1] or {}
        again = newest.get("again") if newest.get("snapshot") == old else None
        return again if isinstance(again, list) and len(again) == 2 else []

    def _began_anew(self, target: Target, record: dict) -> bool:
        """Whether this folder, last synced by an older Luma, comes from a state that began anew and wasn't taken elsewhere."""
        old, parent = (self.info(target.app).get("olds") or [self.info(target.app).get("old"), None])[:2]
        newest = self._head(target.old_zone)[1] or {}
        refused = {*(record.get("apart") or ()), *self._sent_again(target, newest.get("snapshot") or "")[1:]}
        return old in refused or parent in refused and not self._sent_again(target, old) and old not in self._sent_again(target, newest.get("snapshot") or "")

    def _files_then(self, target: Target, record: dict) -> dict | None:
        """The newest settled old state's list of files."""
        try:
            return {key: value for key, value in self.remote_manifest(target, {**record, "owner": target.owner}).items() if not key.startswith("_")}
        except (SnapshotAborted, CryptoError, KeyError, ValueError, TypeError):
            return None
        except HubError as error:
            if error.status != 404:
                raise
            return None

    def _common(self, target: Target, base_id: str | None, base: dict, head: dict | None, look: dict) -> dict | None:
        """What a device that comes from the old place has in common with the account's state: the old state it last had, if
        the account's state comes from that, too. Was it sent after the first device moved, it is the one before it, so
        what was sent last counts as this device's change. None where that isn't known: then nothing here gives way unseen."""
        info = self.info(target.app)
        if base_id and base_id == info.get("back") and info.get("old") in self._settled_olds(target, head)[1]:
            return self._old_base(target) or base       # an older Luma ran here meanwhile; what it sent is settled already
        if base_id != f"old:{info.get('old')}":
            return base
        old, parent, later = info.get("olds") or [info["old"], None, None]
        sent, ran = info.get("ran") or [True, False]
        use = {"device": self.device, "at": None, "sure": False}        # in the older Luma: its time isn't known
        record, settled = self._settled_olds(target, head)
        if not head or old in settled or later in settled:
            look["used"] = look["used"] or (use if ran else None)
            if head and self._began_anew(target, record):       # the account's data comes back, and what was made here since is added
                kept = old in (record.get("apart") or ())       # what it began with is a version in the account
                return base if kept and self._decide(target, base, look, self.remote_manifest(target, head)).keep != "remote" else None
            return base
        look["used"] = look["used"] or (use if ran or sent else None)
        if self._began_anew(target, record):
            return None                             # nobody deleted what it lacks, and the account's data comes back
        return self._files_then(target, record) if self._follows(target, old, parent, record) else None

    def _tell_old(self, target: Target, head: dict | None) -> None:
        """This device and the account agree: the old state it comes from, or has looked at, is settled."""
        info, at = self.info(target.app), self.engine.get(target.zone, "old")
        old, parent, later = info.get("olds") or [info.get("old"), None, None]
        record = self._old_record(at[1])
        if not old or old in record.get("ids", ()) or self._sweeping(head):
            return
        values = {key: record.get(key) for key in ("old", "snapshot", "manifest", "era", "apart") if key != "apart" or record.get(key)}
        apart = [old] if info.get("apart") == old or self._apart(record) and parent in (record["old"], None) and not self._sent_again(target, old) else []
        if not record.get("old") or self._follows(target, old, parent, record):
            if not (apart and record.get("manifest")):
                manifest = self._old_base(target)
                if manifest is None:
                    return
                try:
                    stored = self.store_manifest(self.engine.zone(target.zone)["zone"], manifest, None)       # type: ignore[index]
                except HubError as error:
                    if error.code != "quota":
                        raise
                    return
                values.update(snapshot=stored["_snapshot"], manifest=stored["_blobs"])
            values.update(old=old, era=self._era(target))
            if apart := [*dict.fromkeys([*apart, *(record.get("apart") or ())])][:OLD_IDS]:
                values["apart"] = apart
        self.engine.save(target.zone, "old", {**values, "ids": [*dict.fromkeys(one for one in (old, parent, *record.get("ids", ())) if one)][:OLD_IDS]})

    def _old_copy(self, target: Target) -> dict | None:
        """The old place's state, if it can be read whole."""
        old = self._head(target.old_zone)[1]
        if not old:
            return None
        if self.engine.zone(target.old_zone, create=False) is None:
            self.engine.local.forget_zone(self.engine.zone_id(target.old_zone))     # emptied while this device was away
            return None
        try:
            needed = pieces(self.remote_manifest(target, old, target.old_zone))
            if self.engine.missing(self.engine.zone_id(target.old_zone), sorted(needed)):
                # An older Luma that was away made the place again and named pieces only the one before had. Its device has
                # everything, and is a side of its own once it is updated.
                raise SnapshotAborted("pieces of it are missing")
        except (SnapshotAborted, CryptoError) as error:
            log.warning("%s: what an older version of Luma sent can't be read: %s", target.app, error)
            return None
        except HubError as error:
            if error.status != 404:
                raise
            return None                     # replaced while it was read, or its place was emptied and made again
        return old

    def _old_head(self, target: Target, head: dict | None) -> dict | None:
        """The old place's state, if this device and the account don't know it yet."""
        mirrored = self._head(target.old_zone)[1]
        if mirrored and mirrored["snapshot"] in {self.info(target.app).get("old"), *self._settled_olds(target, head)[1]}:
            return None
        return self._old_copy(target)

    def _take_old(self, target: Target, old: dict, aside: dict | None) -> None:
        """Signed in again after an update, and no device of the account has moved yet: its state is in the old place."""
        remote = self.remote_manifest(target, old, target.old_zone)
        self._old_account(target, old, None, remote, remote, Act.TAKE)
        self._take(target, old, remote, aside, None, target.old_zone)
        self._note_old(target, old, remote)

    def _old_side(self, target: Target, old: dict, head: dict | None, look: dict) -> tuple[dict, Decision]:
        """What a device from before version 3 wrote in the old place is a side of its own: (its state, what to do with it)."""
        remote = self.remote_manifest(target, old, target.old_zone)
        remote = {**remote, "used": {"device": old.get("device", ""), "at": None, "sure": False} if old.get("opened", True) else None, "device": old.get("device", "")}
        record: dict = {}
        if head:
            self._tell_old(target, head)
            record, _ids = self._settled_olds(target, head)
            if self._apart(record) and not self._sent_again(target, old["snapshot"]):
                same = self._decide(target, None, look, remote, old_place=True).act is Act.NOTHING
                if not same and old.get("parent") != record["old"] and (before := self._files_then(target, record)):
                    self._keep_unseen(target, old, head, before, look, apart=True)
                return remote, Decision(Act.NOTHING, reason="same-result") if same else Decision(Act.SEND, "remote", reason="still-apart")
            before = self._files_then(target, record) if self._follows(target, old["snapshot"], old.get("parent"), record) else None
            if before is None:
                return remote, Decision(Act.SEND, "remote", reason="unknown-order")
            follows = old.get("parent") == record["old"]
        else:
            before, follows = self._old_base(target), old.get("parent") == self.info(target.app).get("old")
            if self._began_anew(target, {}):
                return remote, self._decide(target, None, look, remote, old_place=True)
        compared = self._compare_old(target, before, look, remote, follows) if before else Compared()
        # "own": the device says that what is gone went in the very folder that held it (1.luma.51)
        if (compared.empty or compared.anew) and not (follows and old.get("own") is True):
            self.set_info(target.app, apart=old["snapshot"])
            kept = not follows and self._keep_unseen(target, old, head, before, look, tell=True)       # type: ignore[arg-type]
            return remote, Decision(Act.SEND, "remote", reason="started-over-kept" if kept else "started-over")
        if head:                    # two uses in an older Luma look the same: their times aren't known, so what is in both isn't one since
            before, look = {**before, "used": None}, {**look, "used": None} if look["used"] == before.get("used") else look
        choice = self._decide(target, before, look, remote, old_place=True)
        if choice.act is Act.TAKE:
            if head and choice.reason == "nobody-used":
                return remote, Decision(Act.SEND, "remote", reason="nobody-used")     # what the account has stays, and that is here
            if compared.much or compared.gone:
                choice = replace(choice, keep="local", reason="replaces-much")
                if not follows:
                    self._keep_unseen(target, old, head, before, look)      # type: ignore[arg-type]
        return remote, choice

    def _keep_unseen(self, target: Target, old: dict, head: dict | None, before: dict, look: dict, tell: bool = False, apart: bool = False) -> bool:
        """What an older Luma had sent before the app began anew there, if that was replaced before anybody here saw it."""
        from .earlier import Earlier
        if self._sweeping(head):
            return False                        # this pass ends here, the next one looks again

        def began_anew(one: dict) -> bool:
            if apart:
                return False
            compared = self._compare_old(target, before, look, one, False)
            return compared.empty or compared.anew or state_of(one, None).id == state_of(before, None).id       # type: ignore[union-attr]
        return Earlier(self, target).before_it_began_anew(old, int(before.get("created") or 0), self._settled_olds(target, head)[1], tell, began_anew)     # type: ignore[arg-type]

    def _compare_old(self, target: Target, before: dict, look: dict, remote: dict, follows: bool) -> Compared:
        rows = {"before": view(before, self.arch), "here": view(look, self.arch), "there": view(remote, self.arch)}

        def start(side: str, rel: str) -> bytes:
            entry = rows[side][rel]
            if side == "here":
                with contextlib.suppress(OSError), (target.folder / rel).open("rb") as stream:
                    return stream.read(LARGE)
            elif entry.get("p"):
                blob, _generation, offset, length = entry["p"][0]
                try:
                    return self.engine.get_blob(self.engine.zone_id(target.old_zone), blob)[offset:offset + length]
                except HubError as error:
                    if error.status != 404:
                        raise
            return b""
        return compare(rows["before"], rows["here"], rows["there"], tuple(one.get("dconf") or {} for one in (before, look, remote)),     # type: ignore[arg-type]
                       follows=follows, habits=self.info(target.app).get("habit") or {}, start=start)

    def _old_account(self, target: Target, old: dict, head: dict | None, remote: dict, taken: dict, act: Act) -> dict | None:
        """What this device and the account have in common once ``taken`` from the old place is in the folder: the account's
        state, so it goes on to the new place. Without one it is the old place's."""
        if head:
            # "given": what the folder holds then, until it is sent: not the account's state, and not an app that began anew.
            return {**self.remote_manifest(target, head), "given": {key: value for key, value in taken.items() if not key.startswith("_")}}
        taken["_snapshot"] = f"old:{old['snapshot']}"
        return {**remote, "_snapshot": f"old:{old['snapshot']}"} if act is Act.COMBINE else None

    def _old_base(self, target: Target) -> dict | None:
        with contextlib.suppress(OSError, ValueError):
            return json.loads(self._manifest_path(target, old=True).read_text())
        return None

    def _note_old(self, target: Target, old: dict, manifest: dict) -> None:
        if self.info(target.app).get("apart") != old["snapshot"]:       # else: what came before it is what there is in common
            write_note(self._manifest_path(target, old=True), plain(manifest))
        self.set_info(target.app, old=old["snapshot"], olds=[old["snapshot"], old.get("parent"), None])

    def _empty_old_place(self, target: Target, head: dict | None) -> None:
        """OLD_PLACE_DAYS after the first state in the new place, once no device of the account uses an older Luma: that one
        can't do without it (zone_unknown at every sync), and a state without its pieces would be worse."""
        self._tell_old(target, head)
        since = (head or {}).get("since")
        if since and not self.older_luma() and self._aged() and self.now() - since > OLD_PLACE_DAYS * 86400 and self.engine.zone(target.old_zone, create=False) is not None:
            old = self._head(target.old_zone)[1]
            if not old or self.now() - int(old.get("created") or 0) > OLD_PLACE_DAYS * 86400:
                self.engine.delete_zone(target.old_zone)
                log.info("%s: the place older versions used is emptied", target.app)

    def look_back(self, kind: str, apps_here: set[str]) -> None:
        """After another account was signed in here: every app with a folder here, installed or not, is compared before
        anything of it syncs (``foreign:app_data``, ``pending:sign_ins``). An app without one made nothing meanwhile."""
        root = Path.home() / ".var/app"
        folders = {path.name for path in root.iterdir()} - {OWN_FOLDER} if root.is_dir() else set()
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
        if self.local.get(f"empty:{kind}") != inode or was == inode and any(path.name != OWN_FOLDER for path in root.iterdir()):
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
        if old.get("base") and old.get("v") != 3:       # this account was last signed in here with an older Luma
            old = {**old, "v": 3, **self._moved(target, old)}
            self.local.put(f"base:app:{target.app}", old)
        base = self.base_manifest(target)
        if old.get("base") and old.get("owner") == target.owner and base is not None and not self.local_changed(target, base):
            others = {unit_of(rel) for rel in apart(self.local, target.app)} & {unit_of(rel) for rel in view(base, self.arch)}
            self.set_info(target.app, base=old["base"], **{key: old.get(key) for key in ("v", "own", "old", "olds", "ran")}, owner=target.owner, folder=_inode(target.folder),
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
                write_note(kept, text)
        log.info("%s: changed while another account was signed in here; %d files kept as a version", target.app, len(changed))
        return {"changed": changed, "files": {rel: {"t": "f", "s": state[1], "mt": state[2], "m": state[3]} if state[0] == "f" else
                          {"t": "l", "to": state[1]} if state[0] == "l" else {"t": "d", "m": state[1]} for rel, state in here.items()}}

    def _returned(self, app: str, back: bool) -> None:
        if back:
            self.local.put("foreign:app_data", [other for other in self.local.get("foreign:app_data", []) if other != app])
            self.local.delete(f"base:app:{app}")

    def siblings(self, target: Target) -> list[dict]:
        """Kept versions of files that changed on two devices, newest first."""
        return sorted((value for name, (_v, value, _w) in self.engine.all(target.zone).items() if name.startswith("sibling:")
                       and isinstance(value, dict) and type(value.get("at")) is int),
                      key=lambda value: -value["at"])

    def delete_synced(self, target: Target) -> None:
        """Delete synced data: the zone goes from the Hub; this device's folder stays."""
        self.engine.delete_zone(target.zone)
        self.engine.delete_zone(target.old_zone)
        self.set_info(target.app, base=None, state="off", enabled=False)
        for old in (False, True):
            self._manifest_path(target, old).unlink(missing_ok=True)
