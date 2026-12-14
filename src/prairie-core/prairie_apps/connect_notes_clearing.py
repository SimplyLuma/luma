# SPDX-License-Identifier: Apache-2.0
"""Pages cleared from Recently Deleted (notes_clearing), in sync.

The page's row is gone from the library; a record without its text stays (NotesStore.clear_deleted). Both syncs go
by that record, never by an empty page:

- A deletion the account was not told of yet goes up as it would have from Recently Deleted.
- The host lists the page: where it is still the version that was deleted here, the deletion goes up. Where it was
  written in since, or brought back after a deletion the account had, it is taken whole, as a page never seen here.
- Delete Now is passed on when the question said so (``everywhere``) and the account has the deletion: the host is
  told once which deletion it was, by its revision, and which version this device last had in common with it. What the
  host refuses is let go: the page was restored or deleted again meanwhile, or holds text, formatting or handwriting of
  another device that never came here. Delete Now removes only what this device knew, so that page keeps its own 30 days everywhere else.
- The host names at most 5,000 changes in one answer. Where more came since the last look, the newest it can name are
  followed, and the others keep their own 30 days here.
- Here, a page another device cleared by Delete Now is cleared only while it lies in Recently Deleted from that very
  deletion, with nothing in it the account never had. Any other page keeps its own 30 days.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import notes_clearing
from .connect_notes_deletions import _answer, _Later, _log, followed
from .notes_backend import NotesStore
from .notes_sync_metadata import digest

OFFERED = "notes_cleared"
#: As many as the host takes in one request.
MOST = 5000


@dataclass(frozen=True)
class Cleared:
    id: str
    deleted_at: str
    everywhere: bool          # Delete Now has yet to be passed on
    folder: str | None
    favorite: bool
    etag: str                 # the page as it was cleared
    runs: str                 # its formatting
    synced: dict              # {"etag", "meta", "lossy"}: the version last synced


def cleared_pages(store: NotesStore) -> dict[str, Cleared]:
    return {note_id: Cleared(note_id, row["at"], bool(row.get("now")), row.get("folder"), bool(row.get("favorite")),
                             row.get("etag", ""), row.get("runs", ""), row.get("synced") or {})
            for note_id, row in store.cleared_pages().items()}


def deletion_stands(sync, store: NotesStore, page: Cleared, item: dict, revision=None, *, back: bool = False) -> bool:
    """The host lists a page that was cleared here. True: it is what was deleted, and the deletion goes up. False:
    it was written in or brought back elsewhere since. ``back``: see connect_notes_deletions.brought_back."""
    from .connect_notes import note_etag
    memory = store.account_deletion(page.id) if back or page.id not in sync.record["notes"] else None
    if memory and memory.get("at") == page.deleted_at and (back or followed(sync, store, page.id, revision)):
        return False
    here = note_etag(item["title"], item["body"], page.folder, page.favorite, item.get("attachments") or [])
    if not {item["etag"], here} & {page.etag, page.synced.get("etag")}:
        return False
    meta = item.get("meta")
    return (not isinstance(meta, dict) or page.synced.get("meta") in (digest(meta), item.get("meta_etag"))
            or digest({"runs": meta.get("runs")}) == page.runs)


def pass_on(sync, store: NotesStore) -> None:
    """Tell the account which deletions the person made final with Delete Now. A request the host does not take is
    made again at the next pass, after the others."""
    from .connect_sync import HubResponseError
    entries = {}
    for page in cleared_pages(store).values():
        memory = page.everywhere and followed(sync, store, page.id, any_sign_in=True)
        if memory and memory.get("at") == page.deleted_at:
            # (A deletion followed by an earlier version of this app names its text here: only the same text passes.)
            entries[page.id] = {"id": page.id, "rev": memory["rev"], "etag": memory.get("synced") or memory["etag"],
                                **({"meta_etag": memory["synced_meta"]} if memory.get("synced_meta") else {})}
    wanted = sorted(entries)
    for start in range(0, len(wanted), MOST):
        part = [entries[note_id] for note_id in wanted[start:start + MOST]]
        try:
            reply = sync.http.post_json(f"{sync.address}/api/hub/sync/notes/changes", {
                "device_id": sync.device_id, "observed_at": sync.observed_at, "upserts": [], "deletes": [],
                "cleared": part}, token=sync.token)
        except HubResponseError as error:
            if error.status in (401, 429):
                raise
            _log(f"notes: the host did not take {len(part)} cleared page(s): {error}")
            continue
        if isinstance(reply.get("revision"), int):
            sync.record["sent_revision"] = reply["revision"]
        store.cleared_everywhere({row.get("id") for key in ("cleared", "not_cleared")
                                  for row in reply.get(key) or () if isinstance(row, dict)} & entries.keys())


def _newest(sync, since: int) -> dict | None:
    """The records after ``since``, or as many of the newest as the host names at once."""
    reply = _answer(sync, since, whole=False)
    if reply is None or reply.get("complete") is True or type(reply.get("revision")) is not int:
        return reply
    found, below, at = {**reply, "items": []}, since, reply["revision"]
    while at - below > 1:
        middle = (below + at) // 2
        reply = _answer(sync, middle, whole=False)
        if reply is None:
            return None
        if reply.get("complete") is True:
            found, at = reply, middle
        else:
            below = middle
    return found


def follow(sync, store: NotesStore, revision: int | None = None) -> bool:
    """Clear the pages here that another device cleared by Delete Now; whether to look again. ``cleared_looked`` in the
    record: how far the host was read, and for which deletions. A page that came to Recently Deleted since is asked
    about from its own deletion on."""
    if not notes_clearing.CLEARING:
        return False
    notices, stamps, waiting = store.deletion_notices(), store.deleted_stamps(), {}
    for page in store.list_notes(deleted=True):
        memory = followed(sync, store, page.id, revision, any_sign_in=True)
        if (memory and memory.get("at") == page.deleted_at and not memory.get("kept") and not memory.get("changed")
                and page.id not in notices):
            waiting[page.id] = memory["rev"]
    looked = sync.record.get("cleared_looked") or {}
    if revision is not None and looked.get("revision", 0) > revision:
        looked = {}     # The host went back to an earlier copy of its data.
    new = [rev for note_id, rev in waiting.items() if looked.get("pages", {}).get(note_id) != rev]
    if not waiting or not new and looked["revision"] == revision:
        return False
    since = min([*new, *([looked["revision"]] if looked else [])])
    try:
        reply = _newest(sync, since)
    except _Later:
        return True
    if reply is None or type(reply.get("revision")) is not int:
        return False
    gone = {item["id"] for item in reply["items"] if item.get("deleted") is True and item.get("cleared") is True
            and item.get("id") in waiting and item.get("rev") == waiting[item["id"]]}
    if gone:
        store.clear_deleted({note_id: stamps[note_id] for note_id in gone})
    sync.record["cleared_looked"] = {"revision": reply["revision"],
                                     "pages": {note_id: rev for note_id, rev in waiting.items() if note_id not in gone}}
    return False
