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
  synced goes to Recently Deleted with those changes, and Notes says so until
  the person answers: bring it back (everywhere), or let it go.
  Other details (formatting, icon, place, parent) go along without a word.
- A page the host has no record of, though it answered from the beginning, was
  never there, or the host went back to an earlier copy of its data: it is sent
  again.
- While the host cannot answer (busy, unreachable), the pages it no longer
  lists are held: neither removed nor sent. Pages never sent from here are held
  only by a device that has not finished a pull yet, which cannot tell them from
  deleted ones. A host that does not keep records (404, or ``complete: false``)
  proves nothing: only then do the guards of connect_notes decide.
- Where connect_guard would have kept the pages (most of the library at once),
  Notes says that they went, changed here or not: the record may come from an
  older client's snapshot rather than from the person.
- Before the first full look at the records moves anything, the library is
  copied beside itself (``notes.sqlite3.before-deletions-…``). Without room for
  the copy nothing is moved, and the next sync tries again.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import sqlite3
import sys

from .connect_guard import MASS_DROP_FLOOR, mass_drop
from .notes_backend import Note, NoteChangedError, NotesStore


def _log(message: str) -> None:
    print(f"luma-connect-sync: {message}", file=sys.stderr)


def followed(sync, store: NotesStore, note_id: str, revision: int | None = None, *,
             any_sign_in: bool = False) -> dict | None:
    """The record last followed here for this page, if it is this sign-in's, or any at this host."""
    memory = store.account_deletion(note_id)
    if memory is None:
        return None
    scope = str(memory.get("scope"))
    if scope != sync.scope and not (any_sign_in and scope.rpartition("|")[0] == sync.scope.rpartition("|")[0]):
        return None
    if isinstance(revision, int) and memory["rev"] > revision:
        return None   # The host started over: its revisions are not the ones remembered.
    return memory


def in_common(store: NotesStore, note_id: str, known: dict | None) -> dict:
    """{"synced": etag, "synced_meta": of its details}: the version this device and the account last had in common, for
    the memory of a deletion. Without the second where the details were never all here (``lossy``). A page brought back
    here and not sent since has both from its last deletion."""
    if known and known.get("etag"):
        details = None if known.get("lossy") else known.get("meta") or known.get("meta_etag")
        return {"synced": known["etag"], **({"synced_meta": details} if details else {})}
    before = store.account_deletion(note_id) or {}
    return {key: before[key] for key in ("synced", "synced_meta") if before.get(key)}


def _as_it_was(store: NotesStore, page: Note):
    """This page as it may have been synced: deleting a folder, or the page above, took it out of there."""
    layout = store.connection.execute("SELECT value FROM metadata WHERE key='cloud-layout'").fetchone()
    for folder in dict.fromkeys((page.folder_id, *(json.loads(layout[0]) if layout else ()))):
        for favorite in (page.favorite, not page.favorite):
            yield replace(page, folder_id=folder, favorite=favorite)


def all_there(sync, store: NotesStore, page: Note, known: dict | None) -> bool:
    """Whether the account had everything in this page, last synced as ``known``: text, formatting, pictures, ink and
    recordings."""
    from .notes_sync_metadata import metadata
    try:
        details = metadata(store, page)
    except (ValueError, TypeError, KeyError):
        return False
    above = store.connection.execute("SELECT parent_id FROM note_hierarchy WHERE child_id=?", (page.id,)).fetchone()
    parents = {details["parent"], above and above[0]}
    return bool(known) and any(sync.is_version(known, was, {**details, "parent": parent})
                               for was in _as_it_was(store, page) for parent in parents)


def written_here(sync, store: NotesStore, page: Note, known: dict | None) -> str:
    """Whether a page in Recently Deleted has text written here that was never synced ("" if not)."""
    if known:
        return "" if any(known.get("etag") == sync.etag_here(was) for was in _as_it_was(store, page)) else "edited"
    return (store.account_deletion(page.id) or {}).get("kept", "")


def deletion_memory(sync, store: NotesStore, page, known: dict | None, rev: int) -> dict:
    """What is remembered of the account's deletion of a page in Recently Deleted or cleared here
    (NotesStore.account_deletion). ``changed``: something in it was never sent, so another device's Delete Now does not
    take it along."""
    memory = {"scope": sync.scope, "rev": rev, "at": page.deleted_at}
    if not isinstance(page, Note):
        return {**memory, "etag": page.etag, "kept": "", **in_common(store, page.id, known)}
    before = followed(sync, store, page.id, any_sign_in=True)
    if not known and before and (before["rev"], before.get("at")) == (rev, page.deleted_at):
        return {**before, **memory}     # The sync state was lost; the library knows more.
    return {**memory, "etag": sync.etag_here(page), "kept": written_here(sync, store, page, known),
            **in_common(store, page.id, known), **({} if all_there(sync, store, page, known) else {"changed": True})}


def brought_back(sync, store: NotesStore, trashed: dict[str, Note], remote, revision=None) -> set[str]:
    """Pages in Recently Deleted that the host lists, where the sync state reads as if the deletion had yet to go
    up, but the library remembers that the host had it: the state was lost (a new registration) or never saved.
    The host is asked for what was written after those deletions: such a page was brought back elsewhere. One
    that was not has been live all along in the copy the host went back to, and the deletion goes up again.
    Pages nobody can say this about now are held."""
    asked, address = {}, sync.scope.rpartition("|")[0]
    for note_id in trashed.keys() & remote.keys():
        memory = store.account_deletion(note_id)
        if (memory is not None and memory.get("at") == trashed[note_id].deleted_at
                and str(memory.get("scope")).rpartition("|")[0] == address
                and (memory["scope"] != sync.scope or note_id in sync.record["notes"])):
            asked[note_id] = memory["rev"]
    if not asked:
        return set()
    try:
        items = _changes(sync, min(asked.values()))
    except _Later:
        sync.held |= asked.keys()
        return set()
    if items is None:    # No way to know. Not deleting there loses nothing.
        return {note_id for note_id, rev in asked.items() if not isinstance(revision, int) or rev <= revision}
    return {item["id"] for item in items if item.get("id") in asked and not item.get("deleted")
            and type(item.get("rev")) is int and item["rev"] > asked[item["id"]]}


def still_deleted(sync, store: NotesStore, gone: Note, item: dict, revision=None, *, back: bool = False) -> bool:
    """A page in Recently Deleted here that the host lists. True: the person deleted this very text here and the
    host does not know yet, so the deletion goes up (another folder or favourite there is not other text).
    False: it comes back, as it was written elsewhere since, or brought back there after the deletion this
    device knows of. What was written here and never synced is then kept as a page of its own; that one stays
    in Recently Deleted if it was the person who deleted it. ``back``: see brought_back."""
    from .connect_notes import keep_other_copy, note_attachments, note_etag
    known = sync.record["notes"].get(gone.id)
    memory = store.account_deletion(gone.id) if back else followed(sync, store, gone.id, revision)
    if memory is not None and memory.get("at") != gone.deleted_at:
        memory = None
    title, body, pictures = item.get("title"), item.get("body"), sorted(item.get("attachments") or [])
    same = (title, body, pictures) == (gone.title, gone.body, note_attachments(gone))
    if memory is None and (same or known and known.get("etag") == note_etag(
            title, body, gone.folder_id, gone.favorite, pictures)):
        return True
    if not same and not (known and known.get("etag") == sync.etag_here(gone)):
        copy = keep_other_copy(store, gone)
        if copy is not None and not (memory and memory.get("kept")):
            store.soft_delete_note(copy.id)
    return False


class _Later(Exception):
    """The host could not answer this time."""


def _changes(sync, since: int) -> list[dict] | None:
    """What the host wrote after this revision, deletions as records. None: it has no such list, or not all of it."""
    reply = _answer(sync, since)
    return None if reply is None else reply["items"]


def _answer(sync, since: int, *, whole: bool = True) -> dict | None:
    """The host's records after ``since``; None where it has no such answer, or, when ``whole``, has too many."""
    from .connect_sync import ConnectError, HubResponseError
    try:
        reply = sync.http.get_json(f"{sync.address}/api/hub/sync/notes?since={since}", token=sync.token)
    except ConnectError as error:
        status = error.status if isinstance(error, HubResponseError) else 0
        if status == 401:
            raise
        if status and status != 429 and status < 500:
            return None   # A host without the route.
        _log(f"notes: the host could not say which pages were deleted ({error}); asking again later")
        raise _Later from None
    items = reply.get("items") if isinstance(reply, dict) else None
    if not isinstance(items, list) or whole and reply.get("complete") is not True:
        return None
    return {**reply, "items": [item for item in items if isinstance(item, dict)]}


def _ask(sync, wanted: set[str], recent: set[str], first: bool) -> tuple[dict[str, int], set[str], bool]:
    """What the host says about pages it does not list: {id: revision of its deletion}, the ones it has
    after all, and whether it still owes an answer; ``sync.unrecorded`` are those it knows nothing of.
    ``recent`` pages were made here after the last look, so a record from before that look is not about them."""
    pulled = sync.record.get("pulled_revision")
    pulled = pulled if isinstance(pulled, int) and pulled > 0 else 0
    gone: dict[str, int] = {}
    present: set[str] = set()
    complete = False
    for since in dict.fromkeys((0, pulled) if first else (pulled, 0)):
        open_questions = wanted - gone.keys() - present
        # (With nothing pulled yet, from the beginning is since the last look.)
        if not (open_questions if since or first or not pulled else open_questions - recent):
            break
        try:
            items = _changes(sync, since)
        except _Later:
            return gone, present, True
        complete = complete or not since and items is not None
        for item in items or ():
            note_id = item.get("id")
            if note_id not in wanted:
                continue
            if item.get("deleted") is True and type(item.get("rev")) is int:
                gone[note_id] = item["rev"]
                present.discard(note_id)
            elif not item.get("deleted"):
                present.add(note_id)
                gone.pop(note_id, None)
    if complete:
        sync.unrecorded = wanted - gone.keys() - present
    return gone, present, False


def _looked(sync) -> str:
    return datetime.fromtimestamp(float(sync.record.get("pulled_at", 0) or 0), timezone.utc).isoformat(timespec="microseconds")


def _apart(sync) -> set[str]:
    """Pages from another account's time here (connect_notes._set_aside): they stay, whatever this account's
    records say, until they are edited again or the account's version could be taken."""
    return set(sync.record.get("withheld", ())) | getattr(sync, "_waiting", set())


def library_changed(sync) -> bool:
    """Whether the library holds a page older than the last look that this device has no record of, or lacks one
    it has a record of: another copy of the library is in place, or none. The host is asked before anything goes up."""
    looked, acked, apart = _looked(sync), sync.record["notes"], _apart(sync)
    store = NotesStore(sync.store_path)
    try:
        live, waiting = store.list_notes(), (sync.record.get("waiting") or {}).get("pages", ())
        if acked.keys() - {note.id for note in (*live, *store.list_notes(deleted=True))} - set(waiting) - store.cleared_pages().keys():
            return True
        return any(note.created_at <= looked and note.id not in acked and note.id not in apart
                   and followed(sync, store, note.id) is None
                   for note in live)
    finally:
        store.close()


def follow_records(sync, store: NotesStore, remote: dict, revision, *, cut_short: bool) -> tuple[int, bool]:
    """Follow the host's records for every page here that it no longer lists. (pages moved, whether to look again)
    Of a page cleared here only which deletion it was is remembered."""
    from .connect_notes_clearing import cleared_pages
    record, acked = sync.record, sync.record["notes"]
    first = not record.get("deletions_read")
    live = {note.id: note for note in store.list_notes()}
    trashed = {note.id: note for note in store.list_notes(deleted=True)}
    cleared = cleared_pages(store)
    away = trashed.keys() | cleared.keys()
    wanted = {note_id for note_id in live.keys() | (away if first else away & acked.keys())
              if note_id not in remote} - _apart(sync)
    if not wanted:
        return 0, False
    looked = _looked(sync)
    recent = {note_id for note_id in wanted if note_id in live and note_id not in acked
              and followed(sync, store, note_id) is None and live[note_id].created_at > looked}
    gone, present, owed = _ask(sync, wanted, recent, first)
    if not cut_short:
        sync.held |= present   # Written there since the list was read: the next pass takes it.
    if owed:
        finished = (record.get("finished", isinstance(record.get("pulled_revision"), int))
                    and not getattr(sync, "other_library", False))
        sync.held |= {i for i in wanted - gone.keys() if i in acked or not finished}
    seen = {}
    for note_id, page in {**trashed, **cleared}.items():
        if note_id in gone:
            # (The sync state may be newer than the library; of a cleared page the library says what was in it.)
            known = acked.pop(note_id, None)
            seen[note_id] = deletion_memory(sync, store, page, known if note_id in trashed else page.synced, gone[note_id])
    if seen:
        store.remember_account_deletions(seen)
    moves = not_brought_back(sync, store, {i: rev for i, rev in gone.items() if i in live}, revision)
    moved = move_to_recently_deleted(sync, store, moves)
    return moved, owed or moved < len(moves) or (bool(present) and not cut_short)


def not_brought_back(sync, store: NotesStore, records: dict[str, int], revision=None) -> dict[str, int]:
    """The records still to follow. A page whose record was followed before (or whose deletion was this
    device's own, its answer lost) is here because the person brought it back: it goes up as a new page."""
    acked, moves = sync.record["notes"], {}
    for note_id, rev in records.items():
        before = followed(sync, store, note_id, revision, any_sign_in=True)
        if before is not None and rev <= before["rev"]:
            acked.pop(note_id, None)
        elif (acked.get(note_id) or {}).get("deleting"):
            store.remember_account_deletions({note_id: {
                "scope": sync.scope, "rev": rev, "etag": sync.etag_here(store.get_note(note_id)),
                **in_common(store, note_id, acked.pop(note_id))}})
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
    acked, moved, many = sync.record["notes"], 0, False
    if len(records) >= MASS_DROP_FLOOR:
        synced = sum(1 for note in store.list_notes() if note.id in acked or note.id in records)
        many = mass_drop(synced, synced - len(records))
    for note_id, rev in sorted(records.items()):
        for _attempt in range(3):
            try:
                mine = store.get_note(note_id)
            except KeyError:
                break   # Deleted and cleared here this moment.
            if mine.deleted_at is not None:
                break
            known, before = acked.get(note_id), followed(sync, store, note_id)
            etag = sync.etag_here(mine)
            last = (known or before or {}).get("etag")
            if not last:
                notice = "unsynced"   # Nothing says whether it changed here since.
            elif not known and before.get("kept"):
                notice = before["kept"]   # Text the host never had; told once, brought back here, deleted again.
            elif last != etag or (known and sync.handwriting_or_voice_changed(store, mine, known)):
                notice = "edited"
            else:
                notice = "many" if many else ""
            try:
                store.trash_synced_note(note_id, expected=mine, notice=notice, deletion={
                    "scope": sync.scope, "rev": rev, "etag": etag, **in_common(store, note_id, known),
                    **({} if all_there(sync, store, mine, known) else {"changed": True})})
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
    """What to say about the pages deleted elsewhere that had changes here, or were most of the library, and
    those pages: one sentence for all that wait, until the person answers it (NotesStore.answer_deletion_notices)."""
    waiting = store.deletion_notices()
    if not waiting:
        return None
    ids, count, edited = list(waiting), len(waiting), list(waiting.values()).count("edited")
    if count == 1:
        title = store.get_note(ids[0]).display_title
        title = title if len(title) <= 60 else title[:59].rstrip() + "…"
        text = f"“{title}” was deleted on another device."
    else:
        text = f"{count} pages were deleted on another device."
    # "unsynced": nothing here says whether it was changed, so that is not said either. "many": it was not.
    return f"{text} Your changes are in Recently Deleted." if edited else text, ids
