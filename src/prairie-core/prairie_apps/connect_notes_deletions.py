# SPDX-License-Identifier: Apache-2.0
"""Pages deleted on the person's other devices: what this device does about them.

The host keeps a record of every deletion, ``{id, deleted: true, rev}``, and
answers it from ``GET sync/notes?since=<revision>``. That record is the proof
a removal needs; a page merely missing from the host's list is not (connect_guard).

- Each record is followed once on each device. The page goes to Recently
  Deleted as it is here, however many there are. Which record was followed is
  remembered in the library, in the transaction that moves the page, so a page
  that is here although its record was followed was brought back by the person
  and goes up again. A newer record (a higher revision) is followed again.
- That memory holds one row for each page the account has as deleted: a row is
  dropped only once the host lists the page again, because any later deletion
  then has a higher revision than the one remembered. It is not dropped when
  the page leaves this library (an emptied Recently Deleted), so a page made
  again under the same id is not taken for the deleted one.
- A page whose text, pictures, ink or recordings changed here since it was last
  synced goes to Recently Deleted with those changes, and Notes says so once.
  Other details (formatting, icon, place, parent) go along without a word.
- While the host cannot answer (busy, unreachable), the pages it no longer
  lists are held: neither removed nor sent. A host that does not keep records
  (404, or ``complete: false``) proves nothing, and the mass guard decides.
- Before the first full look at the records moves anything, the library is
  copied beside itself (``notes.sqlite3.before-deletions-…``). Without room for
  the copy nothing is moved, and the next sync tries again.
"""
from __future__ import annotations

from datetime import datetime, timezone
import sqlite3
import sys

from .notes_backend import Note, NoteChangedError, NotesStore


def _log(message: str) -> None:
    print(f"luma-connect-sync: {message}", file=sys.stderr)


def followed(sync, store: NotesStore, note_id: str, revision: int | None = None) -> dict | None:
    """The record last followed here for this page, if it is this account's and this host's."""
    memory = store.account_deletion(note_id)
    if memory is None or memory.get("scope") != sync.scope:
        return None
    if isinstance(revision, int) and memory["rev"] > revision:
        return None   # The host started over: its revisions are not the ones remembered.
    return memory


def written_here(sync, store: NotesStore, page: Note, known: dict | None) -> bool:
    """Whether a page in Recently Deleted has text written here that was never synced."""
    memory = store.account_deletion(page.id) or {}
    return bool(memory.get("kept")) or bool(known) and known.get("etag") != sync.etag_here(page)


def deleted_here_since(sync, store: NotesStore, gone: Note, item: dict, revision) -> bool:
    """A page in Recently Deleted here that the host lists: whether it was deleted here and the host does not
    know yet (True), or was brought back elsewhere after the deletion this device knows of."""
    memory = followed(sync, store, gone.id, revision)
    if memory is not None and memory.get("at") == gone.deleted_at:
        return False
    # Nothing says which came first (lost sync state, or deleted again before it was sent): the times do.
    try:
        here = datetime.fromisoformat(str(gone.deleted_at)).timestamp()
    except ValueError:
        return False
    return here >= float(item.get("updated_at") or 0) / 1000


def keep_text_of_deleted(sync, store: NotesStore, gone: Note, item: dict, revision) -> None:
    """The host's version is about to take the place of a page in Recently Deleted here. Other text in it is
    kept as a page of its own: live when the page comes back and this text was written here after it was last
    synced (no other device has it), in Recently Deleted otherwise (the device that brought the page back
    may never have seen this version)."""
    from .connect_notes import keep_other_copy, note_attachments
    known, memory = sync.record["notes"].get(gone.id), followed(sync, store, gone.id, revision)
    unknown = known is None and (memory is None or memory.get("at") != gone.deleted_at)
    if (gone.title, gone.body, note_attachments(gone)) == (
            item.get("title"), item.get("body"), sorted(item.get("attachments") or [])):
        return
    if known and not written_here(sync, store, gone, known):
        return   # The host's version was made from this very one.
    copy = keep_other_copy(store, gone)
    if copy is not None and (known or not (unknown or written_here(sync, store, gone, known))
                             or deleted_here_since(sync, store, gone, item, revision)):
        store.soft_delete_note(copy.id)


def _ask(sync, wanted: set[str], recent: set[str], first: bool) -> tuple[dict[str, int], set[str], bool]:
    """What the host says about pages it does not list: {id: revision of its deletion}, the ones it has
    after all, and whether it still owes an answer. ``recent`` pages were made here after the last look,
    so a record from before that look is not about them."""
    from .connect_sync import ConnectError, HubResponseError
    pulled = sync.record.get("pulled_revision")
    pulled = pulled if isinstance(pulled, int) and pulled > 0 else 0
    gone: dict[str, int] = {}
    present: set[str] = set()
    for since in dict.fromkeys((0, pulled) if first else (pulled, 0)):
        open_questions = wanted - gone.keys() - present
        if not (open_questions if since or first else open_questions - recent):
            break
        try:
            reply = sync.http.get_json(f"{sync.address}/api/hub/sync/notes?since={since}", token=sync.token)
        except HubResponseError as error:
            if error.status == 401:
                raise
            if error.status == 429 or error.status >= 500:
                _log(f"notes: the host could not say which pages were deleted ({error}); asking again later")
                return gone, present, True
            break   # A host without the route.
        except ConnectError as error:
            _log(f"notes: the host could not say which pages were deleted ({error}); asking again later")
            return gone, present, True
        items = reply.get("items") if isinstance(reply, dict) else None
        if not isinstance(items, list) or reply.get("complete") is not True:
            continue
        for item in items:
            note_id = item.get("id") if isinstance(item, dict) else None
            if note_id not in wanted:
                continue
            if item.get("deleted") is True and type(item.get("rev")) is int:
                gone[note_id] = item["rev"]
                present.discard(note_id)
            elif not item.get("deleted"):
                present.add(note_id)
                gone.pop(note_id, None)
    return gone, present, False


def _looked(sync) -> str:
    return datetime.fromtimestamp(float(sync.record.get("pulled_at", 0) or 0), timezone.utc).isoformat(timespec="microseconds")


def library_changed(sync) -> bool:
    """Whether the library holds a page older than the last look that this device has no record of: another
    copy of the library is in place. The host is asked about it before anything goes up."""
    looked, acked = _looked(sync), sync.record["notes"]
    store = NotesStore(sync.store_path)
    try:
        return any(note.created_at <= looked and note.id not in acked and followed(sync, store, note.id) is None
                   for note in store.list_notes())
    finally:
        store.close()


def follow_records(sync, store: NotesStore, remote: dict, revision, *, cut_short: bool) -> tuple[int, bool]:
    """Follow the host's records for every page here that it no longer lists. (pages moved, whether to look again)"""
    record, acked = sync.record, sync.record["notes"]
    first = not record.get("deletions_read")
    live = {note.id: note for note in store.list_notes()}
    trashed = {note.id: note for note in store.list_notes(deleted=True)}
    wanted = {note_id for note_id in live.keys() | (trashed.keys() if first else trashed.keys() & acked.keys())
              if note_id not in remote}
    if not wanted:
        return 0, False
    looked = _looked(sync)
    recent = {note_id for note_id in wanted if note_id in live and note_id not in acked
              and followed(sync, store, note_id) is None and live[note_id].created_at > looked}
    gone, present, owed = _ask(sync, wanted, recent, first)
    if not cut_short:
        sync.held |= present   # Written there since the list was read: the next pass takes it.
    if owed:
        sync.held |= wanted - gone.keys()
    seen = {}
    for note_id in gone.keys() & trashed.keys():
        page = trashed[note_id]
        seen[note_id] = {"scope": sync.scope, "rev": gone[note_id], "etag": sync.etag_here(page), "at": page.deleted_at,
                         "kept": written_here(sync, store, page, acked.get(note_id))}
        acked.pop(note_id, None)
    if seen:
        store.remember_account_deletions(seen)
    moves = not_brought_back(sync, store, {i: rev for i, rev in gone.items() if i not in trashed}, revision)
    moved = move_to_recently_deleted(sync, store, moves)
    return moved, owed or moved < len(moves) or (bool(present) and not cut_short)


def not_brought_back(sync, store: NotesStore, records: dict[str, int], revision=None) -> dict[str, int]:
    """The records still to follow. A page whose record was followed before (or whose deletion was this
    device's own, its answer lost) is here because the person brought it back: it goes up as a new page."""
    acked, moves = sync.record["notes"], {}
    for note_id, rev in records.items():
        before = followed(sync, store, note_id, revision)
        if before is not None and rev <= before["rev"]:
            acked.pop(note_id, None)
        elif (acked.get(note_id) or {}).get("deleting"):
            acked.pop(note_id)
            store.remember_account_deletions({note_id: {
                "scope": sync.scope, "rev": rev, "etag": sync.etag_here(store.get_note(note_id))}})
        else:
            moves[note_id] = rev
    return moves


def move_to_recently_deleted(sync, store: NotesStore, records: dict[str, int]) -> int:
    """Follow these deletion records. A page that cannot be moved now is held for the next pass."""
    if not records:
        return 0
    if not sync.record.get("deletions_read"):
        try:
            store._backup_before_v70_write("deletions")
        except (OSError, sqlite3.Error) as error:
            _log(f"notes: {len(records)} page(s) were deleted on another device, but the library could not be "
                 f"copied first ({error}); nothing was moved, trying again later")
            sync.held |= records.keys()
            return 0
    acked, moved = sync.record["notes"], 0
    for note_id, rev in sorted(records.items()):
        for _attempt in range(3):
            mine = store.get_note(note_id)
            if mine.deleted_at is not None:
                break
            known, before = acked.get(note_id), followed(sync, store, note_id)
            etag = sync.etag_here(mine)
            last = (known or before or {}).get("etag")
            if not last:
                notice = "unsynced"   # Nothing says whether it changed here since.
            elif last != etag or (known and sync.handwriting_or_voice_changed(store, mine, known)):
                notice = "edited"
            else:
                notice = ""
            try:
                store.trash_synced_note(note_id, expected=mine, notice=notice,
                                        deletion={"scope": sync.scope, "rev": rev, "etag": etag})
            except NoteChangedError:
                continue   # Saved in Notes this moment: looked at again, with what was saved.
            break
        else:
            sync.held.add(note_id)
            continue
        acked.pop(note_id, None)
        moved += 1
    return moved


def forget_listed(store: NotesStore, remote: dict, live: dict) -> None:
    """The host lists these pages again: their old records are replaced there, and not needed here."""
    ids = [note_id for note_id in store.account_deletions() if note_id in remote and note_id in live]
    if ids:
        store.forget_account_deletions(ids)


# ------------------------------------------------------------- what Notes says

def deletion_notice(store: NotesStore) -> tuple[str, list[str]] | None:
    """One sentence about pages that went to Recently Deleted with changes in them, and those pages.
    Each page is given once."""
    notices = store.take_deletion_notices()
    if not notices:
        return None
    ids, kinds, count = list(notices), set(notices.values()), len(notices)
    title = f"“{store.get_note(ids[0]).display_title}”"
    if kinds == {"edited"}:
        what = f"{title} was" if count == 1 else f"{count} notes were"
        text = f"{what} deleted on another device; your changes are in Recently Deleted"
    elif kinds == {"changed"}:
        text = (f"{title}, which you deleted, was changed on another device; the changes are in Recently Deleted"
                if count == 1 else
                f"{count} notes you deleted were changed on another device; the changes are in Recently Deleted")
    elif "changed" in kinds:
        text = f"{count} deleted notes had changes; they are in Recently Deleted"
    else:
        text = (f"{title} was deleted on another device and is in Recently Deleted" if count == 1 else
                f"{count} notes were deleted on another device and are in Recently Deleted")
    return text, ids
