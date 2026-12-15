#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Pages and folders deleted on one device stay deleted on every device, however late it comes online.

Two or three libraries (the real NotesStore) sync with a host that keeps rows, revisions and deletion
records as the Hub's store does. LUMA_NOTES_TEST_HUB=http://127.0.0.1:PORT runs the same cases against a
Hub served there instead; LUMA_NOTES_HISTORIES sets how many random histories run. All content is made up.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock
import urllib.error
import urllib.request
import uuid

from prairie_apps import connect_notes, connect_sync
from prairie_apps.connect_notes import NotesDeltaSync, note_etag
from prairie_apps.connect_sync import ConnectError, HubResponseError
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_layout_sync import NotesLayoutSync

try:
    from prairie_apps.connect_notes_deletions import deletion_notice
except ImportError:      # an earlier client, to show what it did
    def deletion_notice(_store):
        return None

REAL = os.environ.get("LUMA_NOTES_TEST_HUB", "")
HISTORIES = int(os.environ.get("LUMA_NOTES_HISTORIES", "40"))
FIRST_SEED = int(os.environ.get("LUMA_NOTES_FIRST_SEED", "0"))


class Hub:
    """store.mjs: notes, notesSince, applyNoteChanges, mirrorNotes, the notes-layout collection."""
    LIMIT = 5000

    def __init__(self, *, records: bool = True, refuses: bool = False) -> None:
        self.rows: dict[str, dict] = {}
        self.layout: dict[str, dict] = {}
        self.revision = self.layout_revision = 0
        self.records, self.refuses = records, refuses
        self.fail: dict[str, Exception] = {}      # part of a URL -> what it answers
        self.lose_answer = False                  # take the next change, and lose the answer
        self.sent: list[dict] = []
        self.urls: list[str] = []

    def live(self) -> set[str]:
        return {note_id for note_id, row in self.rows.items() if not row["deleted"]}

    def _troubled(self, url: str) -> None:
        self.urls.append(url)
        for part, error in self.fail.items():
            if part in url:
                raise error

    def get_json(self, url: str, *, token: str = "", timeout=None) -> dict:
        self._troubled(url)
        if url.endswith("/capabilities"):
            return {"notes_delta": 1, "notes_since": 1, "notes_layout": 2, **({"notes_deletions": 1} if self.refuses else {})}
        if "/events" in url:
            return {"revision": self.revision}
        if url.endswith("collections/notes-layout"):
            return {"revision": self.layout_revision,
                    "items": [{"uid": key, "data": data} for key, data in self.layout.items()]}
        if "/sync/notes?since=" in url and self.records:
            rows = [row for row in self.rows.values() if row["rev"] > int(url.rsplit("=", 1)[1])]
            if len(rows) > self.LIMIT:
                return {"revision": self.revision, "complete": False, "items": []}
            return {"revision": self.revision, "complete": True, "items": [
                {"id": row["id"], "deleted": True, "rev": row["rev"]} if row["deleted"] else dict(row)
                for row in sorted(rows, key=lambda row: row["rev"])]}
        assert url.split("?")[0].endswith("/sync/notes"), url
        # Without "rev", as mirrorNotes: only the changes say how new a page is.
        return {"items": [{key: value for key, value in row.items() if key not in ("rev", "deleted")}
                          for row in self.rows.values() if not row["deleted"]][:self.LIMIT]}

    def post_json(self, url: str, payload: dict, *, token: str = "") -> dict:
        payload = json.loads(json.dumps(payload))
        self._troubled(url)
        if url.endswith("collections/notes-layout"):
            for change in payload["changes"]:
                if change["op"] == "delete":
                    self.layout.pop(change["uid"], None)
                else:
                    self.layout[change["uid"]] = change["data"]
            self.layout_revision += 1
            self.revision += 1
            return self.get_json(url)
        self.sent.append(payload)
        allowed = {"device_id", "observed_at", "upserts", "deletes"} | ({"deletions"} if self.refuses else set())
        assert set(payload) <= allowed, payload.keys()
        accepted, deleted, conflicts, after = [], [], [], self.revision + 1
        shown = ("id", "etag", "title", "body", "folder_id", "favorite", "modified_at", "deleted", "attachments", "meta")
        changed = False
        for item in payload["upserts"]:
            base = item.pop("base_etag", None)
            row = self.rows.get(item["id"])
            etag = note_etag(item["title"], item["body"], item["folder_id"], item["favorite"], item["attachments"])
            if row and row["deleted"] and base and payload.get("deletions"):
                conflicts.append({"id": item["id"], "deleted": True, "rev": row["rev"], "etag": row["etag"]})
                continue
            if row and not row["deleted"] and base != row["etag"] and etag != row["etag"]:
                conflicts.append({key: row.get(key) for key in shown})
                continue
            if item.get("meta") is None and row:
                item["meta"] = row.get("meta")
            fresh = dict(item, etag=etag, deleted=False, origin_device_id=payload["device_id"])
            if not row or any(row.get(key) != value for key, value in fresh.items()):
                self.rows[item["id"]] = dict(fresh, rev=after, updated_at=time.time() * 1000)
                changed = True
            accepted.append({"id": item["id"], "etag": etag})
        for item in payload["deletes"]:
            row = self.rows.get(item["id"])
            if row and not row["deleted"]:
                if item["base_etag"] != row["etag"]:
                    conflicts.append({key: row.get(key) for key in shown})
                    continue
                row.update(deleted=True, rev=after, updated_at=time.time() * 1000, origin_device_id=payload["device_id"])
                changed = True
            deleted.append(item["id"])
        if changed:
            self.revision = after
        if self.lose_answer:
            self.lose_answer = False
            raise ConnectError("the answer was lost")
        return {"revision": self.revision, "accepted": accepted, "deleted": deleted, "conflicts": conflicts,
                "missing_blobs": []}


class ServedHub:
    """The same two calls against a Hub's own code (see the module's first lines)."""
    def __init__(self, **_options) -> None:
        self.account, self.sent, self.fail, self.urls, self.lose_answer = uuid.uuid4().hex, [], {}, [], False

    def _ask(self, url: str, token: str, payload=None) -> dict:
        path = url.split("https://hub.example", 1)[1]
        request = urllib.request.Request(REAL + path, data=None if payload is None else json.dumps(payload).encode(),
                                         headers={"Authorization": f"Bearer {self.account}:{token}",
                                                  "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as error:
            raise HubResponseError(error.code, error.read().decode()) from None

    def get_json(self, url: str, *, token: str = "", timeout=None) -> dict:
        self.urls.append(url)
        return self._ask(url, token)

    def post_json(self, url: str, payload: dict, *, token: str = "") -> dict:
        self.sent.append(payload)
        reply = self._ask(url, token, payload)
        if self.lose_answer:
            self.lose_answer = False
            raise ConnectError("the answer was lost")
        return reply

    def live(self) -> set[str]:
        return {item["id"] for item in self.get_json("https://hub.example/api/hub/sync/notes", token="web")["items"]}


class HttpHub:
    """A host's answers over real HTTP on this computer, for the clients the apps ship with."""
    def __init__(self, get, post) -> None:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def answer(self, call, *args) -> None:
                try:
                    status, body = 200, json.dumps(call("https://hub.example" + self.path, *args)).encode()
                except HubResponseError as error:
                    status, body = error.status, b"{}"
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self.answer(get)

            def do_POST(self) -> None:
                self.answer(post, json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Device:
    address = "https://hub.example"

    def __init__(self, root: Path, name: str, hub, client=NotesDeltaSync) -> None:
        self.name, self.hub, self.state, self.client = name, hub, {}, client
        self.path = root / name / "notes.sqlite3"
        self.store = NotesStore(self.path)
        self.log = ""

    def sync(self) -> None:
        delta = self.client(address=self.address, token=self.name, device_id=self.name, http=self.hub,
                            state=self.state, scope=f"{self.address}|{self.name}", store_path=self.path,
                            observed_at=1, attachments=self.path.parent / "attachments")
        said = io.StringIO()
        with redirect_stderr(said):
            try:
                assert delta.supported()
                delta.run()
                NotesLayoutSync(self._layout).run(self.store, pages=delta.account_pages())
            finally:
                self.state = json.loads(json.dumps(self.state))     # as it is kept on disk
                self.log = said.getvalue()

    def _layout(self, method: str, path: str, value=None) -> dict:
        url = f"{self.address}/api/hub/sync/{path}"
        return (self.hub.get_json(url, token=self.name) if method == "GET"
                else self.hub.post_json(url, value, token=self.name))

    @property
    def record(self) -> dict:
        return self.state[f"{self.address}|{self.name}|notes-delta"]

    def wipe_library(self) -> None:
        self.store.close()
        shutil.rmtree(self.path.parent)
        self.store = NotesStore(self.path)

    def keep_copy(self) -> Path:
        target = self.path.with_name(f"copy-{uuid.uuid4().hex}")
        with sqlite3.connect(target) as copy:
            self.store.connection.backup(copy)
        copy.close()
        return target

    def put_back(self, copy: Path) -> None:
        self.store.close()
        for end in ("", "-wal", "-shm"):
            Path(str(self.path) + end).unlink(missing_ok=True)
        shutil.copy(copy, self.path)
        self.store = NotesStore(self.path)

    def empty_recently_deleted(self) -> list[str]:
        """Only what the account knows as deleted: an unsent deletion has nothing else to go by."""
        where = "deleted_at IS NOT NULL AND 'sync-deletion:' || id IN (SELECT key FROM metadata)"
        with self.store.connection:
            bodies = [row[0] for row in self.store.connection.execute(f"SELECT body FROM notes WHERE {where}")]
            self.store.connection.execute(f"DELETE FROM notes WHERE {where}")
        return bodies

    def make(self, note_id: str, title: str, body: str) -> None:
        """A page written under an id the library does not have (an import, a page given back)."""
        fresh = self.store.create_note(title=title, body=body)
        with self.store.connection:
            self.store.connection.execute("UPDATE notes SET id=? WHERE id=?", (note_id, fresh.id))

    def write(self, note_id: str, body: str) -> None:
        note = self.store.get_note(note_id)
        self.store.update_note(note_id, title=note.title, body=body, runs=note.runs)

    def live(self) -> set[str]:
        return {note.id for note in self.store.list_notes()}

    def trash(self) -> dict[str, str]:
        return {note.id: note.body for note in self.store.list_notes(deleted=True)}

    def copies(self) -> list[Path]:
        return list(self.path.parent.glob("notes.sqlite3.before-deletions-*"))

    def says(self) -> str | None:
        notice = deletion_notice(self.store)
        return notice[0] if notice else None

    def reopen(self) -> None:
        """Notes was closed, or stopped, and starts again."""
        self.store.close()
        self.store = NotesStore(self.path)

    def restore_said(self) -> None:
        for note_id in deletion_notice(self.store)[1]:
            self.store.restore_note(note_id)


class Case(unittest.TestCase):
    hub_options: dict = {}

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="notes-deletions-"))
        self.hub = ServedHub() if REAL else Hub(**self.hub_options)
        self.devices: list[Device] = []
        patch = mock.patch.dict(os.environ, {"HOME": str(self.root), "XDG_DATA_HOME": str(self.root / "xdg")})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.a, self.b = self.device("a"), self.device("b")

    def device(self, name: str) -> Device:
        device = Device(self.root, name, self.hub)
        self.devices.append(device)
        self.addCleanup(lambda: device.store.close())
        return device

    def fill(self, count: int = 48) -> list[str]:
        ids = [self.a.store.create_note(title=f"Page {index}", body=f"text {index}").id for index in range(count)]
        self.round()
        self.assertEqual(self.b.live(), set(ids))
        return ids

    def round(self, times: int = 2) -> None:
        for _ in range(times):
            for device in self.devices:
                device.sync()

    def delete(self, device: Device, ids) -> None:
        for note_id in ids:
            device.store.soft_delete_note(note_id)

    def settled(self, live) -> None:
        self.round()
        for device in self.devices:
            self.assertEqual(device.live(), set(live), device.name)
        self.assertEqual(self.hub.live(), set(live))


class DeletionTests(Case):
    def test_most_of_the_library_deleted_while_the_other_was_offline(self) -> None:
        ids = self.fill()
        self.delete(self.a, ids[:46])
        self.a.sync()
        self.b.sync()
        self.assertEqual(self.b.live(), set(ids[46:]))
        self.assertEqual(set(self.b.trash()), set(ids[:46]), "in Recently Deleted, where they can be brought back")
        self.assertEqual(self.b.says(), "46 pages were deleted on another device.", "most of the library")
        self.settled(ids[46:])
        self.assertIsNone(self.a.says(), "the person did it here")
        self.b.restore_said()
        self.settled(ids)
        self.assertIsNone(self.b.says())

    def test_fewer_pages_go_without_a_word(self) -> None:
        ids = self.fill(30)
        self.delete(self.a, ids[:19])
        self.round()
        self.assertIsNone(self.b.says())
        self.settled(ids[19:])

    def test_most_of_the_library_with_a_change_in_one_is_one_line(self) -> None:
        ids = self.fill(30)
        self.delete(self.a, ids[:28])
        self.a.sync()
        self.b.write(ids[0], "text 0 and more")
        self.b.sync()
        self.assertEqual(self.b.says(), "28 pages were deleted on another device. Your changes are in Recently Deleted.")
        self.b.restore_said()
        self.settled(ids)
        self.assertEqual(self.a.store.get_note(ids[0]).body, "text 0 and more")

    def test_unsent_text_is_told_again_when_the_page_is_deleted_again(self) -> None:
        page, other = self.fill(2)
        self.b.write(page, "text 0 and more")
        self.delete(self.a, [page])
        self.a.sync()
        self.b.sync()
        said = self.b.says()
        self.assertIn("Your changes are in Recently Deleted", said)
        self.b.restore_said()
        self.a.store.restore_note(page)         # Brought back there too, and deleted again, before B looks.
        self.a.sync()
        self.delete(self.a, [page])
        self.a.sync()
        self.b.sync()
        self.assertEqual((self.b.trash()[page], self.b.says()), ("text 0 and more", said))
        self.settled([other])

    def test_stopped_before_the_state_was_kept(self) -> None:
        """B follows a deletion, or makes one, and ends before its state is written; the page is brought back on A."""
        for deleting in (self.a, self.b):
            with self.subTest(deleted_on=deleting.name):
                page, other = self.fill(2) if deleting is self.a else (page, other)
                self.b.sync()
                before = json.loads(json.dumps(self.b.state))
                self.delete(deleting, [page])
                deleting.sync()
                self.b.sync()
                self.a.sync()
                self.b.state = before
                self.a.store.restore_note(page)
                self.a.sync()
                self.b.sync()
                self.settled([page, other])

    def test_signed_in_again_after_it_was_brought_back_elsewhere(self) -> None:
        page, other = self.fill(2)
        self.delete(self.a, [page])
        self.round(1)
        self.assertIn(page, self.b.trash())
        self.a.store.restore_note(page)
        self.a.sync()
        self.b.state, self.b.name = {}, "b-again"      # A new registration, the same library.
        self.b.sync()
        self.settled([page, other])

    def test_restored_here_then_signed_in_again_before_it_was_sent(self) -> None:
        pages = self.fill(3)
        for own in (False, True):
            with self.subTest(own_deletion=own):
                page = pages[own]
                self.delete(self.b if own else self.a, [page])
                self.round()
                self.b.reopen()
                NotesStore(self.b.path).restore_note(page)
                self.b.state, self.b.name = {}, f"b-again-{own}"
                self.round()
                self.assertIn(page, self.b.live())
                self.settled(self.hub.live())
                self.assertIn(page, self.a.live())
                self.delete(self.a, [page])         # Deleted again since: that one counts.
                self.round()
                self.assertNotIn(page, self.b.live())
                self.settled(self.hub.live())

    def test_a_deletion_that_could_not_be_sent_and_was_undone_does_not_undo_a_later_one(self) -> None:
        page, other = self.fill(2)
        self.delete(self.b, [page])
        with mock.patch.object(self.hub, "post_json", side_effect=HubResponseError(502, "bad gateway")), \
                self.assertRaises(HubResponseError):
            self.b.sync()
        self.b.store.restore_note(page)
        self.settled([page, other])
        self.delete(self.a, [page])
        self.a.sync()
        self.settled([other])

    def test_the_copy_made_first_is_a_way_back(self) -> None:
        ids = self.fill(30)
        self.delete(self.a, ids[:28])
        self.a.sync()
        self.b.record.pop("deletions_read")
        self.b.sync()
        self.assertEqual(len(self.b.live()), 2)
        self.b.put_back(self.b.copies()[0])
        self.b.sync()
        self.b.restore_said()
        self.settled(ids)

    def test_a_device_the_guard_stopped_before_heals_after_the_update(self) -> None:
        ids = self.fill()
        self.delete(self.a, ids[:46])
        self.a.sync()
        # What the earlier version left on B: the list read, its revision noted, all pages still acknowledged.
        record = self.b.state["https://hub.example|b|notes-delta"]
        record.pop("deletions_read", None)
        record["pulled_revision"] = self.hub.get_json("https://hub.example/api/hub/sync/events?after=0", token="b")["revision"]
        record["pulled_at"] = time.time()
        self.store_kept_bare(self.b)
        self.b.sync()
        self.settled(ids[46:])
        self.assertEqual(len(self.b.copies()), 1, "the library was copied once, before they moved")
        kept = sqlite3.connect(self.b.copies()[0])
        self.assertEqual(kept.execute("SELECT count(*) FROM notes WHERE deleted_at IS NULL").fetchone()[0], 48)
        kept.close()
        self.assertEqual(self.a.copies(), [], "nothing moved on A")

    @staticmethod
    def store_kept_bare(device: Device) -> None:
        with device.store.connection:
            device.store.connection.execute("DELETE FROM metadata WHERE key LIKE 'sync-deletion%'")

    def test_without_room_for_the_copy_nothing_moves_and_it_is_tried_again(self) -> None:
        ids = self.fill(30)
        self.delete(self.a, ids[:25])
        self.a.sync()
        self.b.state["https://hub.example|b|notes-delta"].pop("deletions_read")
        self.b.write(ids[0], "more text")
        real = NotesStore._backup_before_v70_write

        def full(store, kind="v70"):
            if kind == "deletions":
                raise sqlite3.OperationalError("database or disk is full")
            real(store, kind)
        with mock.patch.object(NotesStore, "_backup_before_v70_write", full):
            self.b.sync()
        self.assertEqual(self.b.live(), set(ids))
        self.assertIn("nothing was moved", self.b.log)
        self.assertEqual(self.hub.live(), set(ids[25:]), "and the edited one was not sent either")
        self.b.sync()
        self.assertEqual(self.b.trash()[ids[0]], "more text")
        self.settled(ids[25:])

    def test_a_page_edited_here_goes_with_its_edit_and_is_told_until_answered(self) -> None:
        ids = self.fill(6)
        self.delete(self.a, ids[:5])
        self.a.sync()
        self.b.write(ids[0], "text 0 and more")
        self.b.sync()
        self.assertEqual(self.b.trash()[ids[0]], "text 0 and more")
        said = "“Page 0” was deleted on another device. Your changes are in Recently Deleted."
        self.assertEqual(self.b.says(), said)
        self.b.reopen()
        self.assertEqual(self.b.says(), said, "only an answer ends it")
        self.settled(ids[5:])
        self.assertEqual(self.b.says(), said)
        self.b.restore_said()
        self.assertIsNone(self.b.says())
        self.settled([ids[0], ids[5]])
        self.assertEqual(self.a.store.get_note(ids[0]).body, "text 0 and more", "with the edit, everywhere")

    def test_one_line_for_all_that_wait_and_restore_brings_all_back(self) -> None:
        ids = self.fill(8)
        for note_id in ids[:3]:
            self.b.write(note_id, f"{note_id} and more")
            self.delete(self.a, [note_id])
            self.a.sync()
            self.b.sync()
        self.assertEqual(self.b.says(), "3 pages were deleted on another device. Your changes are in Recently Deleted.")
        self.b.restore_said()
        self.settled(ids)
        for note_id in ids[:3]:
            self.assertEqual(self.a.store.get_note(note_id).body, f"{note_id} and more")
        self.assertIsNone(self.b.says())
        self.delete(self.b, ids[:1])
        self.assertIsNone(self.b.says(), "deleted by the person here: nothing to say")

    def test_a_dismissed_line_stays_dismissed_and_the_page_deleted(self) -> None:
        ids = self.fill(3)
        self.b.write(ids[0], "more")
        self.delete(self.a, ids[:1])
        self.a.sync()
        self.b.sync()
        self.b.store.answer_deletion_notices(deletion_notice(self.b.store)[1])
        self.b.reopen()
        self.assertIsNone(self.b.says())
        self.settled(ids[1:])
        self.assertIsNone(self.b.says())

    def test_only_details_changed_is_not_an_edit(self) -> None:
        ids = self.fill(6)
        self.delete(self.a, ids[:3])
        self.a.sync()
        self.b.store.set_mark("note", ids[0], {"kind": "dot", "hue": 220})
        self.b.store.reorder_note(ids[1], ids[4])
        self.b.sync()
        self.assertIsNone(self.b.says())
        self.settled(ids[3:])

    def test_handwriting_added_here_is_told(self) -> None:
        ids = self.fill(2)
        self.delete(self.a, ids[:1])
        self.a.sync()
        note = self.b.store.get_note(ids[0])
        run = {"start": 0, "end": 0, "style": "ink", "id": "i1", "src": "a" * 64 + ".ink"}
        with mock.patch("prairie_apps.notes_backend._validate_runs"), \
                mock.patch.object(NotesDeltaSync, "_describe", lambda self, store, note, names: connect_notes._item(note, names)):
            self.b.store.update_note(note.id, title=note.title, body=note.body, runs=(run,))
            self.b.sync()
        self.assertIn("Your changes are in Recently Deleted", self.b.says() or "")
        self.assertEqual(self.b.store.get_note(ids[0]).runs[0]["src"], run["src"])

    def test_restored_anywhere_is_back_everywhere_until_deleted_again(self) -> None:
        ids = self.fill(4)
        for device in (self.a, self.b):
            for restorer in (self.a, self.b):
                self.delete(device, ids[:1])
                self.settled(ids[1:])
                restorer.store.restore_note(ids[0])
                self.settled(ids)

    def test_a_page_deleted_here_and_written_elsewhere_before_the_host_knew_comes_back(self) -> None:
        ids = self.fill(3)
        self.b.write(ids[0], "written on b")
        self.b.sync()
        self.delete(self.a, ids[:1])
        self.settled(ids)
        self.assertEqual(self.a.store.get_note(ids[0]).body, "written on b")
        self.assertEqual(self.a.trash(), {}, "no other copy")
        self.assertIsNone(self.a.says())
        self.delete(self.a, ids[:1])
        self.settled(ids[1:])

    def test_text_deleted_here_before_it_was_sent_stays_in_recently_deleted(self) -> None:
        ids = self.fill(3)
        self.b.write(ids[0], "written on b")
        self.b.sync()
        self.a.write(ids[0], "written on a")
        self.delete(self.a, ids[:1])
        self.settled(ids)
        self.assertEqual(self.a.store.get_note(ids[0]).body, "written on b")
        self.assertEqual(list(self.a.trash().values()), ["written on a"])

    def test_only_details_changed_elsewhere_does_not_bring_a_deleted_page_back(self) -> None:
        ids = self.fill(4)
        folder = self.b.store.create_folder("Trips").id
        self.b.store.move_note(ids[0], folder)
        self.b.store.set_mark("note", ids[1], {"kind": "dot", "hue": 220})
        self.b.store.move_note(ids[2], folder)
        self.b.sync()
        self.a.write(ids[2], "written on a")
        self.delete(self.a, ids[:3])
        self.settled(ids[3:])
        self.assertEqual(self.a.trash()[ids[2]], "written on a")

    def test_written_elsewhere_between_the_look_and_the_deletion(self) -> None:
        ids = self.fill(3)
        real, done = NotesDeltaSync._exchange, []

        def race(delta):
            if delta.device_id == "a" and not done:
                done.append(True)
                self.b.write(ids[0], "written on b")
                self.b.sync()
            return real(delta)
        self.delete(self.a, ids[:1])
        with mock.patch.object(NotesDeltaSync, "_exchange", race):
            self.a.sync()
        self.settled(ids)
        self.assertEqual(self.a.store.get_note(ids[0]).body, "written on b")
        self.assertEqual((self.a.trash(), len(self.a.live())), ({}, 3), "no other copy")

    def test_a_library_lost_on_one_device_deletes_nothing_and_comes_back(self) -> None:
        ids = self.fill(10)
        self.delete(self.a, ids[:2])
        self.settled(ids[2:])
        self.b.wipe_library()
        self.settled(ids[2:])

    def test_lost_sync_state_revives_nothing(self) -> None:
        ids = self.fill(30)
        self.delete(self.a, ids[:25])
        self.a.sync()
        self.b.state.clear()
        self.b.sync()
        self.assertEqual(self.b.says(), "25 pages were deleted on another device.")
        self.settled(ids[25:])
        self.b.store.restore_note(ids[0])
        self.b.state.clear()
        self.settled([ids[0], *ids[25:]])

    def test_a_library_from_months_ago(self) -> None:
        ids = self.fill(30)
        old = self.b.keep_copy()
        self.delete(self.a, ids[:25])
        self.settled(ids[25:])
        self.b.put_back(old)
        for state in (self.b.state, {}):
            self.b.state = state
            self.settled(ids[25:])
            self.b.put_back(old)

    def test_a_page_listed_by_the_host_is_never_removed_for_an_old_record(self) -> None:
        for lose_state in (False, True):
            for emptied in ("a", "b", "ab"):
                for way in ("restore", "make"):
                    with self.subTest(lose_state=lose_state, emptied=emptied, way=way):
                        ids = self.fill_more(3)
                        self.delete(self.a, ids[:1])
                        self.round()
                        for device in self.devices:
                            if device.name in emptied:
                                device.empty_recently_deleted()
                        back = self.a if "a" not in emptied else self.b
                        if way == "restore" and ids[0] in back.trash():
                            back.store.restore_note(ids[0])
                        else:
                            back.empty_recently_deleted()
                            back.make(ids[0], "Again", "made again")
                        if lose_state:
                            for device in self.devices:
                                device.state.clear()
                        self.round()
                        for device in self.devices:
                            self.assertTrue(set(ids) <= device.live(), device.name)
                            device.state.clear()
                        self.round()
                        for device in self.devices:
                            self.assertTrue(set(ids) <= device.live(), device.name)
                        self.delete(self.a, ids[:1])
                        self.round()
                        self.assertNotIn(ids[0], self.b.live(), "a newer record counts again")

    def fill_more(self, count: int) -> list[str]:
        ids = [self.a.store.create_note(title=f"More {index}", body="text").id for index in range(count)]
        self.round()
        return ids

    def test_an_answer_lost_before_the_other_device_deleted_the_page(self) -> None:
        self.fill(2)
        page = self.b.store.create_note(title="New", body="new text").id
        self.hub.lose_answer = True
        with self.assertRaises(ConnectError):
            self.b.sync()
        self.a.sync()
        self.delete(self.a, [page])
        self.a.sync()
        self.assertNotIn(page, self.hub.live())
        self.round()
        self.assertNotIn(page, self.hub.live())
        self.assertNotIn(page, self.b.live())

    def test_undone_after_the_answer_to_the_deletion_was_lost(self) -> None:
        ids = self.fill(2)
        self.delete(self.a, ids[:1])
        self.hub.lose_answer = True
        with self.assertRaises(ConnectError):
            self.a.sync()
        self.a.store.restore_note(ids[0])
        self.settled(ids)

    def test_a_page_saved_in_notes_while_it_is_being_moved(self) -> None:
        ids = self.fill(2)
        self.delete(self.a, ids[:1])
        self.a.sync()
        real, typed = NotesStore.trash_synced_note, []

        def meanwhile(store, note_id, **keywords):
            if not typed:
                typed.append(True)
                self.b.write(note_id, "typed this moment")
            return real(store, note_id, **keywords)
        with mock.patch.object(NotesStore, "trash_synced_note", meanwhile):
            self.b.sync()
        self.assertEqual(self.b.trash()[ids[0]], "typed this moment")
        self.assertIn("Your changes are in Recently Deleted", self.b.says())

    def test_text_not_saved_yet_in_the_open_page_joins_it_in_recently_deleted(self) -> None:
        ids = self.fill(2)
        self.delete(self.a, ids[:1])
        self.settled(ids[1:])
        self.assertTrue(self.b.store.deleted_elsewhere(self.b.store.get_note(ids[0])))
        self.b.store.keep_deleted_edit(ids[0], title="Page 0", body="text 0, still typing", runs=())
        self.b.reopen()
        self.settled(ids[1:])
        self.assertEqual(self.b.says(), "“Page 0” was deleted on another device. Your changes are in Recently Deleted.")
        self.b.store.restore_note(ids[0])
        self.settled(ids)
        self.assertEqual(self.a.store.get_note(ids[0]).body, "text 0, still typing")


@unittest.skipIf(REAL, "needs a host that misbehaves")
class HostTests(Case):
    def test_without_records_the_guards_hold(self) -> None:
        for records, limit in ((False, 5000), (True, 1)):
            with self.subTest(records=records):
                self.setUp()
                ids = self.fill(30)
                self.hub.records = records
                get = self.hub.get_json
                self.hub.get_json = lambda url, **options: (
                    {"complete": False, "items": []} if limit == 1 and "?since=" in url else get(url, **options))
                for note_id in ids[:28]:
                    del self.hub.rows[note_id]           # gone without a deletion
                self.hub.revision += 1
                self.b.sync()
                self.assertEqual(self.b.live(), set(ids))
                self.hub.rows.clear()
                self.hub.revision += 1
                self.b.sync()
                self.assertEqual(self.b.live(), set(ids))

    def test_pages_the_host_lost_go_up_again(self) -> None:
        """It went back to an earlier copy of its data, or was emptied: it answers in full, and has no record."""
        ids = self.fill(30)
        for lost in (ids[:3], ids):
            with self.subTest(lost=len(lost)):
                for page in lost:
                    del self.hub.rows[page]
                self.hub.revision = 1 if lost is ids else self.hub.revision + 1
                self.round()
                self.settled(ids)
                self.assertEqual((self.a.trash(), self.b.trash()), ({}, {}))

    def test_an_older_text_from_the_host_does_not_replace_the_newer_one(self) -> None:
        page, gone, _other = self.fill(3)
        earlier = json.loads(json.dumps([self.hub.rows, self.hub.revision]))
        self.a.write(page, "a day of writing")
        self.a.write(gone, "a morning of writing")
        self.round()
        self.delete(self.b, [gone])
        self.hub.rows, self.hub.revision = earlier
        self.b.sync()
        self.assertIn("a morning of writing", self.b.trash().values(), "deleted here, and nowhere else by now")
        self.round(3)
        for device in (self.a, self.b):
            self.assertEqual(["a day of writing"], [note.body for note in device.store.list_notes() if note.id == page])

    def test_a_deletion_the_host_lost_goes_up_again(self) -> None:
        page, other = self.fill(2)
        earlier = json.loads(json.dumps(self.hub.rows))
        self.delete(self.b, [page])
        before = json.loads(json.dumps(self.b.state))
        self.b.sync()
        self.hub.rows, self.b.state = earlier, before       # The page is listed as it was all along.
        self.hub.revision += 1
        self.b.sync()
        self.assertEqual(self.hub.live(), {other})

    def test_pages_never_sent_wait_only_for_a_device_that_knows_nothing_yet(self) -> None:
        ids = self.fill(3)
        self.delete(self.a, ids[:1])
        self.a.sync()
        for fault, waits in ((HubResponseError(503, "busy"), True), (ConnectError("no route"), True),
                             (HubResponseError(404, "none"), False)):
            with self.subTest(fault=str(fault)):
                self.hub.fail["?since="] = fault
                new = self.b.store.create_note(title="New", body="written here").id
                self.b.sync()
                self.assertIn(new, self.hub.live(), "its state says what was sent from here")
                lost = self.device(f"lost {waits} {fault}")
                theirs = lost.store.create_note(title="Theirs", body="perhaps deleted elsewhere").id
                lost.sync()
                self.assertEqual(theirs in self.hub.live(), not waits)
                self.hub.fail.clear()
                lost.sync()
                self.assertIn(theirs, self.hub.live())

    def test_a_restored_page_waits_while_the_host_cannot_say(self) -> None:
        page, other = self.fill(2)
        before = json.loads(json.dumps(self.b.state))
        self.delete(self.a, [page])
        self.round(1)
        self.a.store.restore_note(page)
        self.a.sync()
        self.b.state = before
        self.hub.fail["?since="] = HubResponseError(503, "busy")
        self.b.sync()
        self.assertEqual((self.b.live(), self.hub.live()), ({other}, {page, other}), "neither taken nor deleted")
        self.hub.fail.clear()
        self.settled([page, other])

    def test_a_page_that_can_never_be_taken_does_not_keep_the_rest_open(self) -> None:
        ids = self.fill(5)
        self.delete(self.a, ids[:1])
        self.round()
        odd = dict(self.hub.rows[ids[1]], id="odd", title="  odd ", rev=self.hub.revision + 1)
        self.hub.rows["odd"] = dict(odd, etag=note_etag(odd["title"], odd["body"], None, False, []))
        self.hub.revision += 1
        self.b.record.pop("deletions_read")      # Just updated.
        self.b.sync()
        self.hub.urls.clear()
        for _ in range(5):
            self.b.sync()
        pulls = [url for url in self.hub.urls if "/sync/notes" in url]
        self.assertEqual(len(pulls), 1, "tried once more at once, then later")
        self.b.record["waiting"]["at"] -= 600
        self.b.sync()
        self.assertEqual(len([url for url in self.hub.urls if "/sync/notes" in url]), 2)
        self.assertFalse(any("since=0" in url for url in self.hub.urls))
        self.hub.rows["odd"].update(title="odd", etag=note_etag("odd", odd["body"], None, False, []))
        self.hub.revision += 1
        self.b.sync()
        self.assertIn("odd", self.b.live())
        self.assertNotIn("waiting", self.b.record)

    def test_a_deleted_folder_stays_deleted_when_the_records_could_not_be_read_once(self) -> None:
        folder = self.a.store.create_folder("Trips").id
        for index in range(3):
            self.a.store.create_note(title=f"T{index}", body="t", folder_id=folder)
        keep = self.a.store.create_note(title="K", body="k").id
        self.round()
        self.a.store.trash_folder(folder)
        self.a.sync()
        self.hub.fail["?since="] = HubResponseError(503, "busy")
        self.b.sync()
        self.hub.fail.clear()
        self.b.sync()
        self.settled([keep])
        self.assertEqual([len(device.store.list_folders()) for device in self.devices], [0, 0])

    def test_through_the_client_it_ships_with(self) -> None:
        from prairie_apps.connect_sync import HubClient
        ids = self.fill(6)
        server = HttpHub(self.hub.get_json, self.hub.post_json)
        self.addCleanup(server.close)
        for device in self.devices:
            device.hub, device.address, device.state = HubClient(), server.address, {}
        self.delete(self.a, ids[:2])
        new = self.b.store.create_note(title="New", body="written here").id
        self.hub.urls.clear()
        self.settled([*ids[2:], new])
        self.assertTrue(any("?since=" in url for url in self.hub.urls))

    def test_more_changes_than_the_host_lists(self) -> None:
        ids = self.fill(30)
        self.hub.LIMIT = 29
        self.delete(self.a, ids[:25])
        self.a.sync()
        self.b.sync()      # the 25 moved since this device looked fit in one answer
        self.assertEqual(self.b.live(), set(ids[25:]))
        more = self.fill_b(30)
        self.hub.LIMIT = 20
        self.b.sync()
        self.assertTrue(set(more) <= self.b.live())

    def fill_b(self, count: int) -> list[str]:
        self.hub.LIMIT = 5000
        ids = [self.a.store.create_note(title=f"Late {index}", body="text").id for index in range(count)]
        self.round()
        self.delete(self.a, ids)
        self.a.sync()
        return ids

    def test_while_the_host_cannot_answer_the_pages_wait(self) -> None:
        ids = self.fill(6)
        self.delete(self.a, ids[:3])
        self.a.sync()
        self.b.write(ids[0], "edited")
        for error in (HubResponseError(503, "busy"), HubResponseError(429, "slow down"), ConnectError("no network")):
            self.hub.fail = {"since=": error}
            self.b.sync()
            self.assertEqual(self.b.live(), set(ids))
            self.assertEqual(self.hub.live(), set(ids[3:]), "nothing went up over the deletions")
        self.hub.fail = {}
        self.settled(ids[3:])

    def test_a_host_that_spoke_delta_never_gets_a_snapshot(self) -> None:
        self.fill(2)
        for error in (401, 404, 503):
            for state in (self.b.state, {"https://hub.example|notes-delta-spoken": True}):
                for value in state.values():
                    if isinstance(value, dict):
                        value.pop("checked", None)
                self.hub.fail = {"capabilities": HubResponseError(error, "no")}
                delta = NotesDeltaSync(address="https://hub.example", token="b", device_id="b", http=self.hub,
                                       state=state, scope="https://hub.example|b", store_path=self.b.path, observed_at=1)
                with self.assertRaises(ConnectError):
                    delta.supported()
        self.assertFalse([item for item in self.hub.sent if "items" in item])

    def test_without_the_capability_the_request_is_as_before(self) -> None:
        self.fill(2)
        self.assertTrue(self.hub.sent)
        self.assertFalse([item for item in self.hub.sent if "deletions" in item])

    def test_beside_a_device_with_an_earlier_version(self) -> None:
        """It sends its edit on top of the deletion and the host takes it: here that is a page that came back."""
        ids = self.fill(4)
        row = dict(self.hub.rows[ids[0]])
        self.delete(self.a, ids[:2])
        self.a.sync()
        change = {key: row[key] for key in ("id", "title", "folder_id", "folder_name", "favorite", "created_at",
                                            "modified_at", "attachments")}
        self.hub.post_json("https://hub.example/api/hub/sync/notes/changes", {
            "device_id": "old", "observed_at": 1, "deletes": [],
            "upserts": [dict(change, body="edited there", base_etag=row["etag"])]})
        self.settled([ids[0], *ids[2:]])
        self.assertEqual(self.a.store.get_note(ids[0]).body, "edited there")
        self.delete(self.b, ids[:1])
        self.settled(ids[2:])

    def test_a_host_that_lost_its_folder_list_gets_it_again(self) -> None:
        folder = self.a.store.create_folder("Recipes").id
        self.round()
        self.hub.layout, self.hub.layout_revision = {}, 0
        self.round()
        for device in self.devices:
            self.assertIn(folder, {item.id for item in device.store.list_folders()})
        self.assertIn(folder, self.hub.layout)


class RefusingHostTests(DeletionTests):
    hub_options = {"refuses": True}

    def test_deleted_between_the_look_and_the_send(self) -> None:
        ids = self.fill(3)
        self.b.write(ids[0], "edited on b")
        real = NotesDeltaSync._exchange

        def race(delta):
            if delta.device_id == "b" and ids[0] in self.a.live():
                self.delete(self.a, ids[:1])
                self.a.sync()
            return real(delta)
        with mock.patch.object(NotesDeltaSync, "_exchange", race):
            self.b.sync()
        if "notes_deletions" not in self.hub.get_json("https://hub.example/api/hub/sync/capabilities", token="b"):
            self.skipTest("this host does not refuse")
        self.assertEqual(self.hub.live(), set(ids[1:]))
        self.assertEqual(self.b.trash()[ids[0]], "edited on b")
        self.assertIn("Your changes are in Recently Deleted", self.b.says())
        self.settled(ids[1:])


class FolderTests(Case):
    def folders(self, device: Device) -> set[str]:
        return {folder.name for folder in device.store.list_folders()}

    def test_a_deleted_folder_goes_everywhere_whatever_changed_in_it(self) -> None:
        for change in (lambda s, f: None, lambda s, f: s.set_folder_favorite(f, True), lambda s, f: s.rename_folder(f, "Y"),
                       lambda s, f: s.set_mark("folder", f, {"kind": "dot", "hue": 220})):
            for deleting, other in ((self.a, self.b), (self.b, self.a)):
                folder = self.a.store.create_folder("X").id
                inner = self.a.store.create_folder("In X", parent_id=folder).id
                pages = [self.a.store.create_note(title="p", folder_id=each).id for each in (folder, inner)]
                empty = self.a.store.create_folder("Empty").id
                self.round()
                deleting.store.trash_folder(folder)
                deleting.store.trash_folder(empty)
                change(other.store, folder)
                self.round()
                for device in self.devices:
                    self.assertEqual(self.folders(device), set(), device.name)
                    self.assertFalse(set(pages) & device.live())

    def test_a_folder_with_a_page_that_was_not_deleted_stays_with_it_on_both(self) -> None:
        folder = self.a.store.create_folder("Trips").id
        old = self.a.store.create_note(title="old", folder_id=folder).id
        self.round()
        self.a.store.trash_folder(folder)
        fresh = self.b.store.create_note(title="written offline", folder_id=folder).id
        self.round(3)
        for device in self.devices:
            self.assertEqual(self.folders(device), {"Trips"}, device.name)
            self.assertEqual(device.live(), {fresh})
            self.assertEqual(device.store.get_note(fresh).folder_id, folder)
        self.assertNotIn(old, self.hub.live())

    def test_a_new_folder_with_an_icon_is_not_doubled(self) -> None:
        folder = self.a.store.create_folder("Trips", mark={"kind": "dot", "hue": 220}).id
        self.a.store.create_note(title="p", folder_id=folder)
        self.a.store.set_folder_favorite(folder, True)
        self.b.store.create_folder("Other")
        self.b.sync()
        self.round(3)
        for device in self.devices:
            self.assertEqual(self.folders(device), {"Trips", "Other"}, device.name)


class History:
    """One random history, and what must be true at its end. Each removal and return of a page is kept with
    the moves its device knew of, so one made without knowing of the other may win either way, and a deletion
    that reaches the host after other text it did not know of may not count."""

    def __init__(self, case: Case, seed: int) -> None:
        self.case, self.random = case, random.Random(seed)
        self.devices = [case.a, case.b] + ([case.device("c")] if seed % 3 == 0 else [])
        self.seen = {device.name: set() for device in self.devices}
        self.account: set[int] = set()
        self.moves: list[tuple[int, str, str, frozenset]] = []
        self.words: set[str] = set()
        self.let_go: set[str] = set()
        self.wiped = False
        self.trail: list[str] = []

    def note(self, device: Device, kind: str, page: str) -> None:
        self.moves.append((len(self.moves), kind, page, frozenset(self.seen[device.name])))
        self.seen[device.name].add(len(self.moves) - 1)
        if not device.state:
            self.open_to_both({len(self.moves) - 1})    # nothing but times say what it came after (see "state")

    def word(self) -> str:
        word = f"w{len(self.words)}."
        self.words.add(word)
        return word

    def sync(self, device: Device) -> None:
        news, unseen = self.seen[device.name] - self.account, self.account - self.seen[device.name]
        written = {page for n, kind, page, _s in self.moves if n in unseen and kind == "wrote"}
        self.open_to_both({n for n, kind, page, _s in self.moves if n in news and kind == "gone" and page in written})
        before = {page: row["body"] for page, row in self.case.hub.rows.items()}
        device.sync()
        for page, row in self.case.hub.rows.items():
            if row["body"] != before.get(page):     # other text reached the host
                self.seen[device.name].add(len(self.moves))
                self.moves.append((len(self.moves), "wrote", page, frozenset()))
        self.account |= self.seen[device.name]
        self.seen[device.name] = set(self.account)

    def step(self) -> None:
        pick, device = self.random, self.random.choice(self.devices)
        store = device.store
        live, trash = sorted(device.live()), sorted(device.trash())
        folders = sorted(folder.id for folder in store.list_folders())
        known = sorted({page for _n, kind, page, _s in self.moves if kind != "wrote"})
        move = pick.choices(("new", "edit", "delete", "many", "restore", "detail", "sync", "folder", "into", "drop",
                             "state", "library", "empty", "again"),
                            (5, 8, 5, 1, 5, 3, 14, 1, 3, 1, 1, .4, 1, 2))[0]
        self.trail.append(f"{device.name} {move}")
        if move == "new":
            store.create_note(title="page", body=self.word(), folder_id=pick.choice(folders) if folders and pick.random() < .4 else None)
        elif move == "edit" and live:
            page = pick.choice(live)
            device.write(page, store.get_note(page).body + self.word())
        elif move in ("delete", "many") and live:
            for page in (pick.sample(live, max(1, len(live) * 3 // 4)) if move == "many" else [pick.choice(live)]):
                store.soft_delete_note(page)
                self.note(device, "gone", page)
        elif move == "restore" and trash:
            page = pick.choice(trash)
            store.restore_note(page)
            self.note(device, "back", page)
            if store.account_deletion(page) is None and page in self.case.hub.rows and not any(
                    page in value.get("notes", {}) for value in device.state.values() if isinstance(value, dict)):
                self.open_to_both({len(self.moves) - 1})        # as "again": the account's record is news here
        elif move == "detail" and live:
            if pick.random() < .5:
                store.set_mark("note", pick.choice(live), {"kind": "dot", "hue": pick.choice((20, 220))})
            else:
                store.reorder_note(pick.choice(live), None)
        elif move == "sync":
            self.sync(device)
        elif move == "folder":
            store.create_folder(f"f{len(self.trail)}", parent_id=pick.choice(folders) if folders and pick.random() < .3 else None)
        elif move == "into" and live and folders:
            store.move_note(pick.choice(live), pick.choice([None, *folders]))
        elif move == "drop" and folders:
            for page, _folder, visible in store.trash_folder(pick.choice(folders))["notes"]:
                if visible:
                    self.note(device, "gone", page)
        elif move == "state":
            device.state.clear()
            # Whether an unsent deletion or a later edit elsewhere came first is only told by their times now.
            self.open_to_both(self.seen[device.name] - self.account)
        elif move == "library":
            self.forget(device, [*device.trash().values(), *(note.body for note in store.list_notes()
                                                             if self.case.hub.rows.get(note.id, {}).get("body") != note.body)])
            device.wipe_library()
            self.wiped = True
            # What was not sent went with it.
            self.open_to_both(self.seen[device.name] - self.account)
        elif move == "empty" and trash:
            self.forget(device, device.empty_recently_deleted())
        elif move == "again":
            missing = [page for page in known if page not in live and page not in trash and page in self.case.hub.rows]
            if missing:
                page = pick.choice(missing)
                # Other text under the same id takes the place of what it was.
                self.forget(device, [row["body"] for row in [self.case.hub.rows.get(page)] if row]
                            + [other.trash().get(page, "") for other in self.devices])
                device.make(page, "again", self.word())
                self.note(device, "back", page)
                if store.account_deletion(page) is None:
                    self.open_to_both({len(self.moves) - 1})    # never seen deleted here: Recently Deleted once

    def open_to_both(self, moves: set[int]) -> None:
        self.moves = [(n, "either" if n in moves else kind, page, seen) for n, kind, page, seen in self.moves]

    def forget(self, device: Device, bodies) -> None:
        for body in bodies:
            self.let_go |= {word + "." for word in body.split(".") if word}

    def check(self, steps: int) -> None:
        for _ in range(steps):
            self.step()
        for _ in range(4):
            for device in self.devices:
                self.sync(device)
        case, story = self.case, " / ".join(self.trail)
        pages = [{note.id: (note.title, note.body, note.folder_id) for note in device.store.list_notes()} for device in self.devices]
        for other in pages[1:]:
            case.assertEqual(pages[0], other, story)
        case.assertEqual(set(pages[0]), case.hub.live(), story)
        shapes = [{(f.id, f.name, device.store.folder_parents().get(f.id)) for f in device.store.list_folders()} for device in self.devices]
        for other in shapes[1:]:
            case.assertEqual(shapes[0], other, story)
        moves = [entry for entry in self.moves if entry[1] != "wrote"]
        for page in {page for _n, _k, page, _s in moves}:
            mine = [entry for entry in moves if entry[2] == page]
            last = [entry for entry in mine if not any(entry[0] in other[3] for other in mine)]
            if all(kind == "gone" for _n, kind, _p, _s in last):
                case.assertNotIn(page, pages[0], f"{page} deleted, and live again: {story}")
            elif not self.wiped and all(kind == "back" for _n, kind, _p, _s in last):
                case.assertIn(page, pages[0], f"{page} brought back, and gone: {story}")
        kept = "".join(note.body for device in self.devices for deleted in (False, True)
                       for note in device.store.list_notes(deleted=deleted))
        kept = {word + "." for word in kept.split(".")}
        case.assertEqual(self.words - self.let_go - kept, set(), f"text gone everywhere: {story}")


@unittest.skipIf(REAL, "looks into the host")
class RandomHistories(unittest.TestCase):
    def test_random_histories(self) -> None:
        for seed in range(FIRST_SEED, FIRST_SEED + HISTORIES):
            with self.subTest(seed=seed):
                case, ids = Case(), random.Random(f"ids {seed}")
                case.hub_options = {"refuses": seed % 2 == 1}
                case.setUp()
                try:
                    with mock.patch("uuid.uuid4", lambda: uuid.UUID(int=ids.getrandbits(128), version=4)):
                        History(case, seed).check(30)
                finally:
                    case.doCleanups()


if __name__ == "__main__":
    unittest.main()
