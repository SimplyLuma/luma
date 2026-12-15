# SPDX-License-Identifier: Apache-2.0
"""Earlier states of an app that the account still has.

A place's head names only the newest state. The pieces of the ones before it stay: in the place older versions of Luma use
until it is emptied, in the new one until they are swept. Their manifests are found by opening the small pieces. The states
another one took the place of are kept automatically, too (45 a), until the sweep of 45 d: they are listed with them. A state
that is fetched becomes a kept version in the account, like any other (an automatic one: the person's from then on, so the
sweep of 45 d leaves it, 45 i); nothing in the app's folder changes."""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable

from . import appdata_records as records, crypto
from .account import SyncStateError
from .appdata import AppData, check_manifest
from .appfiles import MANIFEST_PIECE, SnapshotAborted, Uploads, pieces, state_of, travels, view
from .apptargets import Target
from .engine import MAX_BLOB
from .hub import HubError
from .startedover import settings_rows

log = logging.getLogger("luma-connect-sync")
MOST = 1000                 # states looked at in each place, the newest pieces first


class Earlier:
    def __init__(self, data: AppData, target: Target) -> None:
        self.data, self.target, self.engine = data, target, data.engine
        self.unread = 0         # pieces of states that are too large to be put together without their record
        self.partly: set[str] = set()       # states whose files aren't all there any more

    def _manifest(self, *parts: bytes) -> dict | None:
        """The state these pieces are the bytes of, if they are one of this app and publisher."""
        body = b"".join(parts)
        try:
            if json.dumps(json.loads(body), sort_keys=True).encode() != body:
                return None
            manifest = check_manifest(self.target, body)
        except (ValueError, RecursionError, SnapshotAborted):
            return None
        return {**manifest, "state": manifest.get("state") or state_of(manifest, None).id, "_parts": parts,     # type: ignore[union-attr]
                "_snapshot": hashlib.sha256(body).hexdigest()[:32]}

    def _in(self, label: str) -> list[dict]:
        """Every state whose pieces are in one place of the account."""
        there = self.engine.zone(label, create=False)
        if there is None:
            return []
        largest = min(crypto.padme(MANIFEST_PIECE) + 1024, MAX_BLOB)
        found, starts, ends = [], [], []
        rows = [row for row in self.engine.list_blobs(there["zone"]) if row["size"] <= largest]
        for row in sorted(rows, key=lambda one: -(one.get("created_at") or 0)):
            try:
                piece = self.engine.get_blob(there["zone"], row["id"])
            except crypto.CryptoError:
                continue
            except HubError as error:
                if error.status != 404:
                    raise
                continue                        # swept meanwhile
            if piece.startswith(b'{"app": '):
                if len(piece) < MANIFEST_PIECE:
                    found.append(self._manifest(piece))
                else:
                    starts.append(piece)
            elif piece.endswith(b"}") and b'"version_date": ' in piece[-400:]:
                ends.append(piece)
            if len(found) + len(starts) >= MOST:
                break
        for start in starts:
            whole = [manifest for end in ends if (manifest := self._manifest(start, end))]
            found += whole
            self.unread += not whole
        states = [{**self.data._judged(manifest), "_label": label} for manifest in found if manifest]      # type: ignore[dict-item]
        gone = self.engine.missing(there["zone"], sorted({piece for manifest in states for piece in pieces(manifest)}))
        for manifest in states:
            manifest["_whole"] = not gone & pieces(manifest)
        return states

    def states(self) -> list[dict]:
        """The states that can be fetched and are neither the account's nor kept as a version, newest first; what has the same
        content is one."""
        self.unread, self.partly = 0, set()
        self.engine.refresh_zones()
        for label in (self.target.zone, self.target.old_zone):
            if self.engine.zone(label, create=False) is not None:
                self.engine.fetch(label)
        _at, head = self.data._head(self.target.zone)
        known = {(head or {}).get("state"), *(state for state, row in self.data._versions(self.target, own=True).items() if not row.get("auto"))}
        if not head and (old := self.data._head(self.target.old_zone)[1]):
            known.add(state_of(self.data.remote_manifest(self.target, old, self.target.old_zone), None).id)      # type: ignore[union-attr]
        out: dict[str, dict] = {}
        for manifest in sorted(self._in(self.target.zone) + self._in(self.target.old_zone), key=lambda one: -int(one.get("created") or 0)):
            if manifest["state"] and manifest["state"] not in known and (travels(manifest) or settings_rows(manifest["dconf"])
                                                                         or any(entry["t"] != "d" for entry in manifest["files"].values())):
                if manifest["_whole"]:          # the account's list of old states names one by its files alone (_tell_old)
                    out.setdefault(manifest["state"], manifest)
                else:
                    self.partly.add(manifest["state"])
        self.partly -= set(out)
        automatic = {state: row for state, row in self.data._versions(self.target).items() if row.get("auto")}
        for state in set(out) & set(automatic):
            out[state] = {**out[state], "_automatic": automatic[state]}
        for state, row in automatic.items():
            if state not in out:            # its pieces weren't among those looked at: read through its record
                try:
                    manifest = self.data.remote_manifest(self.target, {**row, "owner": self.target.owner})
                except SnapshotAborted:
                    self.partly.add(state)
                    continue
                except HubError as error:
                    if error.status != 404:
                        raise
                    self.partly.add(state)
                    continue
                out[state] = {**manifest, "state": state, "_label": self.target.zone, "_whole": True, "_automatic": row}
        return sorted(out.values(), key=lambda one: -int(one.get("created") or 0))

    def before_it_began_anew(self, old: dict, since: int, known: set[str], tell: bool, began_anew: Callable[[dict], bool]) -> bool:
        """``old`` is a state of the old place whose app began anew, or that replaced much, and no device here saw what its
        device had sent before. Keeps the newest of those, made after ``since`` and not ``known``, that isn't such a one itself."""
        found = [one for one in self._in(self.target.old_zone) if one["_whole"] and one["_snapshot"] not in {old["snapshot"], *known} and one.get("device") == old.get("device")
                 and since <= int(one.get("created") or 0) <= int(old.get("created") or 0) and travels(one)]

        def order(one: dict) -> tuple:
            return int(one.get("created") or 0), max((entry["mt"] for entry in one["files"].values() if entry["t"] == "f"), default=0)
        for one in sorted(found, key=order, reverse=True):
            if not began_anew(one):
                self._keep(one, str(old.get("device_name") or ""), notice=tell, picked=False)
                return True
        return False

    def rows(self, names: dict[str, str]) -> list[dict]:
        out = []
        for manifest in self.states():
            files = [entry for entry in view(manifest, self.data.arch).values() if entry["t"] == "f"]
            out.append({"state": manifest["state"], "kind": "automatic" if manifest.get("_automatic") else "earlier",
                        "from": names.get(str(manifest.get("device"))) or "another device",
                        "time": ((manifest.get("used") or {}).get("at") or 0) // 1000 or int(manifest.get("created") or 0),
                        "files": len(files), "bytes": sum(entry["s"] for entry in files), "settings": len(settings_rows(manifest["dconf"]))})
        return out

    def keep(self, state: str, names: dict[str, str]) -> str:
        """The state as a kept version, on every device; its id."""
        with self.data._asked(self.target):
            versions = self.data._versions(self.target)
            if state in versions and not versions[state].get("auto"):
                return state                            # fetched already
            if state in versions:
                return self._own(state)
            manifest = next((one for one in self.states() if one["state"] == state), None)
            if manifest is None:
                raise SnapshotAborted(f"The account doesn't have {'all of ' if state in self.partly else ''}that state any more.")
            for _attempt in range(3):
                at, head = self.data._head(self.target.zone)
                if self.data._sweeping(head):
                    break
                source = self.engine.zone(manifest["_label"], create=False)
                if source is None or self.engine.missing(source["zone"], sorted(pieces(manifest))):
                    raise SnapshotAborted("The account doesn't have all of that state any more.")
                self._keep(manifest, names.get(str(manifest.get("device"))) or "")
                if self.data._steady(self.target, at, state):
                    return state
            if state in self.data._versions(self.target) and not self.data._readable(self.target, state):
                self.data._forget_version(self.target, state)
            raise SnapshotAborted("The account is busy. Try again in a moment.")

    def _own(self, state: str) -> str:
        """An automatic version the person asked for: theirs from now on, so the sweep of 45 d leaves it, as any other kept one."""
        for _attempt in range(3):
            row = self.data._versions(self.target).get(state)
            if row is None or not self.data._readable(self.target, state):
                raise SnapshotAborted("The account doesn't have all of that state any more.")
            if not row.get("auto"):
                return state
            ok, _current = self.engine.save(self.target.zone, f"version:{state}", {**row, "auto": False, "picked": True, "seen": row.get("seen") or self.data._moment()})
            if ok:
                self.data.changed(self.target.app)
                return state
        raise SnapshotAborted("The account is busy. Try again in a moment.")

    def _keep(self, manifest: dict, name: str, notice: bool = False, picked: bool = True) -> None:
        label, blobs = manifest["_label"], []
        if label == self.target.zone:                   # its own pieces have no other name; the same ones again aren't sent
            uploads = Uploads(self.engine, self.engine.zone(label)["zone"], self.data.root / f".spool-{manifest['_snapshot'][:8]}")     # type: ignore[index]
            try:
                blobs = [uploads.add(part, crypto.padme(len(part))) for part in manifest["_parts"]]
                uploads.send()
            finally:
                uploads.close()
        # "picked": the person asked for it, so no app is told to merge it, and nobody hears that it was replaced
        self.data._keep_state(self.target, {**{key: value for key, value in manifest.items() if key not in ("_parts", "_label", "_whole")}, "_blobs": blobs, "_device_name": name},
                              winner="", notice=notice, picked=picked, label=label)
