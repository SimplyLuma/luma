# SPDX-License-Identifier: Apache-2.0
"""The other versions of an app's data: kept, listed, used, opened, merged and swept."""
from __future__ import annotations

import contextlib
import errno
import filecmp
import glob
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from pathlib import Path

from . import appdata_records as records, crypto, digests
from .account import SyncStateError
from .appdisk import sync_folder, sync_tree, write_note
from .appfiles import AHEAD, SnapshotAborted, Uploads, _inode, _stat_key, decided, lacks, manifest_state, part_of, passed_on, pieces, plain, remove_tree, state_of, travels, unit_of, view
from .appstate import Act
from .apptargets import SQLITE_SUFFIXES, Target, denied, safe_relative
from .appuse import boottime
from .hub import HubError

log = logging.getLogger("luma-connect-sync")

VERSION_DAYS = 90                # another version goes this long after the person saw its notice, an unseen one never
AUTOMATIC_HOURS = 72             # 45 d: every automatic version stays this long,
AUTOMATIC_DAYS = 30              # the newest of each day this long,
AUTOMATIC_SHARE = 0.2            # and all of them together take this part of the account's room at most (the oldest go first)
SWEEP_LEASE = 3600               # nobody uploads to an app's zone this long after a sweep began that wasn't ended
SWEEP_SECONDS = 600              # a sweep stops deleting this long after it began
GONE_DAYS = 7                    # a device not seen this long is named with what only it has
FLIPS, FLIP_DAYS = 3, 7          # this many states replaced in this time, of two devices: the app is open on both


SETTINGS_COPY = ".luma-settings.json"       # in a copy that an earlier version kept of a whole state: the app's settings, {dconf path: dump}


HALF = ".luma-sync-half-"           # never part of an app's data (apptargets)


def copy_whole(source: Path, destination: Path) -> None:
    """There under its name once all of it is."""
    half = destination.with_name(HALF + hashlib.sha256(os.fsencode(destination.name)).hexdigest()[:8])
    shutil.copy2(source, half, follow_symlinks=False)
    os.replace(half, destination)


class Versions:
    """The other versions of an app's data: kept, listed, used, opened, merged and swept."""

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
        copy_whole(source, destination)
        return destination

    def _copies(self, app: str) -> list[Path]:
        root = self.versions_root / app
        return [one for one in root.iterdir() if one.is_dir() and not one.is_symlink() and not one.name.startswith(".")] if root.is_dir() else []

    def listed(self, app) -> list[dict]:
        """versions(), and the copies that earlier versions of Luma kept on this device ({id: the folder's name, here: True}): some of
        the app's files, or its settings, put back over what is there."""
        target = self._target(app)
        return sorted([*self.versions(target), *(
            {"id": row["label"], "device": row["device"], "time": row["at"], "seen": True, "only": 0, "until": row["kept_until"],
             "size": sum(p.lstat().st_size for p in (self.versions_root / target.app / row["label"]).rglob("*") if not p.is_dir()),
             "part": "settings" if row["files"] == ["settings"] else "", "here": True} for row in self.kept_versions(target.app))], key=lambda row: -row["time"])

    def kept_versions(self, app: str) -> list[dict]:
        """The copies of an app's files kept on this device after a conflict, newest first:
        [{label, device, at, kept_until, files}] (label is the version's folder name, "<stamp> <device>")."""
        out = []
        for version in self._copies(app):
            stamp, _, device = version.name.partition(" ")
            try:
                at = int(time.mktime(time.strptime(stamp, "%Y%m%d-%H%M")))
            except ValueError:
                at = int(version.stat().st_mtime)
            files = sorted("settings" if p.name == SETTINGS_COPY else p.relative_to(version).as_posix() for p in version.rglob("*") if p.is_file() and not p.is_symlink())
            out.append({"label": version.name, "device": device, "at": at, "files": files[:50]})
        told = self.local.get(f"copies:{app}", {})
        now, agree = {row["label"]: told.get(row["label"]) or self.now() for row in out}, self._clocks_agree()
        if (noted := {label: at for label, at in now.items() if agree or label in told}) != told:
            self.local.put(f"copies:{app}", noted)          # the person sees them in Settings from now on
        for row in out:
            row["kept_until"] = now[row["label"]] + VERSION_DAYS * 86400
        return sorted(out, key=lambda v: -v["at"])

    def use_copy(self, target: Target, label: str) -> list[str]:
        """Put a kept copy back in the app's folder (the app is closed); what it replaces is kept the same way. Stopped in the
        middle, the next pass finishes it before it reads the folder, so nothing that is half of two states is ever sent."""
        self._finish_copy(target)
        version = self._copy_folder(target, label)
        if version is None:
            raise SnapshotAborted("That copy isn't kept on this device any more.")
        self.set_info(target.app, copy=[label, _inode(target.folder)])
        replaced = self._put_copy(target, version)
        self.use_log.seen(target.app, front=True, input=True)       # the person chose it here, now
        self._copy_done(target, version)
        self.changed(target.app)
        return replaced

    def _copy_folder(self, target: Target, label: str) -> Path | None:
        root = self.versions_root / target.app
        version = root / label
        there = label and "/" not in label and not label.startswith(".") and version.parent == root and version.is_dir() and not version.is_symlink()
        return version if there else None

    def _finish_copy(self, target: Target) -> None:
        """use_copy() was stopped. In another folder than it was for, it doesn't count any more."""
        if not (noted := self.info(target.app).get("copy")):
            return
        version = self._copy_folder(target, str(noted[0]))
        if version is None or noted[1] != _inode(target.folder):
            self.set_info(target.app, copy=None)
        elif self.still_quiet(target.app):
            self._put_copy(target, version)
            self.use_log.seen(target.app, front=True, input=True)
            self._copy_done(target, version)
        else:
            raise SnapshotAborted("a kept copy is put back once the app is closed")

    def _copy_done(self, target: Target, version: Path) -> None:
        if target.folder.is_dir():
            sync_tree(target.folder)
        away = version.with_name(f".new-{secrets.token_hex(4)}")        # out of the list at once; prune_versions() ends what is left
        os.rename(version, away)
        sync_folder(away.parent)
        self.set_info(target.app, copy=None)
        shutil.rmtree(away, ignore_errors=True)

    def _put_copy(self, target: Target, version: Path) -> list[str]:
        replaced, who = [], self.device_name or "this device"
        sources = {p.relative_to(version).as_posix(): p for p in sorted(version.rglob("*"))
                   if p.is_file() and not p.is_symlink() and not p.name.startswith(HALF)}
        for rel in sources:
            current = target.folder / rel
            if not safe_relative(rel):
                raise SnapshotAborted("a kept version names a path outside the app's folder")
            if current.is_symlink() or current.parent.resolve() != target.folder.resolve() / Path(rel).parent:
                raise SnapshotAborted("a kept version would write through a link")
        if settings := sources.pop(SETTINGS_COPY, None):
            from .appdata import allowed_dconf, carry_window_state, dconf_dump, dconf_load
            dumps, paths = json.loads(settings.read_text()), sorted(allowed_dconf(target.app)) if target.kind == "flatpak" else []
            now = {path: dump for path in paths if (dump := dconf_dump(path))}
            then = {path: carry_window_state(dumps[path], now.get(path, "")) for path in paths if isinstance(dumps.get(path), str)}
            if now and any(now.get(path, "") != dump for path, dump in then.items()):
                with tempfile.TemporaryDirectory(dir=self.root) as scratch:
                    (copy := Path(scratch) / SETTINGS_COPY).write_text(json.dumps(now))
                    self.keep_version(target, SETTINGS_COPY, copy, who)
            for path, dump in then.items():
                dconf_load(path, dump)
        waiting = {rel for rel, source in sources.items() if not ((here := target.folder / rel).is_file() and filecmp.cmp(source, here, shallow=False))}
        for rel in sources:
            for suffix in SQLITE_SUFFIXES:      # the log of the database that goes would be read into this one
                log_here = target.folder / f"{rel}{suffix}"
                if f"{rel}{suffix}" not in sources and log_here.is_file() and not log_here.is_symlink():
                    self.keep_version(target, f"{rel}{suffix}", log_here, who)
        for rel in sorted(waiting):
            if (current := target.folder / rel).is_file():
                self.keep_version(target, rel, current, who)
        if (self.versions_root / target.app).is_dir():
            sync_tree(self.versions_root / target.app)         # what goes is kept, on the disk, before it goes
        for rel in sources:
            for suffix in SQLITE_SUFFIXES:
                log_here = target.folder / f"{rel}{suffix}"
                if f"{rel}{suffix}" not in sources and log_here.is_file() and not log_here.is_symlink():
                    log_here.unlink()
            if rel in waiting:
                (target.folder / rel).parent.mkdir(parents=True, exist_ok=True)
                copy_whole(sources[rel], target.folder / rel)
            replaced.append(rel)
        return replaced

    def prune_versions(self) -> None:
        """What the person saw VERSION_DAYS ago goes. A version nobody has seen the notice of stays."""
        from .appdata import targets
        aged = self._aged()
        cutoff = self.now() - VERSION_DAYS * 86400
        for app, target in targets(self.device).items():
            for half in (self.versions_root / app).glob(".new-*"):          # an earlier version was stopped while it kept one
                if half.stat().st_ctime < time.time() - 86400:
                    remove_tree(half)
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
            for opened in self._opened(target).glob("*"):
                if opened.name != self._offered(app) and opened.stat().st_ctime < time.time() - 7 * 86400:
                    remove_tree(opened)         # unpacked again when it is asked for
                    (self.root / "manifests" / f"opened-{opened.name}.json").unlink(missing_ok=True)

    def _keep_replaced(self, target: Target, record: dict, manifest: dict, notice: bool, label: str | None = None) -> None:
        """45 a: the account's state ``record`` before ``manifest`` takes its place, where ``manifest`` lacks anything of it. One
        record, its pieces are in the account already (but for the old place's). One that is kept already stays as it is. One
        whose pieces the account lost (a Hub put back, 23) can't be kept: what is in it is nowhere in the account any more."""
        try:
            account = self.remote_manifest(target, record, label or target.zone)
            whole = not self.engine.missing(self.engine.zone_id(label or target.zone), sorted(pieces(account)))
        except HubError as error:
            if error.status != 404:
                raise
            whole = False
        except SnapshotAborted:             # nobody can read it whole any more
            whole = False
        if not whole:
            log.info("%s: the state that is replaced isn't whole in the account, so it isn't kept", target.app)
            return
        if not lacks(account, manifest):
            return
        state = account.get("state") or state_of(account, None).id      # type: ignore[union-attr]
        if (was := self._versions(target, own=True).get(state)) and self._readable(target, state):
            if was.get("seen") is not None:     # 45 a, g: kept from now on; its time starts again (person 170: chosen, in use 100 days, then gone with its prune)
                self._keep_state(target, {**account, "_blobs": record["manifest"], "_device_name": record.get("device_name")},
                                 winner=was.get("winner") or self.device_name, notice=False, label=label, auto=bool(was.get("auto")))
            return
        self._keep_state(target, {**account, "_blobs": record["manifest"], "_device_name": record.get("device_name")}, winner=self.device_name,
                         notice=notice, label=label, auto=not notice)

    def _keep_state(self, target: Target, manifest: dict, *, winner: str, notice: bool = True, label: str | None = None,
                    picked: bool = False, auto: bool = False) -> bool:
        """Keep a state whole before another takes its place. Nothing else has happened yet: stopped here, it is kept twice
        under one name at most. Returns whether it wasn't there, whole, before."""
        state = manifest.get("state") or state_of(manifest, None).id          # type: ignore[union-attr]
        was = self._versions(target, own=True).get(state)
        # A device's versions are in the order they were kept in, whatever its clock did in between.
        before = [row["kept"] for one, row in self._versions(target, own=True).items() if one != state and row.get("device") == manifest.get("device", "")]
        kept, sure = max([self._moment(), *(at + 1 for at in before)]), self._clocks_agree()
        dates = {"kept": kept, "seen": None if notice else self._moment(), "sure": sure}
        if was and self._readable(target, state):       # replaced once more: its time here starts again, and a choice stays one
            again = {**was, **dates, "winner": winner, "picked": picked or bool(was.get("picked")), "auto": auto and bool(was.get("auto"))}
            if (again["seen"] is None, again["picked"]) != (was.get("seen") is None, bool(was.get("picked"))) or abs(kept - was["kept"]) > 600:
                self.engine.save(target.zone, f"version:{state}", again)
                self.changed(target.app)
            return False
        if label and label != target.zone:
            manifest = self._carried(target, {**manifest, "state": state}, label)
        record = {"state": state, "snapshot": manifest["_snapshot"], "manifest": manifest["_blobs"], "device": manifest.get("device", ""),
                  "device_name": manifest.get("_device_name") or (self.device_name if manifest.get("device") == self.device else ""),
                  "time": ((manifest.get("used") or {}).get("at") or 0) // 1000 or manifest.get("created") or self._moment(), "size": travels(manifest), "winner": winner,
                  **dates, "picked": picked, "auto": auto, "part": part_of(manifest),
                  "large": sorted({(entry["h"], entry["large"], entry["s"]) for rows in (manifest["files"], *manifest["arch_files"].values())
                                   for entry in rows.values() if entry.get("large")})[:200]}
        if not travels(manifest) and not any(entry["t"] != "d" for entry in view(manifest, self.arch).values()) and \
                not any(dump.strip() for dump in (manifest.get("dconf") or {}).values()):
            return False                    # nothing in it
        ok, current = self.engine.save(target.zone, f"version:{state}", record)
        if not ok and not current:
            raise SnapshotAborted("the state that would be replaced couldn't be kept")
        self.changed(target.app)
        return ok

    def _readable(self, target: Target, state: str) -> bool:
        """Whether every piece of a kept version is in the account: one that was kept while a sweep ran may lack some."""
        record, zone = self.engine.get(target.zone, f"version:{state}")[1], self.engine.zone(target.zone)["zone"]      # type: ignore[index]
        own = [blob for blob, _generation in (record or {}).get("manifest") or []]                                     # type: ignore[union-attr]
        if not own or self.engine.missing(zone, own):
            return False
        try:
            manifest = self.remote_manifest(target, {**record, "owner": target.owner})      # type: ignore[dict-item]
        except SnapshotAborted:
            return False
        return (manifest.get("state") or state_of(manifest, None).id) == state and not self.engine.missing(zone, sorted(pieces(manifest)))    # type: ignore[union-attr]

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

    def _versions(self, target: Target, own: bool = False) -> dict[str, dict]:
        """{state id: record} of what is kept. ``own``: also the account's own state, where it is kept, too."""
        zone = self._zone(target)
        return {state: row for state, row in zone.versions.items() if own or state != (zone.head or {}).get("state")}      # type: ignore[misc]

    def _seen_since(self, target: Target, rows: dict[str, dict]) -> dict[str, int]:
        """{state id: when its VERSION_DAYS began}. The record's date counts where both clocks of the device that wrote it
        agreed; else it is any number, and the time counts since this device first had it, by two clocks that agree here."""
        noted, agree, out = self.local.get(f"dated:{target.app}", {}), self._clocks_agree(), {}
        dated = {}
        for state, row in rows.items():
            if not row.get("seen"):
                continue
            if row.get("sure") and row["seen"] <= self.now() + AHEAD:
                out[state] = row["seen"]
            elif state in noted and noted[state][0] == row["seen"]:
                dated[state], out[state] = noted[state], noted[state][1]
            elif agree:
                dated[state], out[state] = [row["seen"], self.now()], self.now()
        if dated != noted:
            self.local.put(f"dated:{target.app}", dated)
        return out

    def _zone(self, target: Target) -> records.Zone:
        """The app's records in the account, checked: what is bad is named in the log, the rest counts."""
        zone = records.read_zone(self.engine.all(target.zone), owner=target.owner)
        for error in zone.bad.values():
            log.warning("%s: %s", target.app, error)
        return zone

    def _head(self, label: str) -> tuple[int, dict | None]:
        """(version, the record) of the account's state. A bad one is none here; a sync stops for it before (Zone.stop)."""
        at, value = self.engine.get(label, "head")[:2]
        try:
            if label.startswith("appstate:"):
                return at, records.read_head(value) if value is not None else None     # type: ignore[return-value]
        except records.BadRecord:
            return at, None
        return at, value if isinstance(value, dict) and isinstance(value.get("snapshot"), str) and isinstance(value.get("manifest"), list) else None

    def _only_copies(self, target: Target, row: dict) -> int:
        """How many large files the version names that no other place is shown to have: not this device's folder, nor, by the
        account's state as it is now, another device than the version's. What can't be told counts."""
        if not row.get("large"):
            return 0
        held: dict[str, set[str]] = {}
        base, head = self.base_manifest(target), self._head(target.zone)[1]
        current = bool(head) and head.get("snapshot") == self.info(target.app).get("base")       # type: ignore[union-attr]
        for rel, entry in view(base, self.arch).items():
            if entry.get("large") and not entry.get("wanted"):
                if self._is_here(target, rel, entry) if entry["large"] == self.device else current:
                    held.setdefault(entry["h"], set()).add(entry["large"])
        return sum(1 for digest, device, _size in row["large"] if not held.get(digest, set()) - ({device} - {self.device}))

    def _is_here(self, target: Target, rel: str, entry: dict) -> bool:
        """Whether the file in the folder still is the one of the state synced last."""
        try:
            info = os.lstat(target.folder / rel)
            return _stat_key(info) == manifest_state({"files": {rel: entry}})[rel][1:] or (self._known(target.folder, info) or {}).get("h") == entry["h"]
        except OSError:
            return False

    def versions(self, app) -> list[dict]:
        """[{id, device, time, size, seen, until, only, part}], newest first. ``part``: what it holds where that isn't the whole
        state: "settings", the app's files stay as they are when it is used (decided); "emptied", it has none, and using it empties
        the folder. ``until``: when it goes by itself (s), VERSION_DAYS after
        its notice was seen; None: not while nobody has seen it, and never the newest one kept of each device (one with settings alone
        takes no place of one with files) or one with the only copy of a large file (``only``: how many, to be said before the person deletes it)."""
        target = self._target(app)
        rows = self._versions(target)
        only = {state: self._only_copies(target, row) for state, row in rows.items()}
        since, newest = self._seen_since(target, rows), {}      # type: ignore[var-annotated]
        swept = self._swept(target, rows, since, only)
        for state, row in rows.items():
            if row.get("auto"):
                continue
            for part in {"settings", "files" if row["part"] != "settings" else "settings"}:
                newest[row.get("device", ""), part] = max(newest.get((row.get("device", ""), part), (0, "")), (row.get("kept", 0), state))
        stays = {state for _kept, state in newest.values()}
        return sorted(({"id": state, "device": row.get("device_name") or row.get("device", ""), "time": row.get("time", 0),
                        "size": row.get("size", 0), "seen": bool(row.get("seen")), "only": only[state], "part": row["part"], "automatic": bool(row.get("auto")),
                        "until": swept.get(state) if row.get("auto") else since[state] + VERSION_DAYS * 86400 if state in since and state not in stays and not only[state] else None}
                       for state, row in rows.items()), key=lambda row: -row["time"])

    def _swept(self, target: Target, rows: dict[str, dict], since: dict[str, int], only: dict[str, int]) -> dict[str, int]:
        """45 d: {automatic version: when the sweep takes it}. Each one AUTOMATIC_HOURS after it was kept, the newest of its day
        AUTOMATIC_DAYS after; past AUTOMATIC_SHARE of the account's room, the oldest at once. Never by a time that can't be
        trusted (37), nor the only copy of a large file (31c)."""
        autos = sorted(((since[state], state) for state, row in rows.items() if row.get("auto") and state in since and not only[state]), reverse=True)
        room = int(((self.local.get("account_seen") or {}).get("usage") or {}).get("quota_bytes") or 0) * AUTOMATIC_SHARE
        out, days, total = {}, set(), 0
        for at, state in autos:
            total += rows[state].get("size", 0)
            out[state] = self.now() - 1 if room and total > room else at + (AUTOMATIC_DAYS * 86400 if at // 86400 not in days else AUTOMATIC_HOURS * 3600)
            days.add(at // 86400)
        return out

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
            made: list[str] = []
            try:
                for _attempt in range(3):
                    used = self._use_version(target, state, made)
                    if used is not None:
                        return used
                raise SnapshotAborted("The account is busy. Try again in a moment.")
            except (SyncStateError, SnapshotAborted, HubError):
                # Nothing was replaced. What was kept for it may lack pieces (another device swept meanwhile), and is in the folder.
                for one in dict.fromkeys(made):
                    with contextlib.suppress(HubError):
                        self._forget_version(target, one)
                raise

    def _use_version(self, target: Target, state: str, made: list[str]) -> list[str] | None:
        manifest = self._version(target, state)
        self._recover(target)
        self._settle(target)
        at, head = self._head(target.zone)
        if self._sweeping(head):                                    # type: ignore[arg-type]
            return None
        account = self.remote_manifest(target, head)                # type: ignore[arg-type]
        look = self.look(target, self.base_manifest(target))
        row = self._versions(target).get(state) or {}
        manifest = decided(manifest, look, account, self.arch, self._held_large(target, look),
                           undo=bool(row.get("picked")) and row.get("snapshot") in (head.get("line") or []))       # type: ignore[union-attr]
        choice = self._decide(target, None, look, manifest)
        if choice.act is Act.HOLD and choice.reason == "unreadable":
            raise SyncStateError("failed", f"{records.shown(self.info(target.app).get('unreadable') or target.name or target.app)} can't be read.")
        if choice.act is Act.HOLD:
            raise SyncStateError("large_database", "A large database of this version is only on another device.")
        if look["state"] and look["state"] != account.get("state"):
            _snapshot, mine = self.snapshot(target, None, self.base_manifest(target), look=look, now=account)
            if self._keep_state(target, mine, winner=self.device_name, notice=False, picked=True):
                made.append(look["state"])
        self._keep_state(target, {**account, "_blobs": head["manifest"], "_device_name": head.get("device_name")},     # type: ignore[index]
                         winner=self.device_name, notice=False, picked=True)
        if not self._steady(target, at):
            return None
        made.clear()
        if row.get("auto"):                 # 45 d, i: what the person chose is theirs, the sweep leaves it; seen now (45 g, l)
            saved, now = self.engine.save(target.zone, f"version:{state}", {**row, "auto": False, "picked": True, "seen": self._moment(), "sure": self._clocks_agree()})
            if not saved:                   # deleted or changed on another device since it was read
                return self._deleted_meanwhile(target, state)
        try:
            self.apply(target, manifest, sent=look, account={**account, "chosen": {key: value for key, value in manifest.items() if not key.startswith("_")}} if manifest["state"] != account.get("state") else account)
        except HubError as error:           # its pieces went: deleted on another device and swept since it was read
            if error.code != "blob_unknown":
                raise
            return self._deleted_meanwhile(target, state)
        self.local.delete(f"merged:{target.app}")                   # the account's list stays: what was turned down isn't offered
        self.use_log.seen(target.app, front=True, input=True)       # the person chose it here, now
        self.set_info(target.app, given_up=None, **({"emptied": _inode(target.folder)} if manifest.get("emptied") else {}))
        self.changed(target.app)
        return sorted(manifest["files"])

    def _deleted_meanwhile(self, target: Target, state: str) -> None:
        """Use This Version found the version changed under it: refused if it was deleted, else tried again. The folder is
        as it was (apply builds beside it)."""
        self.engine.fetch(target.zone)
        if state not in self._versions(target):
            raise SyncStateError("no_version", "That version isn't kept any more.")
        return None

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
        opened = self._opened(target) / state
        if opened.is_dir():
            os.chmod(opened, 0o700)
            remove_tree(opened)
        self.changed(target.app)

    def _held_large(self, target: Target, look: dict) -> set[str]:
        """The digests of the large files on this device: in the app's folder, or beside it for a version."""
        return {path.name for path in self._large_place(target).glob("*")} | {
            entry["h"] for rel, entry in view(look, self.arch).items() if entry.get("large") == self.device and (target.folder / rel).is_file()}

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

    def _needed(self, target: Target) -> set[str]:
        """The pieces of every state in the account, the manifests' own included."""
        return {blob for own, manifest in self._states(target) for blob in (*own, *pieces(manifest))}

    def _held_pieces(self, zone: str) -> set[str]:
        try:
            return records.read_blobs(self.engine.list_blobs(zone))
        except records.BadRecord as error:
            raise SnapshotAborted(str(error)) from None

    def _large_named(self, target: Target) -> set[str]:
        return {entry["h"] for _own, manifest in self._states(target) for rows in (manifest["files"], *manifest["arch_files"].values())
                for entry in rows.values() if entry.get("large")}

    def _states(self, target: Target):
        """(its own pieces, the manifest) of every state in the account."""
        zone = self._zone(target)
        try:
            zone.stop()                     # what a bad one names can't be known
            if "old" in zone.bad:
                raise zone.bad["old"]
        except records.BadRecord as error:
            raise SnapshotAborted(str(error)) from None
        for record in (zone.head, zone.old, *zone.versions.values()):
            if not record or not record.get("manifest"):
                continue
            own = [blob for blob, _generation in record["manifest"]]
            try:
                manifest = self.remote_manifest(target, {**record, "owner": target.owner})
            except HubError as error:
                if error.status != 404 or record is zone.head:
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
        head = self._head(target.zone)[1]
        if not head or self._sweeping(head) or not force and not head.get("sweep") and self.local.get(f"swept:{target.app}") == head.get("snapshot"):
            return 0
        self.engine.fetch(target.zone)
        head, zone = self._head(target.zone)[1] or {}, info["zone"]
        plain = {key: value for key, value in head.items() if key != "sweep"}
        if not head or self._sweeping(head) or self.use_log.now() is None:
            return 0
        if not self._held_pieces(zone) - self._needed(target):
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
            extra = sorted(self._held_pieces(zone) - needed)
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
        """The version's files in a folder of their own, whole and read-only, with the times they had. Looked at again each
        time it is given: an app that could write there has no say in what another one merges."""
        target = self._target(app)
        if not re.fullmatch(r"[0-9a-f]{32}", state):
            if copy := next((one for one in self._copies(target.app) if one.name == state), None):
                return copy
            raise SyncStateError("no_version", "That version isn't kept any more.")
        place = self._opened(target) / state
        with self._asked(target):
            note = self.root / "manifests" / f"opened-{state}.json"
            if place.is_dir() and note.is_file() and state not in self._versions(target):
                manifest = json.loads(note.read_text())     # tidied away on another device while the app is in the middle of it
                if self._sound(place, manifest):
                    return place
            manifest = self._version(target, state)
            if place.is_dir():
                if self._sound(place, manifest):
                    os.utime(place)             # used: not tidied away for a while
                    return place
                os.chmod(place, 0o700)
                remove_tree(place)
            place.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if sum(entry["s"] for entry in view(manifest, self.arch).values() if entry["t"] == "f" and not entry.get("large")) > \
                    shutil.disk_usage(place.parent).free:
                raise OSError(errno.ENOSPC, "no room for the version")
            write_note(note, plain(manifest))
            staging, cache = place.with_name(f"{state}-{secrets.token_hex(4)}"), {}
            staging.mkdir(mode=0o700)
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
                try:
                    staging.rename(place)
                except OSError:
                    if not place.is_dir():
                        raise
                    remove_tree(staging)        # asked for twice at once: the other one was faster
            except BaseException:
                remove_tree(staging)
                raise
        for root, _dirs, _files in os.walk(place, topdown=False):
            os.chmod(root, 0o500)
        return place

    def _opened(self, target: Target) -> Path:
        """Where versions are unpacked: a folder for each account, in ~/.var/app, which Flatpak keeps from apps that may read
        the rest of the home folder."""
        home = Path.home()
        root = home / ".var/app/.luma-connect-sync" if self.versions_root.is_relative_to(home / ".local") else self.versions_root.parent
        return root / "opened" / hashlib.sha256(self.engine.bundle().account.encode()).hexdigest()[:24] / target.app

    def _sound(self, place: Path, manifest: dict) -> bool:
        """Whether what was unpacked is still the version, and nothing else."""
        want = view(manifest, self.arch)
        folders = {above.as_posix() for rel in want for above in Path(rel).parents} | {rel for rel, entry in want.items() if entry["t"] == "d"}
        try:
            root = digests.open_folder(place)
            try:
                for rel, info in digests.everything(place):
                    entry = want.get(rel)
                    if stat.S_ISDIR(info.st_mode):
                        if rel not in folders:
                            return False
                    elif entry is None or entry["t"] != ("l" if stat.S_ISLNK(info.st_mode) else "f" if stat.S_ISREG(info.st_mode) else "") or \
                            (os.readlink(place / rel) != entry["to"] if entry["t"] == "l" else self.digests.file(root, rel, info).h != entry["h"]):
                        return False
                return all(os.path.lexists(place / rel) for rel, entry in want.items() if not entry.get("large"))
            finally:
                os.close(root)
        except (OSError, digests.Changed, digests.Unreadable, digests.TooMuch):
            return False

    def seen(self, app, state: str) -> None:
        """The person saw the notice: from now on the version goes after VERSION_DAYS."""
        target = self._target(app)
        rows = self._versions(target)
        if state.startswith("both-"):
            self.engine.save(target.zone, f"said:{state}", {"at": self.now()})
            states = [row["state"] for row in rows.values() if row.get("device") == self.device and not row.get("seen")]
        else:
            states = [state] if state in rows and not rows[state].get("seen") else []
        for one in states:
            self.engine.save(target.zone, f"version:{one}", {**rows[one], "seen": self._moment(), "sure": self._clocks_agree()})
        if states or state.startswith("both-"):
            self.changed(target.app)

    def _devices(self) -> dict[str, dict]:
        """Every device of the account, also one that was removed: {id: {device, name, class, last_seen (s)}}."""
        try:
            rows = records.read_devices((self.account_state() or {}).get("devices") or [])
        except records.BadRecord as error:
            log.warning("%s", error)
            return {}
        return {row["device"]: {"device": row["device"], "name": row.get("name") or "", "class": row.get("class") or "computer",
                                "last_seen": (row.get("last_seen_at") or 0) // 1000 or None} for row in rows}

    def _elsewhere(self, target: Target) -> list[dict]:
        """The large files of the state in use here that aren't on this device: [{path, size, device, wanted}]. ``wanted``: nobody
        has shown that the device, the last known to have it, still does."""
        if self.info(target.app).get("owner") != target.owner or not self.info(target.app).get("base"):
            return []
        return [{"path": rel, "size": entry["s"], "device": entry["large"], "wanted": bool(entry.get("wanted"))} for rel, entry in sorted(view(passed_on(self.base_manifest(target)), self.arch).items())
                if entry.get("large") and (entry["large"] != self.device or entry.get("wanted")) and unit_of(rel) == rel and not (target.folder / rel).is_file()]

    def give_up(self, app, path: str) -> None:
        """The person waits no longer for a large file nobody has shown to have: it goes from the state with the next sync."""
        target = self._target(app)
        rows = view(passed_on(self.base_manifest(target)), self.arch)
        found = [entry["h"] for rel, entry in rows.items() if entry.get("wanted") and records.shown(unit_of(rel)) == path]
        self.set_info(target.app, given_up=sorted({*(self.info(target.app).get("given_up") or ()), *found}))
        self.changed(target.app)

    def only_elsewhere(self, app) -> list[tuple[str, str]]:
        """For the app (LeftOut): its files that are on another device only, with that device's name."""
        names = self._devices()
        return [(records.shown(row["path"]), (names.get(row["device"]) or {}).get("name", "")) for row in self._elsewhere(self._target(app))]

    def devices(self) -> list[dict]:
        """The devices that have what no other has and weren't seen for GONE_DAYS: [{device, name, class, last_seen,
        apps: [{app, name}]}]. Large files stay on their device; changes are there until they are sent (``unsent:``)."""
        from .appdata import targets
        known, out, now = self._devices(), {}, self.now()
        for app, target in sorted(targets(self.device).items()):
            if not target.syncs:
                continue
            marks = self._zone(target).marks
            only = {row["device"] for row in self._elsewhere(target)} | {name[7:] for name in marks if name.startswith("unsent:")}
            for device in only - {self.device}:
                row = known.get(device)
                gone = marks.get(f"gone:{device}")
                if row is None or now - (row["last_seen"] or 0) < GONE_DAYS * 86400 or gone and gone["at"] >= (row["last_seen"] or 0):
                    continue
                out.setdefault(device, {**row, "apps": []})["apps"].append({"app": app, "name": target.name or app})
        return sorted(out.values(), key=lambda row: row["last_seen"] or 0)

    def remove_device(self, device: str) -> None:
        """Take a device off the list of devices(). It stays in the account, and is listed again if it comes back and goes."""
        from .appdata import targets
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
        lately = [row for row in versions.values() if not row.get("picked") and not row.get("auto") and abs(self.now() - row["kept"]) < FLIP_DAYS * 86400]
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
            return "problem", "unreadable", {"path": records.shown(info["unreadable"])}
        if state == "held":
            return {"no-room": "problem", "no-room-here": "problem", "unreadable": "problem", "too-much": "problem", "name-refused": "problem", "large-database": "held"}.get(reason, "waiting"), reason, detail
        if state == "waiting":
            return "problem" if reason in ("missing-folder", "clock") else "waiting", reason, detail
        if large := self._elsewhere(target):
            names = self._devices()
            devices = sorted({(names.get(row["device"]) or {}).get("name", "") for row in large})
            wanted = [{"path": records.shown(row["path"]), "device": (names.get(row["device"]) or {}).get("name", "")} for row in large if row["wanted"]]
            return "held", "large-files", {"device": devices[0], "devices": devices, "count": len(large), "size": sum(row["size"] for row in large),
                                           **({"wanted": wanted} if wanted else {})}
        if (older := self.older_devices()) and self._head(target.old_zone)[1]:     # what is sent here doesn't arrive there
            return "held", "older-device", {"device": older[0], "devices": older}
        return "synced", "", {}

    def overview(self) -> list[dict]:
        """[{app, name, status, reason, since, detail, versions, until, notice}] of the apps on this device. ``until``: when the
        next version goes by itself, or None."""
        from .appdata import targets
        out = []
        for app, target in sorted(targets(self.device).items()):
            info = self.info(app)
            versions = self._versions(target) if target.syncs else {}
            status, reason, detail = self._words(target, info)
            out.append({"app": app, "name": target.name or app, "status": status, "reason": reason, "since": info.get("last_synced") or None,
                        "detail": detail, "versions": len(versions) + len(self._copies(app)), "notice": self._notice(target, versions),
                        "until": min((row["until"] for row in self.versions(target) if row["until"]), default=None) if versions else None})
        return out

    def other_state(self, app) -> dict | None:
        """The newest other version the app hasn't merged yet: {id, device, time}. The same one until merged(), whatever comes
        or is tidied away meanwhile: the app may be in the middle of it. A person's Delete here ends it early, and a state
        taken from another device that merged it."""
        target = self._target(app)
        key, zone = f"offered:{target.app}", self.engine.zone_id(target.zone)
        given = self.local.get(key)
        rows = self._versions(target)
        done = self.local.get(f"merged:{target.app}", [])
        shared = [one for one in (self.base_manifest(target) or {}).get("merged") or [] if one not in rows or not self._holds_for_it(target, rows[one])]
        if given and given["row"]["id"] in shared:      # merged on another device, and this one has taken what came of it
            self.local.delete(key)
        elif given and given["zone"] == zone and ((self._opened(target) / given["row"]["id"]).is_dir() or given["row"]["id"] in rows):
            return given["row"]
        row = next(({name: row[name] for name in ("id", "device", "time")} for row in self.versions(target)
                    if row["id"] not in done and row["id"] not in shared and not rows[row["id"]].get("picked") and not row["automatic"] and not row["part"]), None)    # settings aren't merged by apps, nor an earlier state of the account's
        if row:
            try:
                self.open_version(target, row["id"])    # whole on this device before it is promised
            except (HubError, SyncStateError) as error:
                log.info("%s: the other state can't be read now: %s", target.app, error)
                return None
            self.local.put(key, {"zone": zone, "row": row})
        return row

    def _holds_for_it(self, target: Target, record: dict) -> bool:
        """Whether this device keeps large files with the version that aren't in its folder: another device merged it without
        having them, and only the app here can fetch them back."""
        kept = {path.name for path in self._large_place(target).glob("*")} & {digest for digest, _device, _size in record.get("large") or []}
        return bool(kept - {entry["h"] for rel, entry in view(self.base_manifest(target), self.arch).items()
                            if entry.get("large") and (target.folder / rel).is_file()})

    def merged(self, app, state: str) -> None:
        """The app's own folder holds both now. The version stays. The next state sent from here says so (look)."""
        target = self._target(app)
        done = [known for known in self.local.get(f"merged:{target.app}", []) if known != state]
        self.local.put(f"merged:{target.app}", [*done, state][-200:])
        self.local.delete(f"offered:{target.app}")

    def _offered(self, app: str) -> str:
        return ((self.local.get(f"offered:{app}") or {}).get("row") or {}).get("id", "")
