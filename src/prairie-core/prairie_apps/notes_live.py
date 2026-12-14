# SPDX-License-Identifier: Apache-2.0
"""Live co-editing in Notes: the open page as a Yjs document shared with the
person's other devices while it is open on them.

What happens while a page is open:

- Typing goes into the editor as always and, within a few milliseconds, into
  the page's document (notes_crdt.PageDoc) as the smallest edit that says it.
  The document's new updates go out in batches, one every 100 ms at most and
  one batch in flight, through luma-coeditd (org.projectluma.Coedit1), which
  seals them for this account and holds the one WebSocket to the Hub's relay.
  No request is spent per keystroke.
- Another device's batch is merged into the document and made in the editor
  in place: the caret, the selection and the scroll stay where they were, and
  nothing becomes an undo step here. Undo undoes only what was typed here
  (a Yjs UndoManager over this device's own changes).
- Where the caret is, and what is selected, goes out at most five times a
  second as presence and is drawn on the other device as a coloured caret
  with the device's name. It is never stored.
- The page as saved (the notes row) is still written by autosave, with the
  document state beside it in the same transaction, and every version saved
  is remembered in the document, so sync can tell a version that is already
  merged from one written elsewhere.
- A durable copy of the document goes to the account (an encrypted Sync
  record) after 10 s without typing, at least once a minute while typing,
  and when the page closes, so a device that was off catches up when it
  opens the page.

A page gets a document the first time it is opened with the live channel
available (this device in Sync); a page some device already turned into one
is taken from the account, never made twice. Without pycrdt or without
the channel, Notes saves whole pages as before.
"""
from __future__ import annotations

import base64
import json
import sys
import time
from typing import Callable

from gi.repository import Gio, GLib

from . import notes_crdt
from .notes_crdt import IMPORT, LOCAL, REMOTE, PageDoc

BUS = "org.projectluma.Coedit1"
PATH = "/org/projectluma/Coedit1"
BATCH_MS = 100                 # at most ten batches a second, one in flight
FLUSH_MS = 0                   # typing reaches the document as soon as the keystroke is done
INK_WAIT_MS = 20               # ...ink once the stroke is finished and drawn
DURABLE_QUIET_S = 10           # the account's copy after this long without a change...
DURABLE_MAX_S = 60             # ...and at least this often while typing goes on
PRESENCE_REPEAT_S = 15         # presence is said again this often, so a peer that joined late sees the caret
PRESENCE_STALE_S = 45          # a caret not heard from for this long goes away
JOIN_WAIT_MS = 2500            # a page with no document yet waits this long for the account's answer
MESSAGE_UPDATE, MESSAGE_STATE = b"U", b"S"


def _log(message: str) -> None:
    print(f"prairie-notes: live: {message}", file=sys.stderr)


class Channel:
    """org.projectluma.Coedit1, asynchronously. Every call failing quietly is the channel being away."""

    def __init__(self, on_signal: Callable[[str, tuple], None]) -> None:
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.on_signal = on_signal
        self.subscription = self.connection.signal_subscribe(
            BUS, BUS, None, PATH, None, Gio.DBusSignalFlags.NONE, self._signal)

    def _signal(self, _connection, _sender, _path, _interface, name, parameters) -> None:
        self.on_signal(name, parameters.unpack())

    def call(self, method: str, values: GLib.Variant | None, reply: str | None, done: Callable | None = None,
             timeout: int = 15000) -> None:
        def finished(connection, result):
            try:
                answer = connection.call_finish(result)
                value = answer.unpack()[0] if reply else None
                error = None
            except GLib.Error as failure:
                value, error = None, failure.message
            if done is not None:
                done(value, error)
        self.connection.call(BUS, PATH, BUS, method, values, GLib.VariantType(reply) if reply else None,
                             Gio.DBusCallFlags.NONE, timeout, None, finished)

    def call_sync(self, method: str, values: GLib.Variant | None, timeout: int = 3000):
        try:
            return self.connection.call_sync(BUS, PATH, BUS, method, values, None, Gio.DBusCallFlags.NONE, timeout, None)
        except GLib.Error as error:
            _log(f"{method}: {error.message}")
            return None

    def close(self) -> None:
        self.connection.signal_unsubscribe(self.subscription)


class LivePage:
    """One open page and its document, bound to the window's editor."""

    def __init__(self, live: "LiveNotes", note) -> None:
        self.live, self.window = live, live.window
        self.note_id = note.id
        self.doc: PageDoc | None = None
        self.ready = False
        self.closed = False
        self.device, self.name = "", ""
        self.peers: set[str] = set()
        self.carets: dict[str, dict] = {}
        self.outbox: list[bytes] = []
        self.in_flight = False
        self.batch_source = self.flush_source = self.durable_source = self.presence_source = 0
        self.dirty_since = 0.0          # changes not yet in the account's copy, since
        self.changed_at = 0.0
        self.undo = None
        self.subscriptions = []
        self._before: list | None = None
        self.confirmed = True           # False until the account took a document made here
        self.genesis = 0
        self.opened: tuple | None = None      # (note, page) as opened, while the account is asked for its document
        self.hold_source = 0
        self.remote_ink: dict | None = None   # the last ink run another device put in the document

    def _shown(self) -> bool:
        """The window's editor holds this page. Only then may the editor go into this document, or the
        document into the editor: a document never takes another note's content, nor gives it its own."""
        current = getattr(self.window, "current", None)
        return (not self.closed and current is not None and current.id == self.note_id
                and getattr(self.window, "_page_note_id", self.note_id) == self.note_id)

    # ------------------------------------------------------------ opening
    def open(self) -> None:
        """A page that has a document is live here at once; the account's copy merges when it arrives.
        A page that has none waits a moment for the account to say whether some device made one. It takes typing
        meanwhile: what is typed joins the document with the answer (_take_typed)."""
        stored = self.window.store.page_state(self.note_id)
        if stored is not None:
            try:
                self.doc = PageDoc(stored["state"])
            except ValueError:
                _log(f"page {self.note_id}: its document can't be read; asking the account for it")
                self.doc = None
        if self.doc is not None:
            self._reconcile_row()
            self._bind()
        else:
            self.opened = (self.window.current, self.window._page_state())
            self.hold_source = GLib.timeout_add(JOIN_WAIT_MS, self._stop_waiting)
        self.live.channel.call("Join", GLib.Variant("(s)", (self.note_id,)), "(s)", self._joined)

    def _stop_waiting(self) -> bool:
        """The channel didn't answer in time: the page is edited as a whole page this time."""
        self.hold_source = 0
        self.opened = None
        return GLib.SOURCE_REMOVE

    def _joined(self, answer: str | None, error: str | None) -> None:
        if self.closed:
            return
        data = {}
        if error is None and answer:
            try:
                data = json.loads(answer)
            except ValueError:
                data = {}
        if data:
            self.device, self.name = str(data.get("device", "")), str(data.get("name", ""))
        remote = notes_crdt_state(data.get("state", "")) if data else None
        if self.ready:
            # Live already (a document here): the account's copy is just more edits.
            if remote:
                self._merge_stored(remote)
            if data:
                self.peers_changed([{"device": p} for p in data.get("peers", [])])
            return
        opened = self.opened
        if self.hold_source:
            GLib.source_remove(self.hold_source)
            self.hold_source = 0
        self._stop_waiting()
        if not data or opened is None or not data.get("fetched", True):
            _log(f"page {self.note_id}: not live ({error or 'the account copy could not be read'})")
            return
        row, page = opened
        typed = self._shown() and self.window._page_state() != page
        if remote:
            self.doc = PageDoc(remote)
            self._reconcile_row(opened if typed else None)
            if typed:
                self._take_typed(page)
        else:
            # The page as it was opened, the same on every device; what was typed since is this device's edit.
            current = row if typed else self.window.store.get_note(self.note_id)
            self.doc = PageDoc.genesis(self.note_id, current.title, current.body, current.runs)
            self.genesis = PageDoc.genesis_client(self.note_id, current.title, current.body)
            self.confirmed = False
        self._bind()
        if typed:
            self.flush()
            self.window.live_changed_here()
        self.peers_changed([{"device": p} for p in data.get("peers", [])])
        if not self.confirmed:
            self._commit()          # the account learns this page has a document (or hands back the one it has)

    def _same(self, title: str, body: str, runs) -> bool:
        title_doc, body_doc, runs_doc = self.doc.materialize()
        return (title_doc, body_doc) == (title, body) and \
            notes_crdt.attribute_ranges(body_doc, runs_doc) == notes_crdt.attribute_ranges(body, runs)

    def _take_typed(self, page: tuple) -> None:
        """Typed here while the account was asked, and the document says something else than ``page``, the page as it
        was opened: both are edits of that page. The document's are made in the editor, where the typing stays."""
        theirs = self.doc.materialize()
        if self._same(*page):
            return
        start = PageDoc.genesis(self.note_id, *page)
        here, there = PageDoc(start.state()), PageDoc(start.state())
        here.set_content(*self.window._page_state(), apart=0)
        there.set_content(*theirs, apart=0)         # what stayed keeps its place, and so does the typing in it
        before, edits = here.body_tokens()[0], []
        watch = here.body.observe(lambda event: edits.extend(notes_crdt.delta_edits(event.delta, before)))
        here.apply_update(there.update_since(start.state_vector()))
        here.body.unobserve(watch)
        merged = here.materialize()
        self.window.page.apply_remote_edits(edits)
        self.window.live_title(merged[0])
        _title, body, runs = self.window._page_state()
        if body != merged[1] or notes_crdt.attribute_ranges(body, runs) != notes_crdt.attribute_ranges(*merged[1:]):
            self.window.live_show(*merged)

    def _reconcile_row(self, opened: tuple | None = None) -> None:
        """The editor shows the page as saved; make it and the document agree before they are bound. ``opened``: the
        page as it was opened, when it was typed on since; the editor is left alone then (_take_typed)."""
        if not self._shown():
            return
        row, (title, body, runs) = opened or (self.window.current, self.window._page_state())
        if self._same(title, body, runs):
            return
        show = self.window.live_show if opened is None else lambda *_document: None
        from .connect_notes import local_etag
        index = self.doc.version_index()
        entry = index.get(local_etag(row))
        taken_from = (self.window.store.page_state(self.note_id) or {}).get("taken_from", "")
        if entry is not None or (taken_from and any(v.get("device") == taken_from for v in index.values())):
            # A version this document has (it is newer here), or one from a device whose edits are on their way.
            show(*self.doc.materialize())
            return
        if self._keeps_document(row, (title, body, runs)):
            show(*self.doc.materialize())
            return
        # Saved by a device without documents (an older Notes, the web): merged as edits, never a copy.
        sv = self.doc.state_vector()
        if self.doc.set_content(title, body, runs, origin=IMPORT):
            self.outbox.append(self.doc.update_since(sv))
            self.dirty_since = self.dirty_since or time.monotonic()

    def _keeps_document(self, row, version: tuple) -> bool:
        """A saved version that is not in this document is merged into it as edits, except one that would take
        pictures, files, recordings or the title out of it, or empty it: that is a version from before what the
        document holds (the page as it was made, on a device whose copy is behind), not an edit. The document
        stays; a version with content of its own is kept beside it as "(other copy)". True when it stays."""
        lost = notes_crdt.lost_content(self.doc.materialize(), version, whole_page=True)
        if not lost:
            return False
        title, body, runs = version
        kept = ""
        if title.strip() or body.replace(notes_crdt.OBJECT, "").strip() or notes_crdt.media_of(runs):
            from .connect_notes import keep_other_copy
            from .notes_backend import Note
            copy = keep_other_copy(self.window.store, Note(row.id, title, body, tuple(runs), row.created_at,
                                                           row.modified_at, row.folder_id, row.favorite,
                                                           row.sort_order, None))
            kept = f"; that version is kept as page {copy.id}" if copy is not None else ""
        _log(f"page {self.note_id}: a saved version would take {', '.join(lost)} out of its document; "
             f"the document stays{kept}")
        return True

    def _bind(self) -> None:
        self.ready = True
        self.subscriptions = [(self.doc.body, self.doc.body.observe(self._body_event)),
                              (self.doc.title, self.doc.title.observe(self._title_event)),
                              (self.doc.meta, self.doc.meta.observe(self._meta_event))]
        from pycrdt import UndoManager
        self.undo = UndoManager(scopes=[self.doc.title, self.doc.body], capture_timeout_millis=500)
        self.undo.include_origin(LOCAL)
        self.window.live_bound(self)
        if self.outbox or self.dirty_since:
            self._mark_dirty()
            if self.outbox and not self.batch_source:
                self.batch_source = GLib.timeout_add(BATCH_MS, self._send_batch)
        self.presence_source = GLib.timeout_add_seconds(PRESENCE_REPEAT_S, self._presence_tick)

    def _unbind(self) -> None:
        for text, subscription in self.subscriptions:
            try:
                text.unobserve(subscription)
            except Exception:      # noqa: BLE001 - pycrdt raises its own error for a subscription already gone
                pass
        self.subscriptions = []

    def _adopt(self, stored: bytes) -> None:
        """Another device made this page's document at the same moment, from another version of the page:
        theirs is the document, this device's page merges into it as edits, and their version, if it
        differs from what this device had, is kept beside it as "(other copy)"."""
        if not self._shown():
            return
        title, body, runs = self.window._page_state()
        self._unbind()
        self.doc = PageDoc(stored)
        theirs = self.doc.materialize()
        if not self._same(title, body, runs):
            from .connect_notes import keep_other_copy
            from .notes_backend import Note
            current = self.window.current
            keep_other_copy(self.window.store, Note(current.id, theirs[0], theirs[1], theirs[2], current.created_at,
                                                    current.modified_at, current.folder_id, current.favorite,
                                                    current.sort_order, None))
            sv = self.doc.state_vector()
            self.doc.set_content(title, body, runs, origin=IMPORT)
            self.outbox = [self.doc.update_since(sv)]
        else:
            self.outbox = []
        self.confirmed = True
        self._bind()
        self._mark_dirty()

    def _covered(self, note) -> bool:
        """The saved page is a version this document already holds."""
        from .connect_notes import local_etag
        entry = self.doc.version_index().get(local_etag(note))
        return bool(entry) and notes_crdt.covers(self.doc.state_vector(), notes_crdt.unb64(entry["sv"]))

    # ------------------------------------------------------------ this device's typing
    def local_changed(self) -> None:
        if self.ready and not self.flush_source:
            self.flush_source = GLib.timeout_add(FLUSH_MS, self._flush_timer)

    def _flush_timer(self) -> bool:
        self.flush_source = 0
        ink = getattr(self.window.page, "ink", None)
        if ink is not None and ink.busy():
            # A stroke is being written or not drawn yet: the page is encoded once it is (a few ms on).
            self.flush_source = GLib.timeout_add(INK_WAIT_MS, self._flush_timer)
            return GLib.SOURCE_REMOVE
        self.flush()
        return GLib.SOURCE_REMOVE

    def busy(self) -> bool:
        """Another device's change is being made in the editor: the editor and document don't agree yet."""
        return self._before is not None or self.window.page.loading or self.window.loading

    def flush(self) -> None:
        """What the editor says now, into the document, and out."""
        if not self.ready or self.closed or self.busy() or not self._shown():
            return
        if self.flush_source:
            GLib.source_remove(self.flush_source)
            self.flush_source = 0
        title, body, runs = self.window._page_state()
        sv = self.doc.state_vector()
        if self.doc.set_content(title, body, runs, origin=LOCAL):
            self._queue(self.doc.update_since(sv))

    def _queue(self, update: bytes, durable: bool = True) -> None:
        self.outbox.append(update)
        self.changed_at = time.monotonic()
        if durable:
            self._mark_dirty()
        if not self.in_flight and not self.batch_source:
            self.batch_source = GLib.timeout_add(BATCH_MS if len(self.outbox) == 1 else 0, self._send_batch)

    def _send_batch(self) -> bool:
        self.batch_source = 0
        if not self.outbox or self.in_flight or self.closed or not self.confirmed:
            return GLib.SOURCE_REMOVE
        from pycrdt import merge_updates
        updates, self.outbox = self.outbox, []
        merged = updates[0] if len(updates) == 1 else merge_updates(*updates)
        self.in_flight = True
        self.live.channel.call("Send", GLib.Variant("(say)", (self.note_id, MESSAGE_UPDATE + merged)), None,
                               lambda _value, error: self._sent(merged, error))
        self.live.sent_batches += 1
        return GLib.SOURCE_REMOVE

    def _sent(self, merged: bytes, error: str | None) -> None:
        self.in_flight = False
        if error is not None:
            # The channel is away: what didn't go reaches the other device with the account's copy, or when a
            # peer asks for what it lacks. Nothing is lost here: it is in the document.
            self.live.unsent_batches += 1
        if self.outbox and not self.batch_source:
            self.batch_source = GLib.timeout_add(BATCH_MS, self._send_batch)

    # ------------------------------------------------------------ the other devices
    def message(self, data: bytes, device: str) -> None:
        if not self.ready or not data or not self._shown():
            return
        kind, payload = data[:1], data[1:]
        if kind == MESSAGE_STATE:
            # A device that just joined says what it has: it gets what it lacks, and asks for what this one lacks.
            self.live.channel.call("Send", GLib.Variant("(say)", (self.note_id, MESSAGE_UPDATE + self.doc.update_since(payload))), None)
            return
        if kind != MESSAGE_UPDATE:
            return
        self.flush()                              # this device's typing first, so the editor and document agree
        self._before = self.doc.body_tokens()[0]
        try:
            self.doc.apply_update(payload, origin=REMOTE)
        except ValueError:
            _log(f"page {self.note_id}: an update from {device[:8]} could not be read")
        finally:
            self._before = None
        self.live.received_batches += 1
        self.live.last_applied = time.monotonic()
        # Not marked for the account's copy: the device that typed it commits it (one write, not one per device).
        self.window.live_changed_here()

    def _body_event(self, event) -> None:
        if event.transaction.origin == LOCAL or self._before is None or not self._shown():
            return
        edits = notes_crdt.delta_edits(event.delta, self._before)
        # An undo or redo here is the person's own edit: what it removes is in the editor's record.
        self.window.page.apply_remote_edits(edits, local=getattr(self, "_undoing", False))

    def _meta_event(self, event) -> None:
        """Another device's handwriting: its layer joins the open one (notes_ink merge). Its snapshot
        arrives through sync; until it is here the merge waits, and is tried again when sync writes the page."""
        if event.transaction.origin == LOCAL or not self._shown():
            return
        run = self.doc.ink()
        if run is not None and run != self.remote_ink:
            self.remote_ink = run
            self.window.live_ink(run)

    def _title_event(self, event) -> None:
        if event.transaction.origin == LOCAL or not self._shown():
            return
        self.window.live_title(str(self.doc.title))

    def peers_changed(self, peers: list) -> None:
        now = {str(p.get("device", "")) for p in peers if isinstance(p, dict)}
        for gone in self.peers - now:
            self.carets.pop(gone, None)
            self.window.page.set_collaborator("live:" + gone, name="", hue=0)
        joined = now - self.peers
        self.peers = now
        if joined:
            self._say_state()
            self.caret_moved()
        self.window.live_peers(self)

    def _say_state(self) -> None:
        if self.peers and self.ready:
            self.live.channel.call("Send", GLib.Variant("(say)", (self.note_id, MESSAGE_STATE + self.doc.state_vector())), None)

    # ------------------------------------------------------------ carets
    def caret_moved(self) -> None:
        if not self.ready or self.closed or not self.peers or self.busy() or not self._shown():
            return
        page = self.window.page
        buffer = page.buffer
        carriers = page._carriers()
        head = page.body_index(buffer.get_iter_at_mark(buffer.get_insert()).get_offset(), carriers)
        anchor = page.body_index(buffer.get_iter_at_mark(buffer.get_selection_bound()).get_offset(), carriers)
        self.flush()
        presence = {"h": self.doc.sticky(head), "n": self.name, "c": notes_crdt.device_hue(self.device)}
        if anchor != head:
            presence["a"] = self.doc.sticky(anchor)
        self.live.channel.call("SetPresence", GLib.Variant("(say)", (self.note_id, json.dumps(presence).encode())), None)

    def _presence_tick(self) -> bool:
        if self.closed:
            self.presence_source = 0
            return GLib.SOURCE_REMOVE
        self.caret_moved()
        stale = [d for d, c in self.carets.items() if time.monotonic() - c["at"] > PRESENCE_STALE_S]
        for device in stale:
            self.carets.pop(device)
            self.window.page.set_collaborator("live:" + device, name="", hue=0)
        if stale:
            self.window.live_peers(self)
        return GLib.SOURCE_CONTINUE

    def presence(self, data: bytes, device: str) -> None:
        if not self.ready or not self._shown():
            return
        try:
            value = json.loads(data)
            name, hue = str(value.get("n", ""))[:60] or "Another device", int(value.get("c", 0)) % 360
        except (ValueError, TypeError, AttributeError):
            return
        page = self.window.page
        carriers = page._carriers()
        tokens = self.doc.body_tokens()[0]
        head = self.doc.resolve(str(value.get("h", "")), tokens)
        anchor = self.doc.resolve(str(value["a"]), tokens) if value.get("a") else None
        new = device not in self.carets
        self.carets[device] = {"name": name, "hue": hue, "at": time.monotonic()}
        if head is None:
            return
        page.set_collaborator("live:" + device, name=name, hue=hue, offset=page.buffer_offset(head, carriers),
                              anchor=page.buffer_offset(anchor, carriers) if anchor is not None else None)
        if new:
            self.window.live_peers(self)

    def row_changed(self, stored) -> None:
        """Sync wrote this page's saved version while it is open here."""
        if not self.ready or not self._shown():
            return
        self.flush()
        if self.remote_ink is not None:
            self.window.live_ink(self.remote_ink)   # its snapshot may have come with this write
        title, body, runs = self.doc.materialize()
        if (title, body) == (stored.title, stored.body) and \
                notes_crdt.attribute_ranges(body, runs) == notes_crdt.attribute_ranges(stored.body, stored.runs):
            return
        from .connect_notes import local_etag
        index = self.doc.version_index()
        entry = index.get(local_etag(stored))
        if entry is not None:
            if notes_crdt.covers(self.doc.state_vector(), notes_crdt.unb64(entry["sv"])):
                self.window.live_changed_here()      # this document is newer: the page is saved from it again
            return                                    # its edits are on their way from the device that saved it
        taken_from = (self.window.store.page_state(self.note_id) or {}).get("taken_from", "")
        if taken_from and any(v.get("device") == taken_from for v in index.values()):
            _log(f"page {self.note_id}: a version from {taken_from[:8]} arrived before its edits; waiting for them")
            return
        if self._keeps_document(stored, (stored.title, stored.body, stored.runs)):
            self.window.live_changed_here()          # the page is saved from the document again
            return
        # Written by a device without documents (an older Notes, the web): merged as edits, never a copy.
        sv = self.doc.state_vector()
        self._before = self.doc.body_tokens()[0]
        try:
            changed = self.doc.set_content(stored.title, stored.body, stored.runs, origin=IMPORT)
        finally:
            self._before = None
        if changed:
            self._queue(self.doc.update_since(sv))
        self.window.live_changed_here()

    # ------------------------------------------------------------ undo
    def undo_step(self, redo: bool = False) -> bool:
        if not self.ready or self.undo is None or not self._shown():
            return False
        self.flush()
        sv = self.doc.state_vector()
        self._before = self.doc.body_tokens()[0]
        self._undoing = True
        try:
            done = self.undo.redo() if redo else self.undo.undo()
        finally:
            self._before = None
            self._undoing = False
        if done:
            # An undo may only delete, which moves no state vector clock: the update carries its delete set.
            self._queue(self.doc.update_since(sv))
            self.window.live_changed_here()
        return bool(done)

    # ------------------------------------------------------------ saving
    def saving(self, title: str, body: str, runs, etag: str) -> tuple[bytes, bytes, dict] | None:
        """Autosave is writing the page: the version and the document go in the same transaction."""
        if not self.ready or not self._shown():
            return None
        self.flush()
        sv = self.doc.state_vector()
        self.doc.record_version(etag, self.device or "this-device")
        if self.doc.state_vector() != sv:
            # Peers learn the version now; the account's copy takes it with the next edit's commit.
            self._queue(self.doc.update_since(sv), durable=False)
        return self.doc.state(), self.doc.state_vector(), self.doc.version_index()

    def _mark_dirty(self) -> None:
        now = time.monotonic()
        if not self.dirty_since:
            self.dirty_since = now
        if self.durable_source:
            GLib.source_remove(self.durable_source)
        wait = max(0.5, min(DURABLE_QUIET_S, self.dirty_since + DURABLE_MAX_S - now))
        self.durable_source = GLib.timeout_add(int(wait * 1000), self._commit)

    def _commit(self) -> bool:
        self.durable_source = 0
        if self.doc is None or self.closed or not self.ready:
            return GLib.SOURCE_REMOVE
        self.flush()
        self.dirty_since = 0.0
        state = self.doc.state()

        def answered(value, error):
            if self.closed:
                return
            if error is not None or not value:
                self._mark_dirty()
                return
            data = json.loads(value)
            stored = notes_crdt_state(data.get("state", ""))
            if data.get("saved"):
                if not self.confirmed:
                    self.confirmed = True
                    if self.outbox and not self.batch_source:
                        self.batch_source = GLib.timeout_add(0, self._send_batch)
                return
            if stored and not self.confirmed and self.genesis not in notes_crdt.parse_state_vector(_state_vector(stored)):
                self._adopt(stored)
            elif stored:
                self.confirmed = True
                self._merge_stored(stored)
                self._mark_dirty()
            else:
                self.durable_source = GLib.timeout_add_seconds(int(data.get("retry_after") or 30), self._commit)
        self.live.channel.call("Commit", GLib.Variant("(say)", (self.note_id, state)), "(s)", answered)
        self.live.commits += 1
        return GLib.SOURCE_REMOVE

    def _merge_stored(self, stored: bytes) -> None:
        if not self._shown():
            return
        self._before = self.doc.body_tokens()[0]
        try:
            self.doc.apply_update(stored, origin=REMOTE)
        except ValueError:
            return
        finally:
            self._before = None
        self.window.live_changed_here()

    # ------------------------------------------------------------ closing
    def close(self, *, wait: bool = False) -> None:
        if self.closed:
            return
        if self.ready:
            self.flush()
            if self.outbox:
                self._send_batch()
        self.closed = True
        for source in ("batch_source", "flush_source", "durable_source", "presence_source"):
            if getattr(self, source):
                GLib.source_remove(getattr(self, source))
                setattr(self, source, 0)
        if self.hold_source:
            GLib.source_remove(self.hold_source)
            self.hold_source = 0
            self._stop_waiting()
        if self.doc is not None and self.ready:
            self._unbind()
            if self.dirty_since or wait:
                state = GLib.Variant("(say)", (self.note_id, self.doc.state()))
                if wait:
                    self.live.channel.call_sync("Commit", state, timeout=4000)
                else:
                    self.live.channel.call("Commit", state, "(s)")
        self.live.channel.call("Leave", GLib.Variant("(s)", (self.note_id,)), None)
        self.window.page.clear_collaborators()


def _state_vector(state: bytes) -> bytes:
    try:
        return PageDoc(state).state_vector()
    except ValueError:
        return b"\0"


def notes_crdt_state(text: str) -> bytes | None:
    if not text:
        return None
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class LiveNotes:
    """The live side of one Notes window: at most one open page at a time."""
    wanted, late = None, False      # the page that opens once the host has said whose these notes are

    def __init__(self, window) -> None:
        self.window = window
        self.page: LivePage | None = None
        self.channel = Channel(self._signal)
        self.sent_batches = self.unsent_batches = self.received_batches = self.commits = 0
        self.last_applied = 0.0

    @classmethod
    def start(cls, window) -> "LiveNotes | None":
        if not notes_crdt.available():
            return None
        try:
            return cls(window)
        except GLib.Error as error:
            _log(f"no session bus ({error.message})")
            return None

    def open(self, note) -> None:
        self.close_page()
        from .connect_library import ask_held
        self.wanted, self.late = note, False
        ask_held("notes", self._may_open, item=note.id)
        self.late = True

    def _may_open(self, held: str) -> None:
        note, self.wanted = self.wanted, None
        if note is None or held:
            return      # closed meanwhile, or these notes aren't the signed-in account's (connect_library.py)
        if self.late:
            # What was typed while the host was asked is in the page's row first, as when nothing is live.
            current = self.window.current
            if current is None or current.id != note.id:
                return
            self.window._flush_save()
            note = self.window.current
        self.page = LivePage(self, note)
        self.page.open()

    def close_page(self, *, wait: bool = False) -> None:
        self.wanted = None
        if self.page is not None:
            self.page.close(wait=wait)
            self.page = None

    def active(self) -> LivePage | None:
        return self.page if self.page is not None and self.page.ready and not self.page.closed else None

    def _signal(self, name: str, values: tuple) -> None:
        page = self.page
        if page is None or page.closed:
            return
        if name == "Channel":
            self.window.live_channel(json.loads(values[0]))
            return
        if values[0] != page.note_id:
            return
        if name == "Message":
            page.message(bytes(values[1]), values[2])
        elif name == "Presence":
            page.presence(bytes(values[1]), values[2])
        elif name == "Peers":
            try:
                page.peers_changed(json.loads(values[1]))
            except ValueError:
                pass

    def close(self) -> None:
        self.close_page(wait=True)
        self.channel.close()


class PageHistory:
    """Undo for a page no other device is on. GTK's own brings text back without its pictures, files and
    styles (it records characters only), and the next save wrote the page without them. So the same document
    and undo as a live page, kept here only: a step back is the whole edit back."""

    QUIET_MS = 250

    def __init__(self, window) -> None:
        self.window = window
        self.note_id = window.current.id
        self._before = None
        self._source = 0
        title, body, runs = window._saved_state
        self.doc = PageDoc.genesis(self.note_id, title, body, runs)
        from pycrdt import UndoManager
        self.undo = UndoManager(scopes=[self.doc.title, self.doc.body], capture_timeout_millis=500)
        self.undo.include_origin(LOCAL)
        self.subscriptions = [(self.doc.body, self.doc.body.observe(self._body_event)),
                              (self.doc.title, self.doc.title.observe(self._title_event))]

    def changed(self) -> None:
        if not self._source:
            self._source = GLib.timeout_add(self.QUIET_MS, self._flush_timer)

    def _flush_timer(self) -> bool:
        ink = getattr(self.window.page, "ink", None)
        if ink is not None and ink.busy():
            return GLib.SOURCE_CONTINUE
        self._source = 0
        self.flush()
        return GLib.SOURCE_REMOVE

    def _shown(self) -> bool:
        window = self.window
        return (self.doc is not None and self._before is None and not window.loading and not window.page.loading
                and window.current is not None and window.current.id == self.note_id == window._page_note_id)

    def flush(self) -> None:
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0
        if self._shown():
            self.doc.set_content(*self.window._page_state(), origin=LOCAL)

    def step(self, redo: bool = False) -> bool:
        if not self._shown():
            return False
        self.flush()
        self._before = self.doc.body_tokens()[0]
        try:
            return bool(self.undo.redo() if redo else self.undo.undo())
        finally:
            self._before = None

    def _body_event(self, event) -> None:
        if event.transaction.origin != LOCAL and self._before is not None:
            self.window.page.apply_remote_edits(notes_crdt.delta_edits(event.delta, self._before), local=True)

    def _title_event(self, event) -> None:
        if event.transaction.origin != LOCAL and self._before is not None:
            self.window.live_title(str(self.doc.title))

    def close(self) -> None:
        if self._source:
            GLib.source_remove(self._source)
            self._source = 0
        for owner, subscription in self.subscriptions:
            owner.unobserve(subscription)
        self.subscriptions, self.undo, self.doc = [], None, None
