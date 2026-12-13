# SPDX-License-Identifier: Apache-2.0
"""Notes to a sync host one change at a time, with versions and pictures.

The protocol is plain HTTP and JSON, and nothing in it is particular to the Luma
Hub: any host that answers ``GET <host>/api/hub/sync/capabilities`` with
``notes_delta`` can hold a device's notes, so the source of truth can move (to
a person's own machine, say) without the device changing how it talks.

- Each note carries an etag: the SHA-256 of its canonical content. A change is
  sent with the etag this device last had acknowledged (``base_etag``); the
  host applies it only if its copy is still that version.
- When the host's copy moved on (edited somewhere else), the change is not
  applied and the host sends its copy back. Nothing is thrown away: the host's
  copy is kept on this device as a separate page ("… (other copy)"), and this
  device's version then goes up as the current one.
- A change refused although it named the version the host holds is not a
  conflict: the host keeps that page for another device. Nothing is copied;
  the change is not resent until the page changes here or there. The same
  version of a page is never kept here twice.
- A page deleted here is deleted there only if the host still holds the
  version this device last saw; otherwise the host's newer copy comes back here.
- Pictures are sent once. The host names the ones it lacks, by content
  address, after accepting the notes that use them; this device keeps a list
  of what it still owes, so a picture the host could not take yet (rate
  limit, a dropped connection) goes up later without the note being resent.
  A host may refuse a picture for good reasons with a stable code:
  ``note_storage_full`` (507) is not retried until the host reports less
  storage in use or a picture is removed from a page here; a picture refused
  as ``note_image_too_large`` (413) is never retried, and Notes offers to
  shrink it. Text keeps syncing either way. A page restored from Recently
  Deleted goes up again, and the host names any picture it has since swept.
  The host only names missing pictures for pages it is sent, so each picture
  this device's pages use is also checked against the host (``HEAD``), once
  and again every day, and one the host lacks goes up: a page sent before
  the host kept pictures, or whose picture never made it, is not left without.
- A picture the host does not have (404) never keeps a page out: the page is
  taken with that picture shown as missing, and the picture is asked for
  again every few minutes until the device that has it sends it.
- Only what changed since the last acknowledgement travels, in one request.
- Handwriting and voice recordings travel like pictures (content-addressed
  blobs: ``<sha>.ink``, ``<sha>.ogg``) but are named only by the page's
  details (``meta`` runs), never in ``attachments``: older Notes count
  attachments in a page's version and fetch each one as a picture. The host
  keeps every blob a page's attachments or details name. A recording that is
  not here yet never holds a page back; an ink layer from the host is merged
  with this device's (notes_ink), so both devices end on the same snapshot.
- Changes travel both ways. Before sending, the device asks whether the
  account moved since it last looked; if so it reads the host's pages and
  takes every page added or changed elsewhere, with its pictures. A page
  changed both here and there keeps both versions, once. A page deleted
  elsewhere goes to Recently Deleted here, with any change made here since:
  the host's record of the deletion is the proof (connect_notes_deletions.py).
  A page the host has neither in its list nor a record of goes up again. A device with
  a library of its own merges by page id on its first pull: nothing is
  duplicated.
- The library itself says which version of each page was last synced
  (notes_versions.py), and that goes before the sync state: an older library
  put back from a backup takes the host's versions, and sends none of its own.
  Where nothing says whether a page was written in, the host's version is the
  page and the one found here is kept beside it.

- A page changed both here and there is merged line by line against the
  version both had, which the library keeps for most pages (notes_merge.py):
  two ticks on one list are one page with both. Two versions stay only where
  that is not certain.

- A page's details (formatting, icon, place, the page it is inside) travel
  beside its text, as the standalone Notes app sends them, and folders and the
  sidebar order follow through the account's ``notes-layout`` list
  (notes_layout_sync.py) on hosts that offer ``notes_layout`` 2.

Hosts without the capability get the whole-library snapshot, as before.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Callable

from . import notes_clearing, notes_merge, notes_versions
from .connect_guard import mass_drop
from .connect_notes_clearing import OFFERED, cleared_pages, deletion_stands, follow, pass_on
from .connect_notes_deletions import (
    _changes, _Later, _looked, brought_back, follow_records, forget_listed, library_changed,
    move_to_recently_deleted, not_brought_back, still_deleted,
)
from .notes_attachments import (
    MIME_TYPES, STORAGE_FULL, TOO_LARGE, PictureError, attachments_directory, picture_digest,
    referenced_pictures, store_picture, write_sync_status,
)
from .notes_backend import Note, NoteChangedError, NotesStore, _clean_note_title
from .notes_sync_metadata import INK_TYPE, RECORDING_TYPE, detail_blobs, is_recording as _recording
from .notes_crdt import covers as _covers, unb64 as _unb64

CAPABILITY_TTL_SECONDS = 6 * 3600
MAX_BATCH_NOTES = 200
MAX_BATCH_BYTES = 4 * 1024 * 1024
CONFLICT_SUFFIX = " (other copy)"
# How many kept versions are remembered, so the same one is never kept twice.
MAX_KEPT_VERSIONS = 1000
# While pictures wait for storage, how often the host is asked how much of
# it is in use (a removed picture here retries at once, without asking).
USAGE_RECHECK_SECONDS = 600
# How often a picture this device's pages use is checked against the host,
# and at most how many are checked in one pass.
BLOB_RECHECK_SECONDS = 24 * 3600
MAX_BLOB_CHECKS = 50
# How often a picture the host did not have is asked for again.
ABSENT_RECHECK_SECONDS = 600
# What fetching a picture came to: here now, try again later (the page waits),
# or the host does not have it (the page is taken without it).
PICTURE_HERE, PICTURE_LATER, PICTURE_ABSENT = "here", "later", "absent"
# The host's pages are read again at least this often even when the account
# revision says nothing moved.
FULL_PULL_SECONDS = 900
# The host lists at most this many pages; a list this long may be cut short,
# so pages missing from it are not taken as deleted.
HOST_LIST_LIMIT = 5000
# An empty list from the host never empties a library of this many synced pages.
MASS_DELETE_FLOOR = 5
OBJECT = "\ufffc"
# Media types of the blobs a page uses: pictures, its ink layer, its recordings.
BLOB_TYPES = {**MIME_TYPES, "ink": INK_TYPE, "ogg": RECORDING_TYPE}
# The host does not take this kind of blob (an older host): asked again a day later.
UNSUPPORTED = "unsupported"


def note_attachments(note: Note) -> list[str]:
    return sorted({picture_digest(name) for name in referenced_pictures(note.runs)})


def note_blobs(note: Note) -> list[str]:
    """Every blob this page needs on the host: pictures, its ink layer, its recordings."""
    return sorted(set(note_attachments(note)) | set(detail_blobs(note.runs)))


def note_etag(title: str, body: str, folder_id: str | None, favorite: bool, attachments) -> str:
    """The host's version recipe: SHA-256 of canonical JSON, sorted keys, no spaces."""
    canonical = json.dumps(
        {"attachments": sorted(set(attachments)), "body": body, "favorite": bool(favorite),
         "folder_id": folder_id, "title": title},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def local_etag(note: Note) -> str:
    return note_etag(note.title, note.body, note.folder_id, note.favorite, note_attachments(note))


def kept_version(note_id: str, etag: str) -> str:
    """The conflict-copy guard's key for one version of one page."""
    return f"{note_id}|{etag}"


def keep_other_copy(store: NotesStore, note: Note) -> Note | None:
    """Keep this version of a page as its own page, "… (other copy)", once.

    Notes calls this when a page changed elsewhere while it was being edited
    here: the person's text stays on the page and the other version is kept
    beside it. The guard is the one sync uses, so neither Notes nor sync keeps
    the same version twice. None when it was already kept.
    """
    title = note.title or "Untitled page"
    return store.keep_other_copy(kept_version(note.id, local_etag(note)), title=f"{title}{CONFLICT_SUFFIX}",
                                 body=note.body, runs=note.runs, folder_id=note.folder_id)


def held_by_document(store: NotesStore, note_id: str, item: dict) -> bool:
    """A page this device edits live (it has a Yjs document) never gets an "(other copy)" for a version that
    the document already holds, or that a device editing it live saved: those edits merge, and the
    document's version goes up next. A version from a device without documents is still kept as a copy."""
    page = store.page_state(note_id)
    if page is None:
        return False
    versions = page["versions"]
    entry = versions.get(str(item.get("etag", "")))
    if isinstance(entry, dict):
        try:
            if _covers(page["sv"], _unb64(str(entry.get("sv", "")))):
                return True
        except ValueError:
            pass
    origin = item.get("origin_device_id")
    return bool(origin) and any(isinstance(v, dict) and v.get("device") == origin for v in versions.values())


def placed_here(mine: Note, details: dict | None, pictures: list[str], known: dict | None, item: dict, folders,
                kinds=("ink", "ogg")) -> dict | None:
    """The text here is the one last synced (``known``: its ``etag`` and ``meta``), so a newer one from the host
    replaces it, though the page was moved here, or got another icon: what of that is this device's, to be done
    again on the host's version. None: the text or its formatting was changed here, or the page has blobs of these ``kinds`` that the host's version lacks."""
    from .notes_sync_metadata import digest
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    theirs = detail_blobs([run for run in meta.get("runs") or [] if isinstance(run, dict)])
    if not known or any(kind in kinds and sha not in theirs for sha, kind in detail_blobs(mine.runs).items()):
        return None
    changed = {}
    for folder in dict.fromkeys((mine.folder_id, item.get("folder_id"), None, *folders)):
        favorite = next((value for value in (mine.favorite, not mine.favorite) if known.get("etag") == note_etag(
            mine.title, mine.body, folder, value, pictures)), None)
        if favorite is not None:
            break
    else:
        return None
    if favorite != mine.favorite:
        changed["favorite"] = mine.favorite
    if details is None:
        return changed if folder == mine.folder_id else {**changed, "folder_id": mine.folder_id}
    for fields in ((), ("order",), ("mark",), ("parent",), ("parent", "order"), ("mark", "order"),
                   ("mark", "parent", "order")):
        if meta and digest({**details, **{key: meta.get(key) for key in fields}}) == known.get("meta"):
            if folder != mine.folder_id:
                fields = {*fields, "parent", "order"}
                changed["folder_id"] = mine.folder_id
            return {**changed, **{key: details[key] for key in fields}}
    if meta and known.get("meta"):
        return None   # The formatting was changed here: a box ticked, a link made.
    if folder != mine.folder_id:
        return {**changed, "folder_id": mine.folder_id, "parent": details["parent"], "order": details["order"]}
    return changed


def _sent_hash(item: dict) -> str:
    """Everything sent for a note, so a folder rename is sent even though the
    note's version (which does not include the folder's name) is unchanged."""
    fields = {key: item[key] for key in sorted(item) if key != "base_etag"}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


class NotesDeltaSync:
    """One incremental exchange of this device's notes with a sync host."""

    def __init__(self, *, address: str, token: str, device_id: str, http, state: dict, scope: str,
                 store_path: Path, observed_at: int, clock: Callable[[], float] = time.time,
                 attachments: Path | None = None, away: dict | None = None) -> None:
        # {before, after, left}: another account was signed in here (Libraries.pages_away). ``left``: the pages
        # changed here in that time that couldn't be dealt with yet; after the first pass only those are looked at.
        self.away = away
        self.left: set[str] = set()
        self._waiting: set[str] = set()
        self.address = address
        self.token = token
        self.device_id = device_id
        self.http = http
        self.state = state
        self.scope = scope
        self.store_path = store_path
        self.observed_at = observed_at
        self.clock = clock
        self.attachments = attachments or attachments_directory()
        self.revision: int | None = None
        # Pages this run neither sends nor removes: what happened to them on the host is not known yet.
        self.held: set[str] = set()
        # Pages the host has nothing about, neither the page nor a deletion, though it answered in full.
        self.unrecorded: set[str] = set()
        # The library is not of the same time as the state: another one, or an older one, was put in place.
        self.other_library = False
        # Pages in Recently Deleted of an older library that were live when last synced.
        self.revived: set[str] = set()
        # Pages only the library knows as synced: one the host lacks without a word is not taken as deleted.
        self.recalled: set[str] = set()
        self.versions: dict[str, dict] = {}
        self._written = False

    # ------------------------------------------------------------ capability

    def supported(self) -> bool:
        """Whether the host speaks this protocol; asked once every few hours."""
        from .connect_sync import ConnectError, HubResponseError
        key = f"{self.scope}|capabilities"
        known = self.state.get(key, {})
        if (known and self.clock() - float(known.get("checked", 0)) < CAPABILITY_TTL_SECONDS
                and (known.get("notes_delta") or not self._has_spoken_delta())):
            return bool(known.get("notes_delta"))
        try:
            reply = self.http.get_json(f"{self.address}/api/hub/sync/capabilities", token=self.token)
            delta = int(reply.get("notes_delta", 0) or 0) >= 1
            blobs = int(reply.get("notes_blobs", 0) or 0) >= 1
            layout = int(reply.get("notes_layout", 0) or 0)
            deletions = int(reply.get("notes_deletions", 0) or 0)
            clears = int(reply.get(OFFERED, 0) or 0)
            usage = _usage(reply)
        except HubResponseError as error:
            # A host that predates the question answers it however it answers
            # an unknown path: 404, 405, or the 401 of its browser routes. Any
            # of those means "snapshots"; a token that really was revoked is
            # still caught by the snapshot request that follows.
            if error.status == 429 or error.status >= 500:
                raise
            delta = blobs = False
            layout = deletions = clears = 0
            usage = {}
        if not delta and self._has_spoken_delta():
            # A whole-library snapshot deletes there what this device lacks. A host that took changes
            # one by one before is only out of order now: nothing is sent until it answers again.
            raise ConnectError("The sync host did not answer as before. Notes will sync when it does.")
        if delta:
            self.state[f"{self.address}|notes-delta-spoken"] = True
        self.state[key] = {"notes_delta": delta, "notes_blobs": blobs, "notes_layout": layout,
                           "notes_deletions": deletions, OFFERED: clears, "checked": self.clock(), **usage}
        return delta

    def _has_spoken_delta(self) -> bool:
        """Whether this host address ever took note changes one by one, for any sign-in on this device."""
        if self.state.get(f"{self.address}|notes-delta-spoken"):
            return True
        return any(isinstance(value, dict) and key.startswith((f"{self.address}|", f"{self.scope}|"))
                   and (key.endswith("|notes-delta") or (key.endswith("|capabilities") and value.get("notes_delta")))
                   for key, value in self.state.items())

    def _refresh_usage(self) -> None:
        """Ask the host how much picture storage is in use, at most every
        few minutes, and only while pictures wait for storage."""
        key = f"{self.scope}|capabilities"
        known = self.state.setdefault(key, {})
        if self.clock() - float(known.get("usage_checked", 0) or 0) < USAGE_RECHECK_SECONDS:
            return
        known["usage_checked"] = self.clock()
        reply = self.http.get_json(f"{self.address}/api/hub/sync/capabilities", token=self.token)
        known.update(_usage(reply))

    @property
    def usage(self) -> dict:
        known = self.state.get(f"{self.scope}|capabilities", {})
        return {"quota_bytes": known.get("quota_bytes"), "used_bytes": known.get("used_bytes")}

    # ----------------------------------------------------------------- state

    @property
    def record(self) -> dict:
        key = f"{self.scope}|notes-delta"
        record = self.state.get(key)
        if not isinstance(record, dict) or record.get("store") != str(self.store_path):
            record = {"store": str(self.store_path), "notes": {}, "bootstrapped": False}
            self.state[key] = record
        record.setdefault("notes", {})
        # Pictures the host named as missing and has not taken yet, by sha256:
        # {"reason": "" | code, "used": bytes in use then, "refs": pictures in use here then}.
        record.setdefault("blobs", {})
        # "<note id>|<etag>" of every host version kept here as an other copy.
        record.setdefault("kept", [])
        # Pictures used here that the host was seen to hold: {sha256: checked at}.
        record.setdefault("on_host", {})
        # Pictures of pages taken without them, the host not having them: {sha256: asked at}.
        record.setdefault("absent", {})
        # Pages written here while another account was signed in, which stay on this device:
        # {note id: its modified_at then}. One changed again afterwards goes up like any page.
        record.setdefault("withheld", {})
        return record

    def _bootstrap(self) -> None:
        """A device moving from snapshots starts from what the host already
        holds for it, so its first incremental exchange is not all conflicts."""
        record = self.record
        if record.get("bootstrapped"):
            return
        reply = self.http.get_json(f"{self.address}/api/hub/sync/notes", token=self.token)
        for item in reply.get("items", []) or []:
            if (isinstance(item, dict) and item.get("origin_device_id") == self.device_id
                    and isinstance(item.get("id"), str) and isinstance(item.get("etag"), str)):
                record["notes"][item["id"]] = {"etag": item["etag"], "sent": ""}
        record["bootstrapped"] = True

    # ------------------------------------------------------------------ sync

    def run(self) -> str:
        """Send what changed; keep the host's copy of anything it would not
        take, and then send this device's version of it straight away."""
        self.held, self.unrecorded = set(), set()
        new_state = not self.record.get("bootstrapped")
        self._bootstrap()
        self._compare_library(new_state)
        totals = {"sent": 0, "deleted": 0, "kept": 0, "uploaded": 0}
        self._referenced: set[str] = set()
        try:
            aside = self._set_aside() if self.away else 0
            pulled = self._pull()
            pulled["kept"] += aside
            for _attempt in range(2):
                counts = self._exchange()
                if counts is None:
                    break
                for key in totals:
                    totals[key] += counts[key]
                pulled["removed"] += counts.get("removed", 0)
                if not counts["conflicts"]:
                    break
            self.left = set(self._waiting)
            self._pass_on_cleared()
            self._keep_versions()
            self._keep_apart()
            self._check_host_pictures()
            totals["uploaded"] += self._upload_pending()
        finally:
            self._publish_status()
        if not any(totals.values()) and not any(pulled.values()):
            return "notes: unchanged"
        parts = [f"notes: sent {totals['sent']} change(s)"]
        if pulled["received"]:
            parts.append(f"received {pulled['received']}")
        if pulled["removed"]:
            parts.append(f"removed {pulled['removed']} deleted elsewhere")
        totals["kept"] += pulled["kept"]
        if totals["deleted"]:
            parts.append(f"deleted {totals['deleted']}")
        if totals["kept"]:
            parts.append(f"kept {totals['kept']} other copy(ies)")
        if self.record["withheld"]:
            parts.append(f"{len(self.record['withheld'])} page(s) from another account's time stay on this device")
        if totals["uploaded"]:
            parts.append(f"uploaded {totals['uploaded']} picture(s)")
        return ", ".join(parts)

    @property
    def _clears(self) -> bool:
        return bool(self.state.get(f"{self.scope}|capabilities", {}).get(OFFERED))

    def _pass_on_cleared(self) -> None:
        store = NotesStore(self.store_path)
        try:
            notes_clearing.offered(store, self.scope if self._clears else None)
            if self._clears:
                pass_on(self, store)
        finally:
            store.close()

    def _compare_library(self, new_state: bool) -> None:
        """Go by what the library says of its own pages where the sync state is about another time."""
        record = self.record
        acked, mine = record["notes"], record.get("library")
        self.revived, self.recalled, self._written = set(), set(), False
        store = NotesStore(self.store_path)
        try:
            self.versions, here = notes_versions.rows(store), notes_versions.library(store)
            for note_id, written in notes_versions.apart(store).items():
                if note_id not in acked:
                    record["withheld"].setdefault(note_id, written)
            self.other_library = here != mine
            older = bool(mine) and (here is None or here[0] <= mine[0] and here != mine)
            live = {row[0] for row in store.connection.execute("SELECT id FROM notes WHERE deleted_at IS NULL")}
            if older or new_state:
                for note in store.list_notes(deleted=True):
                    memory = store.account_deletion(note.id)
                    if memory is not None and memory.get("at") == note.deleted_at:
                        continue
                    if new_state:
                        # What the host lists says nothing of the text that was deleted; the library may.
                        acked.pop(note.id, None)
                        if note.id in self.versions:
                            acked[note.id] = notes_versions.acknowledgement(self.versions[note.id])
                    elif note.id in acked and not acked[note.id].get("deleting"):
                        if note.deleted_at <= _looked(self):
                            self.revived.add(note.id)
                        elif acked[note.id]["etag"] != local_etag(note):
                            del acked[note.id]   # Deleted after it was put back: that text, not a newer one.
            differs = [note_id for note_id in live & (acked.keys() | self.versions.keys())
                       if notes_versions.acknowledgement(acked.get(note_id, {}))
                       != notes_versions.acknowledgement(self.versions.get(note_id, {}))]
            if not differs:
                return
            names = {folder.id: folder.name for folder in store.list_folders()}
            unproven: list[tuple[Note, dict]] = []
            for note_id in differs:
                note, known, row = store.get_note(note_id), acked.get(note_id), self.versions.get(note_id)
                if known and known.get("sent") and known["sent"] == self._sent(store, note, names):
                    continue
                if known is None:
                    self.other_library = True
                    self.recalled.add(note_id)
                if row is not None:
                    acked[note_id] = entry = notes_versions.acknowledgement(row)
                    sent = self._sent(store, note, names)
                    if not entry.get("sent") and entry["etag"] == local_etag(note):
                        entry["sent"] = sent   # Taken from the host, and sync stopped right then.
                    entry.setdefault("sent", "")
                    if self.other_library or entry["sent"] == sent or row.get("merged"):
                        continue
                    acked[note_id] = known   # An earlier Notes synced this library since, and kept no record.
                if known:
                    unproven.append((note, known))
            looked = _looked(self)
            if not (older or new_state
                    or any(known.get("sent") and known["etag"] != local_etag(note) and note.modified_at <= looked
                           for note, known in unproven)):
                return   # Written here since the last look, as ever.
            for note, known in unproven:
                if known["etag"] != local_etag(note):
                    del acked[note.id]
                elif known.get("sent"):
                    # The same text; its formatting, icon and place are the host's.
                    acked[note.id] = {"etag": known["etag"], "sent": self._sent(store, note, names)}
        finally:
            store.close()

    def _keep_apart(self, store: NotesStore | None = None) -> None:
        """The library says which pages are not this account's, too."""
        library = store or NotesStore(self.store_path)
        try:
            notes_versions.put_apart(library, self.record["withheld"])
        finally:
            if store is None:
                library.close()

    def _keep_versions(self, accepted: dict[str, dict] | None = None) -> None:
        """Keep in the library which version of each page the host has too; nothing is written when none changed.
        ``accepted``: only these pages, as they were sent."""
        record = self.record
        acked = record["notes"]
        new = {note_id: known for note_id, known in acked.items()
               if known.get("sent") and not known.get("refused") and (accepted is None or note_id in accepted)
               and notes_versions.acknowledgement(known)
               != notes_versions.acknowledgement(self.versions.get(note_id, {}))}
        if accepted is None and (self.other_library or not record.get("pages_kept")):
            # An earlier Notes kept only the records: the pages themselves are added, once.
            store = NotesStore(self.store_path)
            try:
                whole = notes_versions.pages(store)
            finally:
                store.close()
            new = {note_id: known for note_id, known in acked.items() if note_id in new or (
                note_id not in whole and known.get("sent") and known.get("meta") and not known.get("refused"))}
            record["pages_kept"] = True
        settled = accepted is None and not self.held and not self.revived
        if not new and not self._written and not (settled and self.other_library):
            return
        store = NotesStore(self.store_path)
        try:
            here, written, pages = notes_versions.library(store), {}, {}
            names = {folder.id: folder.name for folder in store.list_folders()}
            for note_id, known in new.items():
                try:
                    note = store.get_note(note_id)
                except KeyError:
                    continue
                if accepted is None and (note.deleted_at is not None
                                         or known["sent"] != self._sent(store, note, names)):
                    continue
                pages[note_id] = item = (accepted or {}).get(note_id) or self._describe(store, note, names)
                before, same = self.versions.get(note_id), notes_versions.acknowledgement(known)
                if before and notes_versions.acknowledgement(before) == same:
                    written[note_id] = before
                    continue
                written[note_id] = {**same, **notes_versions.following(before, known["etag"], item["modified_at"])}
            with store.connection:
                for note_id, row in written.items():
                    notes_versions.put_row(store.connection, note_id, row, pages[note_id])
                here = notes_versions.renew_library(store.connection, here, record.get("library"))
            self.versions.update(written)
            self._written = False
            if settled or not self.other_library:   # Else they go on to differ: the next pass looks again.
                record["library"], self.other_library = here, False
        finally:
            store.close()

    def _went_back_for(self, item: dict, revision) -> bool | None:
        """The host's version of this page was written before the one synced here. Either the clocks differ, or
        the host went back to an earlier copy of its data and was sent this version since: then it is not among
        what was written after the last look. None: no answer now."""
        row, since = self.versions.get(item["id"]), self.record.get("pulled_revision")
        if (not row or str(item.get("modified_at") or "~") >= str(row.get("at")) or self.other_library
                or type(since) is not int or item["id"] in (self.record.get("waiting") or {}).get("pages", ())):
            return False
        if self._since is ...:
            try:
                changes = _changes(self, since)
                self._since = None if changes is None else {change.get("id") for change in changes}
            except _Later:
                return None
        return self._since is not None and item["id"] not in self._since

    def _exchange(self) -> dict | None:
        from .connect_sync import ConnectError
        acked: dict[str, dict] = self.record["notes"]
        store = NotesStore(self.store_path)
        try:
            withheld = self.record["withheld"]
            live = [note for note in store.list_notes()
                    if note.id not in self._waiting and withheld.get(note.id) != note.modified_at]
            for note in live:
                withheld.pop(note.id, None)
            trashed = {note.id: note for note in store.list_notes(deleted=True) if note.id not in self._waiting}
            trashed.update(cleared_pages(store))
            names = {folder.id: folder.name for folder in store.list_folders()}
            described = {note.id: self._describe(store, note, names) for note in live}
        finally:
            store.close()
        self._referenced = {sha for note in live for sha in note_blobs(note)}
        upserts, pending_sent, bases, pending_meta = [], {}, {}, {}
        for note in live:
            if note.id in self.held:
                continue
            item = described[note.id]
            sent = _sent_hash(item)
            known = acked.get(note.id)
            if known and known.get("sent") == sent:
                continue
            item["base_etag"] = known.get("etag") if known else None
            bases[note.id] = item["base_etag"]
            pending_meta[note.id] = item.get("meta")
            upserts.append(item)
            pending_sent[note.id] = sent
        # Only pages moved to Recently Deleted here are deleted there. A page
        # missing from the library altogether (a replaced or damaged library)
        # is never taken as a deletion.
        deletes = [{"id": note_id, "base_etag": acked[note_id].get("etag")}
                   for note_id in sorted(acked) if note_id in trashed and note_id not in self.held]
        for item in deletes:
            acked[item["id"]]["deleting"] = True   # If the answer is lost, the host's record is this one.
        bases.update((item["id"], item["base_etag"]) for item in deletes)
        if not upserts and not deletes:
            return None
        counts = {"sent": 0, "deleted": 0, "kept": 0, "uploaded": 0, "conflicts": 0}
        conflicts: list[dict] = []
        records: dict[str, int] = {}
        done: dict[str, dict] = {}
        capable = self.state.get(f"{self.scope}|capabilities", {}).get("notes_deletions", 0)
        for batch_upserts, batch_deletes in self._batches(upserts, deletes):
            for item in batch_upserts:
                if not item["base_etag"]:
                    # If the answer is lost, the host may have this version, and another device may delete
                    # it before this one asks again: the repeat then names it, so it is not a new page.
                    acked[item["id"]] = {"etag": note_etag(item["title"], item["body"], item["folder_id"],
                                                           item["favorite"], item["attachments"]), "sent": ""}
            taken: dict[str, dict] = {}
            reply = self.http.post_json(
                f"{self.address}/api/hub/sync/notes/changes",
                {"device_id": self.device_id, "observed_at": self.observed_at,
                 "upserts": batch_upserts, "deletes": batch_deletes, **({"deletions": 1} if capable else {})},
                token=self.token)
            if not isinstance(reply.get("accepted"), list):
                raise ConnectError("The sync host's answer to the note changes could not be read.")
            if isinstance(reply.get("revision"), int):
                self.revision = self.record["sent_revision"] = reply["revision"]
            for accepted in reply.get("accepted", []):
                note_id = accepted.get("id") if isinstance(accepted, dict) else None
                if note_id in pending_sent:
                    acked[note_id] = {"etag": str(accepted.get("etag", "")), "sent": pending_sent[note_id],
                                      **_meta_fields(acked.get(note_id), pending_meta.get(note_id))}
                    taken[note_id] = described[note_id]
                    counts["sent"] += 1
            if taken:
                self._keep_versions(taken)
            for note_id in reply.get("deleted", []):
                if acked.pop(note_id, None) is not None:
                    counts["deleted"] += 1
                    if note_id in trashed and isinstance(reply.get("revision"), int):
                        page = trashed[note_id]
                        etag = local_etag(page) if isinstance(page, Note) else page.etag
                        done[note_id] = {"scope": self.scope, "rev": reply["revision"], "at": page.deleted_at,
                                         "etag": etag, "kept": "edited" if bases.get(note_id) != etag else "",
                                         "synced": bases.get(note_id)}
            for item in reply.get("conflicts", []):
                note_id = item.get("id") if isinstance(item, dict) else None
                if note_id in trashed and item.get("etag") != bases.get(note_id):
                    # Changed there this moment: the next pull brings it back, or deletes that version.
                    acked.get(note_id, {}).pop("deleting", None)
                elif item.get("deleted") is True:
                    # Deleted there since this device last looked: never sent again on top of that.
                    rev = item.get("rev", reply.get("revision"))
                    if bases.get(note_id) and type(rev) is int:
                        records[note_id] = rev
                        counts["conflicts"] += 1
                    else:
                        self.held.add(note_id)
                else:
                    conflicts.append(item)
            self._owe(reply.get("missing_blobs", []))
        if done or records:
            store = NotesStore(self.store_path)
            try:
                store.remember_account_deletions(done)
                counts["removed"] = move_to_recently_deleted(
                    self, store, not_brought_back(self, store, records))
            finally:
                store.close()
        if conflicts:
            live_by_id = {note.id: note for note in live}
            refused = [item for item in conflicts if self._refused(item, bases, pending_sent, trashed)]
            store = NotesStore(self.store_path)
            try:
                # Written there this moment, only moved here: the next pull takes that text, and moves it.
                moved = [item for item in conflicts if item.get("id") in live_by_id and item["id"] in acked
                         and not item.get("deleted") and isinstance(item.get("body"), str)
                         and bases.get(item["id"]) and item not in refused
                         and self._placed_here(store, live_by_id[item["id"]], acked[item["id"]], item, names) is not None]
                for item in conflicts:
                    if item not in refused and item not in moved and bases.get(item.get("id")):
                        taken_over = self._merge_refused(store, live_by_id.get(item["id"]), item, names)
                        counts["conflicts"] += bool(taken_over)
                        moved += [item] if taken_over is not None else []
            finally:
                store.close()
            conflicts = [item for item in conflicts if item not in refused and item not in moved]
            counts["conflicts"] += len(conflicts)
            counts["kept"] = self._keep_conflicts(conflicts, live_by_id, trashed, bases)
        return counts

    def account_pages(self) -> tuple[set[str], set[str]]:
        """After a pass: the pages the account has, and those this device can't say it of now."""
        record = self.record
        return (record["notes"].keys() - record["withheld"].keys(),
                self._waiting | self.held | set((record.get("waiting") or {}).get("pages", ())))

    # ------------------------------------------------------------------ pull

    def _pull(self) -> dict:
        """Take what changed on the host since this device last looked.

        The account revision says whether anything moved; only then are the
        host's pages read. Pages are matched by id, so a library this device
        already had is merged, never duplicated.
        """
        from .connect_sync import ConnectError
        counts = {"received": 0, "removed": 0, "kept": 0}
        record = self.record
        acked: dict[str, dict] = record["notes"]
        self._retry_absent()
        if not record.get("pull_migrated"):
            # Before the host kept pages for the whole account, a change to a
            # page another device had made was refused and parked. Such a
            # change is sent again now; the host takes it.
            for entry in acked.values():
                if entry.pop("refused", None):
                    entry["sent"] = ""
            record["pull_migrated"] = True
        reply = self.http.get_json(f"{self.address}/api/hub/sync/events?after=0&wait=0", token=self.token)
        revision = reply.get("revision") if isinstance(reply, dict) else None
        if (not self.away and isinstance(revision, int) and record.get("pulled_revision") == revision
                and record.get("details_pulled")
                and record.get("deletions_read")   # Once after an update: pages an earlier version left here.
                and not self._waiting_due()
                and self.clock() - float(record.get("pulled_at", 0) or 0) < FULL_PULL_SECONDS
                and not record.get("unsettled")    # The last look has open questions, at whatever revision.
                and not self.other_library and not library_changed(self)):
            return counts
        reply = self.http.get_json(f"{self.address}/api/hub/sync/notes", token=self.token)
        items = reply.get("items") if isinstance(reply, dict) else None
        if not isinstance(items, list):
            raise ConnectError("The sync host's list of notes could not be read.")
        remote = {item["id"]: item for item in items
                  if isinstance(item, dict) and isinstance(item.get("id"), str)
                  and isinstance(item.get("etag"), str) and isinstance(item.get("body"), str)}
        # The host went back to an earlier copy of its data: another version there may be the older one, so this
        # device's is not replaced by it. Both stay, as for a page changed on both sides.
        went_back = isinstance(revision, int) and revision < max(
            record.get("pulled_revision") or 0, record.get("sent_revision") or 0)
        self._since: set | None = ...
        deferred: set[str] = set()     # Pages that could not be taken as they are there.
        store = NotesStore(self.store_path)
        try:
            live = {note.id: note for note in store.list_notes()}
            trashed, cleared = {note.id: note for note in store.list_notes(deleted=True)}, cleared_pages(store)
            names = {folder.id: folder.name for folder in store.list_folders()}
            back = brought_back(self, store, {**cleared, **trashed}, remote, revision)
            look_again = bool(self.held)
            for note_id, item in remote.items():
                if note_id in self._waiting:
                    deferred.add(note_id)
                    continue
                if note_id in self.held:
                    continue
                etag, known = item["etag"], acked.get(note_id)
                mine = live.get(note_id)
                if mine is not None:
                    sent = self._sent(store, mine, names)
                    unchanged_here = bool(known) and known.get("sent") in (sent, _sent_hash(_item(mine, names)))
                    if (etag in (local_etag(mine), (known or {}).get("etag")) and not unchanged_here and not went_back
                            and _details_digest(item) not in (None, (known or {}).get("meta"))
                            and not notes_versions.is_past(self.versions.get(note_id), item)):
                        # Only the formatting changed there, which the host's version does not count: a box ticked.
                        merged = self._merged(store, mine, item, names)
                        earlier = merged not in (None, item) and self._went_back_for(item, revision)
                        if earlier is None or merged not in (None, item) and not earlier:
                            if earlier is False and self._take(store, merged, mine, onto=item):
                                counts["received"] += 1
                            else:
                                deferred.add(note_id)
                                self.held.add(note_id)
                                look_again = look_again or earlier is None
                            continue
                        unchanged_here = merged is item     # What was ticked here is ticked there.
                    if local_etag(mine) == etag:
                        # Already the same here (a first pull, or both sides
                        # made the same change): nothing to take or to send.
                        # Its details (formatting, icon, place) may have moved
                        # there; taken when nothing changed here.
                        if (_details_digest(item) is not None and (not known or unchanged_here)
                                and ((known or {}).get("meta") != _details_digest(item)
                                     or self._kept_without_details(item, mine, known))):
                            if self._fetch_details_blobs(item) == PICTURE_LATER:
                                deferred.add(note_id)
                            elif self._take_details(store, item, mine, names):
                                counts["received"] += 1
                            continue
                        if (_details_digest(item) is not None and (known or {}).get("meta") != _details_digest(item)
                                and self._merge_host_ink(store, item, mine) is None):
                            deferred.add(note_id)
                            continue
                        if not known or known.get("etag") != etag or not known.get("sent"):
                            acked[note_id] = {"etag": etag, "sent": sent, **_meta_fields(known, item.get("meta"))}
                        continue
                    if notes_versions.is_past(self.versions.get(note_id), item):
                        # The host is behind this page: it goes up again.
                        acked[note_id] = {"etag": etag, "sent": ""}
                        _log(f"notes: the host has an earlier version of page {note_id}; sending the later one")
                        continue
                    if known and known.get("etag") == etag:
                        continue  # Unchanged there; the change here goes up.
                    if known is None and not self._holds(store, note_id, etag):
                        # Nothing says which is the later one: the host's is the page, this one stays beside it.
                        if keep_other_copy(store, mine) is not None:
                            counts["kept"] += 1
                        if self._take(store, item, mine):
                            counts["received"] += 1
                        else:
                            deferred.add(note_id)
                            self.held.add(note_id)
                        continue
                    placed = {} if unchanged_here else self._placed_here(store, mine, known, item, names)
                    merged = self._merged(store, mine, item, names) if placed is None and not went_back else None
                    if (placed is not None or merged) and not known.get("refused") and not went_back:
                        earlier = self._went_back_for(item, revision)
                        if earlier is None:
                            self.held.add(note_id)
                            look_again = True
                            continue
                        if earlier:
                            counts["kept"] += self._keep_conflicts([dict(item, deleted=False)], live, trashed)
                            continue
                        if self._take(store, merged or item, mine, onto=item if merged not in (None, item) else None):
                            counts["received"] += 1
                            self._place_again(store, item, placed, names)
                        else:
                            deferred.add(note_id)
                            if not unchanged_here:
                                self.held.add(note_id)
                        continue
                    # Changed here since it was last sent, and changed there:
                    # both versions stay, the host's as one copy.
                    counts["kept"] += self._keep_conflicts([dict(item, deleted=False)], live, trashed)
                    continue
                gone = trashed.get(note_id)
                if gone is not None:
                    if note_id in self.revived:
                        if local_etag(gone) not in (etag, self.versions.get(note_id, {}).get("etag")):
                            copy = keep_other_copy(store, gone)
                            if copy is not None:
                                store.soft_delete_note(copy.id)
                        if self._take(store, item, gone):
                            self.revived.discard(note_id)
                            counts["received"] += 1
                        else:
                            deferred.add(note_id)
                            self.held.add(note_id)
                        continue
                    if known and known.get("etag") == etag and note_id not in back:
                        continue  # Deleted here; the deletion goes up.
                    if went_back:
                        acked.pop(note_id, None)   # The version deleted here is the newer one: its text is kept.
                    if still_deleted(self, store, gone, item, revision, back=note_id in back):
                        # Deleted here after this very text: delete it there.
                        acked[note_id] = {"etag": etag, "sent": self._sent(store, gone, names)}
                        continue
                    _log(f"notes: page {note_id} was changed elsewhere after it was deleted here; "
                         "bringing it back")
                elif note_id in cleared and deletion_stands(self, store, cleared[note_id], item, revision, back=note_id in back):
                    acked[note_id] = {"etag": etag, "sent": ""}
                    continue
                if self._take(store, item, gone):
                    counts["received"] += 1
                else:
                    deferred.add(note_id)
            moved, again = follow_records(self, store, remote, revision, cut_short=len(items) >= HOST_LIST_LIMIT)
            counts["removed"] += moved
            look_again = look_again or again or self._clears and follow(self, store, revision)
            live = {note.id: note for note in store.list_notes()}
            names = {folder.id: folder.name for folder in store.list_folders()}
            forget_listed(store, remote, live)
            # What is left is gone from the list without a record. Where the host answered in full, it never had
            # these pages or went back to an earlier copy of its data: they go up again.
            for note_id in self.unrecorded & acked.keys() & live.keys():
                acked[note_id] = dict(acked[note_id], sent="")
                acked[note_id].pop("refused", None)
                _log(f"notes: the host has neither page {note_id} nor a deletion of it; sending it again")
            missing = [note_id for note_id in acked if note_id not in remote and note_id not in self.held
                       and not (note_id in self.unrecorded and note_id in live)]
            if len(items) >= HOST_LIST_LIMIT:
                missing = []
            elif not remote and sum(1 for note_id in missing if note_id in live) >= MASS_DELETE_FLOOR:
                _log(f"notes: the host listed no pages but {len(missing)} were synced; "
                     "not removing any here")
                missing = []
            else:
                # Most of the synced library gone from the host at once is a
                # reset or a replaced store somewhere, not the person's edit
                # (connect_guard.py): nothing is removed here.
                synced_here = sum(1 for note_id in acked if note_id in live)
                gone_here = sum(1 for note_id in missing if note_id in live)
                if mass_drop(synced_here, synced_here - gone_here):
                    _log(f"notes: {gone_here} of {synced_here} synced pages are gone from the host at once; "
                         "not removing any here")
                    missing = []
            for note_id in missing:
                known = acked[note_id]
                mine = live.get(note_id)
                if mine is None:
                    del acked[note_id]
                    continue
                if (known.get("sent") in (self._sent(store, mine, names), _sent_hash(_item(mine, names)))
                        and not known.get("refused") and note_id not in self.recalled):
                    store.soft_delete_note(note_id)
                    del acked[note_id]
                    counts["removed"] += 1
                else:
                    # It goes up against the version last seen, never as a new page: a host that does have
                    # a record of its deletion answers with it.
                    acked[note_id] = dict(known, sent="")
                    acked[note_id].pop("refused", None)
                    _log(f"notes: page {note_id} was deleted elsewhere but changed here since; "
                         "keeping it and sending it again")
            self._settle_parents(store)
        finally:
            store.close()
        self.revived &= self.held
        # A page that cannot be taken does not keep the rest open: what is settled at this revision stays so.
        self._wait_for(deferred)
        if look_again:
            record["unsettled"] = True
        else:
            record.pop("unsettled", None)
        if not look_again and isinstance(revision, int):
            record["details_pulled"] = True
            record["deletions_read"] = True
            record["pulled_revision"] = revision
            record.pop("sent_revision", None)
            record["pulled_at"] = self.clock()
        return counts

    def _meanwhile(self, note: Note) -> bool:
        """Whether this page was changed here while another account was signed in, whatever was done to it since."""
        before, after = self.away.get("before"), self.away.get("after")
        if after is not None and note.id not in after:
            return False    # made since this account is back
        return before is None or after is None or before.get(note.id) != after[note.id]

    def _unknown_there(self, store: NotesStore, note: Note, item: dict) -> bool:
        """Whether the page's title or contents here are none the account has or had: not only another icon or
        place, nor the version last synced, which was replaced there since."""
        from .connect_library import page_contents
        known, before = self.record["notes"].get(note.id) or {}, (self.away.get("before") or {}).get(note.id)
        if before and before[0] == page_contents(note):
            if known.get("sent") and before[1].partition("|")[0] == known["sent"]:
                return False
            places = {(folder, favorite) for folder in (note.folder_id, item.get("folder_id")) for favorite in (False, True)}
            deleted = store.account_deletion(note.id) or {}    # ``kept``: the text here was never sent.
            if not detail_blobs(note.runs) and (
                    placed_here(note, _details(store, note), note_attachments(note), known, item,
                                [folder.id for folder in store.list_folders()]) is not None
                    or not deleted.get("kept") and deleted.get("etag") in {
                        note_etag(note.title, note.body, *place, note_attachments(note)) for place in places}):
                return False
        meta = item.get("meta")
        return (note.title, note.body) != (_clean_note_title(str(item.get("title", ""))), item["body"]) or (
            not isinstance(meta, dict) or list(meta.get("runs") or []) != list(note.runs))

    def _unsynced(self, store: NotesStore, note_id: str) -> None:
        """The account does not have this page: neither the state nor the library says it was synced."""
        self.record["notes"].pop(note_id, None)
        self.versions.pop(note_id, None)
        notes_versions.drop_row(store, note_id)

    def _set_aside(self) -> int:
        """Back on this library's account after another was signed in here: what was done on this device
        meanwhile is never taken as this account's. Runs before anything is sent.

        - A page deleted here meanwhile: the deletion is not sent; the account's page comes back. Text in it that
          the account never had stays in Recently Deleted, once, as "… (other copy)".
        - A page changed here meanwhile: the account's version is the page again, and this device's version
          is kept next to it as "… (other copy)", also when it was edited in the app.
        - A change made under this account that was never sent, on a page touched meanwhile: kept the same way.
        - A page only moved, or given another icon: the account's place and icon, without a copy of the page;
          this device's are kept in a file (connect_library.keep_here).
        - Those copies, and pages written here meanwhile, stay on this device until they are edited again.
        - A page the account no longer has, changed here meanwhile, stays here and is not sent.

        Pages not touched here in that time sync as always. A page whose version on the host can't be taken
        yet (a picture to fetch) waits, and neither version of it is sent or deleted.
        """
        from .connect_sync import ConnectError
        reply = self.http.get_json(f"{self.address}/api/hub/sync/notes", token=self.token)
        items = reply.get("items") if isinstance(reply, dict) else None
        if not isinstance(items, list):
            raise ConnectError("The sync host's list of notes could not be read.")
        remote = {item["id"]: item for item in items
                  if isinstance(item, dict) and isinstance(item.get("id"), str)
                  and isinstance(item.get("etag"), str) and isinstance(item.get("body"), str)}
        acked, withheld = self.record["notes"], self.record["withheld"]
        left = self.away.get("left")
        kept, arranged = 0, False
        store = NotesStore(self.store_path)
        try:
            names = {folder.id: folder.name for folder in store.list_folders()}
            for gone in store.list_notes(deleted=True):
                if left is not None and gone.id not in left:
                    continue
                known, item = acked.get(gone.id), remote.get(gone.id)
                if known and not self._meanwhile(gone):
                    continue    # deleted here under this account, before the other one signed in
                if item is None:
                    if len(items) < HOST_LIST_LIMIT:
                        self._unsynced(store, gone.id)
                    else:
                        self._waiting.add(gone.id)
                else:
                    store.drop_page_state(gone.id)
                    copy = keep_other_copy(store, gone) if self._unknown_there(store, gone, item) else None
                    if copy is not None:
                        store.soft_delete_note(copy.id)
                        kept += 1
                    if not self._take(store, item, gone):
                        self._waiting.add(gone.id)
            # Cleared here, but deleted only while the other account was signed in: the account's page comes back.
            before, after = self.away.get("before") or {}, self.away.get("after") or {}
            meanwhile = {page.id for page in cleared_pages(store).values() if left is None and page.id in acked
                         and (page.id not in before or before[page.id] != after.get(page.id)
                              and before[page.id][1].partition("|")[2] != page.deleted_at)}
            store.forget_cleared(meanwhile)
            for note_id in meanwhile:
                self._unsynced(store, note_id)
            for mine in store.list_notes():
                if withheld.get(mine.id) == mine.modified_at or (left is not None and mine.id not in left):
                    continue
                known, item = acked.get(mine.id), remote.get(mine.id)
                sent = self._sent(store, mine, names)
                if known and known.get("sent") == sent:
                    continue
                same = item is not None and local_etag(mine) == item["etag"]
                # A copy made below by a pass that was cut off before it could note it.
                cut_off = not known and item is None and mine.title.endswith(CONFLICT_SUFFIX)
                if not self._meanwhile(mine) and not cut_off and (known or item is None or same):
                    continue    # changed here under this account, or not at all
                if item is None:
                    if known and len(items) >= HOST_LIST_LIMIT:
                        self._waiting.add(mine.id)
                        continue
                    self._unsynced(store, mine.id)
                    withheld[mine.id] = mine.modified_at
                    continue
                # Its live document holds what was written meanwhile too; it goes before the page is the account's.
                store.drop_page_state(mine.id)
                theirs = str(item.get("folder_name") or "")
                if theirs and mine.folder_id and mine.folder_id == item.get("folder_id") and names.get(mine.folder_id) != theirs:
                    store.rename_folder(mine.folder_id, theirs)     # it is sent with every page in the folder
                    names[mine.folder_id] = theirs
                    sent = self._sent(store, mine, names)
                if same and _details_digest(item) is None:
                    acked[mine.id] = {"etag": item["etag"], "sent": sent}
                    continue
                if same and _details_digest(item) == _details_digest(self._describe(store, mine, names)):
                    acked[mine.id] = {"etag": item["etag"], "sent": sent, **_meta_fields(known, item.get("meta"))}
                    continue
                copy = None
                if self._unknown_there(store, mine, item):
                    copy = store.keep_other_copy(
                        kept_version(mine.id, sent), title=f"{mine.title or 'Untitled page'}{CONFLICT_SUFFIX}",
                        body=mine.body, runs=mine.runs, folder_id=mine.folder_id)
                elif not arranged:
                    arranged = True
                    self.away["keep"]({note.id: {
                        "title": note.title, "folder": names.get(note.folder_id or "", ""), "favorite": note.favorite,
                        "icon": store.get_mark("note", note.id), "order": note.sort_order,
                        "parent": store.parent_of(note.id)} for note in store.list_notes()})
                if copy is not None:
                    withheld[copy.id] = store.get_note(copy.id).modified_at
                    kept += 1
                if not self._take(store, item, mine, ink=False):
                    self._waiting.add(mine.id)
            self._keep_apart(store)
        finally:
            store.close()
        return kept

    def _wait_for(self, pages: set[str]) -> None:
        """Pages that could not be taken from the host: the list is read again for them on the next pass, then
        less and less often, as some never can be (the next change on the host looks at them anyway, and such a
        look in between leaves the pause as it is)."""
        due = self._waiting_due()
        before = self.record.pop("waiting", None) or {}
        if pages and before and not due and pages <= set(before["pages"]):
            self.record["waiting"] = dict(before, pages=sorted(pages))
        elif pages:
            tries = before.get("tries", 0) + 1 if pages <= set(before.get("pages", ())) else 1
            self.record["waiting"] = {"pages": sorted(pages), "tries": tries, "at": self.clock()}

    def _waiting_due(self) -> bool:
        waiting = self.record.get("waiting")
        if not waiting:
            return False
        tries = waiting["tries"]
        return tries < 2 or not 0 <= self.clock() - waiting["at"] < 30 * 2 ** min(tries, 5)

    @staticmethod
    def _holds(store: NotesStore, note_id: str, etag: str) -> bool:
        """Whether this page's document, edited live, has the host's version in it."""
        page = store.page_state(note_id)
        entry = page["versions"].get(etag) if page is not None else None
        try:
            return isinstance(entry, dict) and _covers(page["sv"], _unb64(str(entry.get("sv", ""))))
        except ValueError:
            return False

    @staticmethod
    def etag_here(note: Note) -> str:
        return local_etag(note)

    def handwriting_or_voice_changed(self, store: NotesStore, mine: Note, known: dict) -> bool:
        """For a page whose text is as last synced: whether its ink or recordings may not be. They are in the
        page's details, and the host's version does not count them, so any other detail changed here on a page
        that has some counts too: better told once too often than strokes nobody knows went away."""
        return bool(detail_blobs(mine.runs)) and self.unsent(store, mine, known)

    def unsent(self, store: NotesStore, mine: Note, known: dict) -> bool:
        """Whether anything of the page was changed here since it was last synced."""
        names = {folder.id: folder.name for folder in store.list_folders()}
        return known.get("sent") not in (self._sent(store, mine, names), _sent_hash(_item(mine, names)))

    @staticmethod
    def _placed_here(store: NotesStore, mine: Note, known: dict | None, item: dict, names: dict) -> dict | None:
        """See placed_here. Ink merges into the host's version, so only a recording it lacks keeps both."""
        return placed_here(mine, _details(store, mine), note_attachments(mine), known, item, names, kinds=("ogg",))

    def _place_again(self, store: NotesStore, item: dict, placed: dict, names: dict) -> None:
        """What _placed_here found, on the host's version just taken; it goes up."""
        if not placed:
            return
        note = store.get_note(item["id"])
        folder = placed.get("folder_id", note.folder_id)
        try:
            store.put_synced_note(note.id, title=note.title, body=note.body, runs=note.runs, folder_id=folder,
                                  folder_name=names.get(folder or "", ""), expected=note,
                                  favorite=placed.get("favorite", note.favorite),
                                  created_at=note.created_at, modified_at=note.modified_at)
        except NoteChangedError:
            return
        details = {**(_details(store, note) or {}), **(item.get("meta") or {}), **placed}
        if {"mark", "parent", "order"} <= details.keys():
            self._apply_details(store, note.id, details)
        self.record["notes"][note.id]["sent"] = ""

    def _merged(self, store: NotesStore, mine: Note, item: dict, names: dict) -> dict | None:
        """The host's version with what was changed here since the last one both had (notes_merge), to be taken;
        the item itself where that adds nothing. None: not certain. A page edited live merges in its document."""
        from .notes_sync_metadata import validate
        known = self.record["notes"].get(mine.id) or {}
        here = self._describe(store, mine, names)
        if known.get("refused") or store.page_state(mine.id) is not None:
            return None
        merged = notes_merge.items(
            notes_versions.page(store, mine.id, known.get("etag"), known.get("meta")), here, item,
            settle=item["etag"] in (local_etag(mine), known.get("etag")), place="mine" if known else "theirs")
        if merged is None:
            return None
        try:
            runs = validate(merged["body"], merged["meta"])["runs"]
        except (ValueError, TypeError, KeyError):
            return None
        pictures = sorted({picture_digest(str(run["src"])) for run in runs if run["style"] == "image"})
        if any(run["style"] == "file" and not _recording(run) for run in runs) or PICTURE_ABSENT in map(
                self._fetch_picture, pictures):
            return None
        return item if merged is item else {**merged, "attachments": pictures, "etag": note_etag(
            merged["title"], merged["body"], merged["folder_id"], merged["favorite"], pictures)}

    def _merge_refused(self, store: NotesStore, mine: Note | None, item: dict, names: dict) -> bool | None:
        """The host had a newer version of this page when it was sent: merged into it, it goes up again. False: the
        next pull sees to it. None: both versions stay."""
        row = self.versions.get(item["id"])
        if mine is None or item.get("deleted") or not isinstance(item.get("body"), str):
            return None
        merged = self._merged(store, mine, item, names)
        if merged is None or notes_versions.is_past(row, item):
            return None
        if row and str(item.get("modified_at") or "") < str(row.get("at")):
            return False
        return self._take(store, merged, mine, onto=None if merged is item else item)

    def _take(self, store: NotesStore, item: dict, mine: Note | None, *, ink: bool = True,
              onto: dict | None = None) -> bool:
        """Write the host's version of a page here, pictures first. False when
        it cannot be written exactly yet (a picture not fetched): it is tried
        again on the next pull and nothing is sent for it meanwhile.
        ``onto``: the host's version, where ``item`` is that one merged with the page here; it goes up."""
        note_id, etag = item["id"], item["etag"]
        attachments = [sha for sha in item.get("attachments", []) or [] if _is_sha(sha)]
        fetched = {sha: self._fetch_picture(sha) for sha in attachments}
        if PICTURE_LATER in fetched.values():
            _log(f"notes: page {note_id} waits for a picture from the host")
            return False
        if self._fetch_details_blobs(item) == PICTURE_LATER:
            _log(f"notes: page {note_id} waits for its handwriting from the host")
            return False
        absent = [sha for sha, state in fetched.items() if state == PICTURE_ABSENT]
        if absent:
            # The host has the page but not the picture (the device that has
            # it has not sent it): the page comes now, the picture when it can.
            _log(f"notes: page {note_id} taken without {len(absent)} picture(s) the host does not have yet")
            for sha in absent:
                self.record["absent"][sha] = self.clock()
        title, body = _clean_note_title(str(item.get("title", ""))), item["body"]
        folder = item.get("folder_id") if isinstance(item.get("folder_id"), str) else None
        favorite = bool(item.get("favorite"))
        details = self._usable_details(item, body, attachments)
        if onto is not None and not details:
            return False
        runs = tuple(details["runs"]) if details else self._runs_for(body, attachments, mine)
        if note_etag(title, body, folder, favorite, [picture_digest(run["src"]) for run in runs
                                                      if run.get("style") == "image"]) != etag:
            _log(f"notes: page {note_id} from the host cannot be kept exactly here; left as it is")
            return False
        host_runs = runs
        if mine is not None and ink:
            # Handwriting merges (notes_ink): this device's strokes join the host's, never a second page.
            from .notes_ink import merge_ink_runs
            runs = merge_ink_runs(runs, mine.runs, self.attachments)
        now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(self.clock()))
        modified = str(item.get("modified_at") or now)
        there = onto or item
        known = {"etag": there["etag"], **_meta_fields(None, there.get("meta"),
                                                       lossy=isinstance(item.get("meta"), dict) and not details)}
        version = {**known, **notes_versions.following(self.versions.get(note_id), there["etag"],
                                                       str(there.get("modified_at") or now)),
                   **({"merged": True} if onto else {})}
        try:
            # Only over the page as it was read: one saved in Notes meanwhile
            # is a change here, and the next pass keeps both versions.
            note = store.put_synced_note(
                note_id, title=title, body=body, runs=runs, folder_id=folder,
                folder_name=str(item.get("folder_name", "") or ""), favorite=favorite,
                created_at=str(item.get("created_at") or (mine.created_at if mine else now)),
                modified_at=modified, expected=mine, version=version, synced=there)
        except NoteChangedError:
            _log(f"notes: page {note_id} was saved here while it was being taken; not overwriting it")
            return False
        self.versions[note_id], self._written = version, True
        if details:
            self._apply_details(store, note_id, details)
        names = {entry.id: entry.name for entry in store.list_folders()}
        self.record["notes"][note_id] = known
        # What was merged differs from the host's: it goes up on this pass.
        known["sent"] = (self._sent(store, store.get_note(note_id), names)
                         if onto is None and (runs == host_runs or not details) else "")
        if isinstance(item.get("origin_device_id"), str):
            # Notes, editing this page live, waits for that device's edits rather than merging its page as one.
            store.set_page_taken_from(note_id, item["origin_device_id"])
        return True

    # ------------------------------------------------------- page details
    #
    # A page's details (``meta``: formatting, its icon, its place among its
    # folder's pages, the page it sits inside) travel beside its text, as the
    # standalone Notes app sends them. The host keeps them as written and never
    # reads them; they are not part of the page's version (etag). A device that
    # cannot keep a page's details exactly (a file attached through the
    # standalone app) takes the text, as before, and never sends its own
    # details for that page, so the richer copy on the host is never replaced.

    def _describe(self, store: NotesStore, note: Note, names: dict) -> dict:
        known = self.record["notes"].get(note.id) or {}
        return _item(note, names, None if known.get("lossy") else _details(store, note))

    def _sent(self, store: NotesStore, note: Note, names: dict) -> str:
        return _sent_hash(self._describe(store, note, names))

    def _usable_details(self, item: dict, body: str, attachments: list[str]) -> dict | None:
        from .notes_sync_metadata import validate
        meta = item.get("meta")
        if not isinstance(meta, dict):
            return None
        try:
            details = validate(body, meta)
        except (ValueError, TypeError, KeyError):
            return None
        runs = []
        for run in details["runs"]:
            if run.get("style") == "file" and not _recording(run):
                return None   # files arrive only through the standalone app's sync
            if run.get("style") == "image":
                sha = picture_digest(str(run.get("src", "")))
                if sha not in attachments:
                    return None
                # One that is not here yet keeps its place: Notes shows it as missing, and finds the file by its
                # content address once it arrives.
                run = dict(run, src=self._picture_name(sha) or run["src"])
            runs.append(run)
        return {**details, "runs": runs}

    def _kept_without_details(self, item: dict, mine: Note, known: dict | None) -> bool:
        """Earlier versions took a page whose picture the host did not have without its details, for good."""
        return bool(known and known.get("lossy")) and self._usable_details(
            item, mine.body, [sha for sha in item.get("attachments") or [] if _is_sha(sha)]) is not None

    def _apply_details(self, store: NotesStore, note_id: str, details: dict) -> None:
        store.set_mark("note", note_id, details["mark"])
        with store.connection:
            store.connection.execute("UPDATE notes SET sort_order=? WHERE id=?", (details["order"], note_id))
            store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                                     (PARENT_KEY + note_id, json.dumps(details["parent"])))

    def _take_details(self, store: NotesStore, item: dict, mine: Note, names: dict) -> bool:
        """Only the host's details moved: keep this page's text, take its details."""
        attachments = [sha for sha in item.get("attachments", []) or [] if _is_sha(sha)]
        details = self._usable_details(item, mine.body, attachments)
        acked = self.record["notes"]
        if details is None:
            acked[item["id"]] = {"etag": item["etag"], **_meta_fields(None, item.get("meta"), lossy=True)}
            acked[item["id"]]["sent"] = self._sent(store, mine, names)
            return False
        from .notes_ink import merge_ink_runs
        host_runs = tuple(details["runs"])
        runs = merge_ink_runs(host_runs, mine.runs, self.attachments)
        try:
            store.put_synced_note(mine.id, title=mine.title, body=mine.body, runs=runs,
                                  folder_id=mine.folder_id, folder_name=names.get(mine.folder_id or "", ""),
                                  favorite=mine.favorite, created_at=mine.created_at,
                                  modified_at=mine.modified_at, expected=mine)
        except NoteChangedError:
            return False
        self._apply_details(store, mine.id, details)
        acked[item["id"]] = {"etag": item["etag"], **_meta_fields(None, item.get("meta"))}
        acked[item["id"]]["sent"] = self._sent(store, store.get_note(mine.id), names) if runs == host_runs else ""
        return True

    def _merge_host_ink(self, store: NotesStore, item: dict, mine: Note) -> Note | bool | None:
        """The page changed here and its details there: the host's ink joins this device's before this
        device's version goes up, so neither side's strokes are lost. None while the host's layer is not
        here yet (asked again on the next pull), False when there was nothing to merge."""
        from .notes_ink import ink_run, merge_ink_runs
        meta = item.get("meta")
        theirs = next((run for run in (meta.get("runs") or []) if isinstance(run, dict)
                       and run.get("style") == "ink"), None) if isinstance(meta, dict) else None
        if theirs is None or theirs == ink_run(mine.runs):
            return False
        if self._fetch_details_blobs(item, kinds=("ink",)) == PICTURE_LATER:
            return None
        runs = merge_ink_runs(mine.runs, (theirs,), self.attachments)
        if runs == tuple(mine.runs):
            return False
        try:
            return store.put_synced_note(mine.id, title=mine.title, body=mine.body, runs=runs,
                                         folder_id=mine.folder_id, folder_name=store_folder_name(store, mine),
                                         favorite=mine.favorite, created_at=mine.created_at,
                                         modified_at=mine.modified_at, expected=mine)
        except NoteChangedError:
            return False

    def _fetch_details_blobs(self, item: dict, kinds=("ink", "ogg")) -> str:
        """Have the ink layer and recordings the host's details name. PICTURE_LATER when the ink layer
        could not be fetched for now (the page waits); a recording never holds a page back: one not here
        is asked for again every few minutes, the page shows it as missing meanwhile."""
        meta = item.get("meta")
        runs = [run for run in meta.get("runs") or [] if isinstance(run, dict)] if isinstance(meta, dict) else []
        state = PICTURE_HERE
        for sha, kind in sorted(detail_blobs(runs).items()):
            if kind not in kinds:
                continue
            got = self._fetch_picture(sha)
            if got == PICTURE_HERE:
                continue
            if kind == "ink" and got == PICTURE_LATER:
                state = PICTURE_LATER
            else:
                self.record["absent"][sha] = self.clock()
        return state

    @staticmethod
    def _settle_parents(store: NotesStore) -> None:
        """Put pages inside the page the host says, once that page is here in the same folder."""
        rows = store.connection.execute("SELECT key,value FROM metadata WHERE key LIKE ?", (PARENT_KEY + "%",)).fetchall()
        if not rows:
            return
        notes = {note.id: note for note in store.list_notes()}
        with store.connection:
            for key, value in rows:
                child, parent = key.removeprefix(PARENT_KEY), json.loads(value)
                note = notes.get(child)
                if note is None:
                    store.connection.execute("DELETE FROM metadata WHERE key=?", (key,))
                    continue
                if parent is None:
                    store.connection.execute("DELETE FROM note_hierarchy WHERE child_id=?", (child,))
                    store.connection.execute("DELETE FROM metadata WHERE key=?", (key,))
                    continue
                above = notes.get(parent)
                if above is None or above.folder_id != note.folder_id:
                    continue   # waits for its parent page
                ancestor, seen = parent, {child}
                while ancestor is not None and ancestor not in seen:
                    seen.add(ancestor)
                    ancestor = store.connection.execute(
                        "SELECT parent_id FROM note_hierarchy WHERE child_id=?", (ancestor,)).fetchone()
                    ancestor = ancestor[0] if ancestor else None
                if ancestor is not None:
                    store.connection.execute("DELETE FROM metadata WHERE key=?", (key,))
                    continue   # would make a loop: left where it is
                store.connection.execute("DELETE FROM note_hierarchy WHERE child_id=?", (child,))
                store.connection.execute("INSERT INTO note_hierarchy(child_id,parent_id) VALUES(?,?)", (child, parent))
                store.connection.execute("DELETE FROM metadata WHERE key=?", (key,))

    def _picture_name(self, sha: str) -> str | None:
        for found in sorted(self.attachments.glob(f"{sha}.*")):
            if found.suffix.lstrip(".") in MIME_TYPES:
                return found.name
        return None

    @property
    def files(self) -> Path:
        """Notes' files/ beside attachments/: recordings live there."""
        return self.attachments.parent / "files"

    def _local_blob(self, sha: str) -> Path | None:
        """This device's copy of a blob a page uses: a picture or ink layer in attachments/, a recording in files/."""
        for found in sorted(self.attachments.glob(f"{sha}.*")):
            if found.suffix.lstrip(".") in BLOB_TYPES and found.suffix != ".ogg":
                return found
        found = self.files / f"{sha}.ogg"
        return found if found.is_file() else None

    def _keep_blob(self, data: bytes, sha: str) -> None:
        """Keep a fetched blob where Notes looks for it, by what its bytes are."""
        from .notes_attachments import picture_kind
        from .notes_ink import store_ink
        if picture_kind(data):
            store_picture(data, self.attachments)
        elif data[:2] == b"\x1f\x8b":
            store_ink(data, self.attachments)
        elif data[:4] == b"OggS":
            from .notes_files import store_file
            self.files.mkdir(mode=0o700, parents=True, exist_ok=True)
            staged = self.files / f".incoming-{sha}.ogg"
            try:
                staged.write_bytes(data)
                store_file(staged, self.files)
            finally:
                staged.unlink(missing_ok=True)
        else:
            raise PictureError("not a picture, an ink layer or a recording")

    def _fetch_picture(self, sha: str) -> str:
        """Have the blob (picture, ink layer, recording) here, fetching it from the host if need be:
        PICTURE_HERE, PICTURE_LATER, or PICTURE_ABSENT when the host has none."""
        from .connect_sync import ConnectError, HubResponseError
        if self._local_blob(sha):
            return PICTURE_HERE
        self.attachments.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.attachments / f".incoming-{sha}"
        try:
            self.http.download(f"{self.address}/api/hub/sync/notes/blobs/{sha}", temporary, token=self.token)
            data = temporary.read_bytes()
            if hashlib.sha256(data).hexdigest() != sha:
                _log(f"notes: the host's picture {sha[:12]} did not match its name; not kept")
                return PICTURE_LATER
            self._keep_blob(data, sha)
            return PICTURE_HERE
        except HubResponseError as error:
            if error.status == 429 or error.status >= 500:
                raise
            _log(f"notes: the host could not give picture {sha[:12]}: {error}")
            return PICTURE_ABSENT if error.status in (404, 410) else PICTURE_LATER
        except (ConnectError, PictureError, OSError) as error:
            _log(f"notes: picture {sha[:12]} could not be fetched: {error}")
            return PICTURE_LATER
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass

    def _runs_for(self, body: str, attachments: list[str], mine: Note | None) -> tuple[dict, ...]:
        """Formatting for the host's text: the host keeps no formatting, so
        this device's own is kept where the text around it is unchanged, and
        each picture goes back on an object character, in the order this
        device had them, new ones after."""
        runs: list[dict] = []
        order: list[str] = []
        widths: dict[str, int] = {}
        if mine is not None:
            old = mine.body
            prefix = 0
            limit = min(len(old), len(body))
            while prefix < limit and old[prefix] == body[prefix]:
                prefix += 1
            suffix = 0
            while suffix < limit - prefix and old[-1 - suffix] == body[-1 - suffix]:
                suffix += 1
            shift = len(body) - len(old)
            for run in sorted(mine.runs, key=lambda run: (run.get("start", 0), run.get("end", 0))):
                if run.get("style") == "image":
                    sha = picture_digest(str(run.get("src", "")))
                    if sha in attachments and sha not in order:
                        order.append(sha)
                        if isinstance(run.get("width"), int):
                            widths[sha] = run["width"]
                    continue
                start, end = run.get("start"), run.get("end")
                if not isinstance(start, int) or not isinstance(end, int):
                    continue
                if end <= prefix:
                    runs.append(dict(run))
                elif start >= len(old) - suffix:
                    runs.append(dict(run, start=start + shift, end=end + shift))
        order += [sha for sha in sorted(set(attachments)) if sha not in order]
        local_files = {run['start'] for run in runs if run.get('style') == 'file'}
        slots = [index for index, char in enumerate(body) if char == OBJECT and index not in local_files]
        absent = self.record["absent"]
        for index, sha in zip(slots, order):
            name = self._picture_name(sha)
            if name is None:
                if sha not in absent:
                    continue
                # Not here yet: Notes shows it as missing, and finds the file
                # by its content address whatever its type once it arrives.
                name = f"{sha}.png"
            run = {"start": index, "end": index + 1, "style": "image", "src": name}
            if sha in widths:
                run["width"] = widths[sha]
            runs.append(run)
        return tuple(sorted(runs, key=lambda run: (run["start"], run["end"])))

    def _retry_absent(self) -> None:
        """Ask again, every few minutes, for the pictures of pages taken
        without them."""
        absent: dict[str, float] = self.record["absent"]
        for sha in sorted(absent):
            if self.clock() - float(absent[sha] or 0) < ABSENT_RECHECK_SECONDS:
                continue
            state = self._fetch_picture(sha)
            if state == PICTURE_HERE:
                del absent[sha]
            else:
                absent[sha] = self.clock()

    def _check_host_pictures(self) -> None:
        """Owe the host every picture used here that it does not hold.

        The host names missing pictures only for pages it is sent; a page sent
        before it kept pictures, or whose picture upload was lost, would never
        be asked for again. Each picture kept here is checked once, and again
        daily, a few dozen per pass.
        """
        from .connect_sync import ConnectError, HubResponseError
        exists = getattr(self.http, "exists", None)
        record = self.record
        on_host: dict[str, float] = record["on_host"]
        for sha in list(on_host):
            if sha not in self._referenced:
                del on_host[sha]
        for sha in list(record["absent"]):
            if sha not in self._referenced:
                del record["absent"][sha]
        if exists is None:
            return
        owed = record["blobs"]
        checked = 0
        for sha in sorted(self._referenced):
            if checked >= MAX_BLOB_CHECKS:
                break
            if sha in owed or self.clock() - float(on_host.get(sha, 0) or 0) < BLOB_RECHECK_SECONDS:
                continue
            if self._local_blob(sha) is None:
                continue  # Not kept here: nothing this device could send.
            checked += 1
            try:
                held = exists(f"{self.address}/api/hub/sync/notes/blobs/{sha}", token=self.token)
            except (ConnectError, HubResponseError):
                return  # Asked again on a later pass.
            if held:
                on_host[sha] = self.clock()
            else:
                _log(f"notes: the host lacks picture {sha[:12]} used here; sending it")
                owed.setdefault(sha, {"reason": ""})

    def _refused(self, conflict: dict, bases: dict, pending_sent: dict, trashed) -> bool:
        """A change that named the very version the host holds, and was still
        not taken: the host keeps that page for another device. There is
        nothing to merge, so nothing is copied, and the change is not sent
        again until the page changes here (or there)."""
        note_id, etag = conflict.get("id"), conflict.get("etag")
        if not isinstance(note_id, str) or not etag or bases.get(note_id) != etag or conflict.get("deleted"):
            return False
        acked = self.record["notes"]
        if note_id in trashed:
            # Deleting it is refused for good: stop asking.
            acked.pop(note_id, None)
            _log(f"notes: the host keeps page {note_id} for another device; not deleting it there")
        else:
            acked[note_id] = {"etag": str(etag), "sent": pending_sent.get(note_id, ""), "refused": True}
            _log(f"notes: the host keeps page {note_id} for another device; "
                 "changes here stay on this device until it changes")
        return True

    def _batches(self, upserts: list[dict], deletes: list[dict]):
        batch: list[dict] = []
        size = 0
        for item in upserts:
            length = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
            if batch and (len(batch) >= MAX_BATCH_NOTES or size + length > MAX_BATCH_BYTES):
                yield batch, []
                batch, size = [], 0
            batch.append(item)
            size += length
        yield batch, deletes

    def _keep_conflicts(self, conflicts: list[dict], live: dict[str, Note], trashed: dict[str, Note],
                        bases: dict | None = None) -> int:
        """Keep the host's copy of every page it would not take, then send ours.

        The host's version is saved here as a page of its own, next to this
        device's version, so both survive; this device's version then becomes
        the current one on the host, based on the version the host reported.
        """
        acked = self.record["notes"]
        kept_versions: list = self.record["kept"]
        kept = 0
        store = NotesStore(self.store_path)
        try:
            for conflict in conflicts:
                note_id = conflict.get("id")
                if not isinstance(note_id, str):
                    continue
                theirs_etag = str(conflict.get("etag", ""))
                mine = live.get(note_id)
                if not conflict.get("deleted") and held_by_document(store, note_id, conflict):
                    _log(f"notes: page {note_id} is edited live here; version {theirs_etag[:12]} merges, no copy")
                    acked[note_id] = {"etag": theirs_etag, "sent": ""}
                    continue
                same = mine is not None and local_etag(mine) == theirs_etag
                version = kept_version(note_id, theirs_etag)
                if (not same and not conflict.get("deleted")
                        and (version in kept_versions or store.has_kept_version(version))):
                    # Guard: this version is already kept here; a second copy
                    # would only be a duplicate.
                    _log(f"notes: version {theirs_etag[:12]} of page {note_id} is already kept here; "
                         f"not making another copy (sent against {str((bases or {}).get(note_id))[:12]})")
                elif not same and not conflict.get("deleted"):
                    title = str(conflict.get("title", "")) or "Untitled page"
                    folder = conflict.get("folder_id")
                    try:
                        store.get_folder(folder) if isinstance(folder, str) else None
                    except KeyError:
                        folder = None
                    copy = store.create_note(folder_id=folder if isinstance(folder, str) else None,
                                             title=f"{title}{CONFLICT_SUFFIX}")
                    body = str(conflict.get("body", ""))
                    pictures = [sha for sha in conflict.get("attachments", []) or [] if _is_sha(sha)]
                    for sha in pictures:
                        if self._fetch_picture(sha) != PICTURE_HERE:
                            self.record["absent"][sha] = self.clock()
                    runs = self._runs_for(body, pictures, None)
                    details = self._usable_details(conflict, body, pictures)
                    if details and not detail_blobs(details["runs"]):
                        runs = tuple(details["runs"])       # Its ticks too.
                    store.update_note(copy.id, title=copy.title, body=body, runs=runs)
                    store.remember_kept_version(version)
                    kept_versions.append(version)
                    del kept_versions[:-MAX_KEPT_VERSIONS]
                    kept += 1
                if mine is not None and not conflict.get("deleted"):
                    self._merge_host_ink(store, conflict, mine)   # their strokes join ours; no copy for ink
                # Ours goes up next time on top of the version the host has.
                acked[note_id] = {"etag": theirs_etag, "sent": ""}
        finally:
            store.close()
        return kept

    def _owe(self, missing) -> None:
        """Note the pictures the host lacks; a refusal already recorded stays."""
        owed = self.record["blobs"]
        for sha in missing or []:
            if isinstance(sha, str) and len(sha) == 64 and all(c in "0123456789abcdef" for c in sha):
                owed.setdefault(sha, {"reason": ""})

    def _upload_pending(self) -> int:
        """Send the pictures still owed, each once, by content address."""
        from .connect_sync import HubResponseError
        owed: dict[str, dict] = self.record["blobs"]
        referenced = self._referenced
        removed = False
        for sha in list(owed):
            if sha not in referenced:
                # No page here uses it any more: nothing to send.
                del owed[sha]
                removed = True
        waiting = [sha for sha, entry in owed.items() if entry.get("reason") == STORAGE_FULL]
        freed_here = removed or any(
            ref not in referenced for sha in waiting for ref in owed[sha].get("refs", ()))
        if waiting and not freed_here:
            try:
                self._refresh_usage()
            except HubResponseError as error:
                if error.status == 429 or error.status >= 500:
                    raise
        used_now = self.usage.get("used_bytes")
        count = 0
        for sha in sorted(owed):
            entry = owed[sha]
            reason = entry.get("reason", "")
            if reason == TOO_LARGE:
                continue
            if reason == UNSUPPORTED and self.clock() - float(entry.get("at", 0) or 0) < BLOB_RECHECK_SECONDS:
                continue
            if reason == STORAGE_FULL and not freed_here and not (
                    isinstance(used_now, int) and isinstance(entry.get("used"), int) and used_now < entry["used"]):
                continue
            found = self._local_blob(sha)
            data = found.read_bytes() if found is not None else b""
            if found is None or hashlib.sha256(data).hexdigest() != sha:
                # Not kept here (or damaged): nothing this device can send.
                del owed[sha]
                continue
            extension = found.suffix.lstrip(".")
            try:
                self.http.put_bytes(f"{self.address}/api/hub/sync/notes/blobs/{sha}", data,
                                    BLOB_TYPES.get(extension, "application/octet-stream"), token=self.token)
            except HubResponseError as error:
                if error.status == 429:
                    raise
                if error.status == 507 or error.code == STORAGE_FULL:
                    # Every picture still owed waits: none would fit either.
                    used = self.usage.get("used_bytes")
                    if not isinstance(used, int):
                        used = self.usage.get("quota_bytes")
                    for other in owed.values():
                        if other.get("reason") != TOO_LARGE:
                            other.update(reason=STORAGE_FULL, used=used, refs=sorted(referenced))
                    break
                if error.status == 413 or error.code == TOO_LARGE:
                    entry.update(reason=TOO_LARGE)
                    continue
                if error.status == 415:
                    # A host that does not keep this kind yet (ink, recordings): text and details still sync.
                    entry.update(reason=UNSUPPORTED, at=self.clock())
                    continue
                if error.status >= 500:
                    break
                continue
            del owed[sha]
            self.record["on_host"][sha] = self.clock()
            count += 1
        return count

    def _publish_status(self) -> None:
        """Tell Notes which pictures are not synced and why."""
        owed = self.record.get("blobs", {})
        pictures = {sha: entry["reason"] for sha, entry in owed.items()
                    if entry.get("reason") in (STORAGE_FULL, TOO_LARGE)}
        try:
            write_sync_status({"pictures": pictures, **self.usage}, self.store_path.parent)
        except OSError:
            pass


def _item(note: Note, names: dict, details: dict | None = None) -> dict:
    """What is sent for a page; without details, the host keeps the ones it has."""
    item = {
        "id": note.id, "title": note.title, "body": note.body, "folder_id": note.folder_id,
        "folder_name": names.get(note.folder_id or "", ""), "favorite": bool(note.favorite),
        "created_at": note.created_at, "modified_at": note.modified_at,
        "attachments": note_attachments(note),
    }
    if details is not None:
        item["meta"] = details
    return item


PARENT_KEY = "connect-parent:"


def store_folder_name(store: NotesStore, note: Note) -> str:
    return {folder.id: folder.name for folder in store.list_folders()}.get(note.folder_id or "", "")


def _details(store: NotesStore, note: Note) -> dict | None:
    """This page's details as the host keeps them, or None when they cannot travel from here."""
    from .notes_sync_metadata import metadata
    try:
        details = metadata(store, note)
    except (ValueError, TypeError, KeyError):
        return None
    if any(run.get("style") == "file" and not _recording(run) for run in details["runs"]):
        return None
    return details


def _details_digest(item: dict) -> str | None:
    from .notes_sync_metadata import digest
    meta = item.get("meta")
    return digest(meta) if isinstance(meta, dict) else None


def _meta_fields(known: dict | None, meta, *, lossy: bool | None = None) -> dict:
    """What an acknowledgement remembers about a page's details."""
    from .notes_sync_metadata import digest
    fields = {}
    if isinstance(meta, dict):
        fields["meta"] = digest(meta)
    elif known and known.get("meta"):
        fields["meta"] = known["meta"]
    if lossy if lossy is not None else bool(known and known.get("lossy")):
        fields["lossy"] = True
    return fields


def _is_sha(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _log(message: str) -> None:
    print(f"luma-connect-sync: {message}", file=sys.stderr)


def _usage(reply: dict) -> dict:
    """The host's picture storage figures, when it gives them."""
    usage = {}
    for field, key in (("note_blob_quota_bytes", "quota_bytes"), ("note_blob_used_bytes", "used_bytes")):
        value = reply.get(field) if isinstance(reply, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            usage[key] = value
    return usage
