# SPDX-License-Identifier: Apache-2.0
"""Earlier states of an app that the account still has.

The zone's head names only the newest state, but nothing deletes the pieces of the ones before it while the zone is
there. Their manifests are found by opening the small pieces; a state that is fetched becomes a kept version on this
device (Settings, Versions). Nothing in the app's folder or in the account changes."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

from . import crypto
from .appdata import INSTALLED, MANIFEST_PIECE, SETTINGS_COPY, AppData, SnapshotAborted, Target, check_manifest, settings_rows, short_name, view
from .hub import HubError

MOST = 1000                 # states looked at, the newest pieces first


class Earlier:
    def __init__(self, data: AppData, target: Target) -> None:
        self.data, self.target, self.engine = data, target, data.engine
        row = self.engine.zone(target.zone, create=False)
        self.zone: str | None = row["zone"] if row else None
        self.unread = 0         # pieces of states that are too large to be put together without their head

    def _manifest(self, body: bytes) -> dict | None:
        try:
            manifest = json.loads(body)
            if not isinstance(manifest, dict) or json.dumps(manifest, sort_keys=True).encode() != body:
                return None
            return {**check_manifest(self.target, manifest), "_snapshot": hashlib.sha256(body).hexdigest()[:32]}
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError, SnapshotAborted):
            return None

    def states(self) -> list[dict]:
        """The manifests of this app and publisher in the account, newest first, without the current one."""
        if self.zone is None:
            return []
        self.engine.fetch(self.target.zone)
        _version, head = self.engine.get(self.target.zone, "head")
        largest = crypto.padme(MANIFEST_PIECE) + 1024
        found, starts, ends = {}, [], []
        rows = [row for row in self.engine.list_blobs(self.zone) if row["size"] <= largest]
        for row in sorted(rows, key=lambda one: -one.get("created_at", 0)):
            try:
                piece = self.engine.get_blob(self.zone, row["id"])
            except crypto.CryptoError:
                continue
            if piece.startswith(b'{"app": '):
                if len(piece) < MANIFEST_PIECE:
                    if manifest := self._manifest(piece):
                        found[manifest["_snapshot"]] = manifest
                else:
                    starts.append(piece)
            elif piece.endswith(b'}') and b'"version_date": ' in piece[-400:]:
                ends.append(piece)
            if len(found) + len(starts) >= MOST:
                break
        for start in starts:
            whole = [manifest for end in ends if (manifest := self._manifest(start + end))]
            found.update({manifest["_snapshot"]: manifest for manifest in whole})
            self.unread += not whole
        found.pop(head.get("snapshot") if isinstance(head, dict) else None, None)
        return sorted(found.values(), key=lambda one: -int(one.get("created") or 0))

    def rows(self, names: dict[str, str]) -> list[dict]:
        out = []
        for manifest in self.states():
            files = [entry for entry in view(manifest, self.data.arch).values() if entry["t"] == "f"]
            out.append({"state": manifest["_snapshot"], "from": names.get(str(manifest.get("device"))) or "another device",
                        "at": time.strftime("%Y-%m-%d %H:%M", time.localtime(int(manifest.get("created") or 0))),
                        "files": len(files), "bytes": sum(entry["s"] for entry in files),
                        "settings": len(settings_rows(manifest.get("dconf") or {}))})
        return out

    def keep(self, state: str, names: dict[str, str]) -> str:
        """The state as a version on this device; its label."""
        manifest = next((one for one in self.states() if one["_snapshot"] == state), None)
        if manifest is None or self.zone is None:
            raise SnapshotAborted("the account doesn't have that state")
        files = {rel: entry for rel, entry in view(manifest, self.data.arch).items() if entry["t"] == "f" and entry.get("mt", 0) >= INSTALLED}
        size = sum(entry["s"] for entry in files.values())
        self.data.versions_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if shutil.disk_usage(self.data.versions_root).free < size + 256 * 1024 ** 2:
            raise SnapshotAborted(f"there isn't enough free space for {size // 1024 ** 2 + 1} MB")
        cache: dict[str, bytes] = {}

        def fill(folder: Path) -> None:
            for rel, entry in files.items():
                (folder / rel).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    self.data._assemble(self.zone, entry, folder / rel, cache)
                except HubError as error:
                    if error.status == 404:
                        raise SnapshotAborted(f"the account doesn't have all of {rel} any more") from None
                    raise
                os.utime(folder / rel, ns=(entry["mt"], entry["mt"]))
            if settings_rows(manifest.get("dconf") or {}):
                (folder / SETTINGS_COPY).write_text(json.dumps(manifest["dconf"]))
        when = time.strftime("%Y-%m-%d %H.%M", time.localtime(int(manifest.get("created") or 0)))
        who = f"{short_name(names.get(str(manifest.get('device'))))} (state of {when})"
        before = {row["label"] for row in self.data.kept_versions(self.target.app)}
        self.data._keep_state(self.target, who, fill)
        rows = [row for row in self.data.kept_versions(self.target.app) if row["device"].startswith(who)]
        new = [row for row in rows if row["label"] not in before] or rows
        if not new:
            raise SnapshotAborted("that state has no files or settings")
        return new[0]["label"]
