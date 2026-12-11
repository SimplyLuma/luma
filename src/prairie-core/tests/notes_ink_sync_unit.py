#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Handwriting and recordings through Notes sync, against an in-memory host (no network).

The two-device round trip against the Hub's own code is notes_ink_sync_hub_roundtrip.py.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from connect_notes_unit import FakeHost
from luma_appkit.ink import InkLayer, StrokeBuilder
from prairie_apps.connect_notes import NotesDeltaSync, detail_blobs, note_etag
from prairie_apps.connect_sync import HubResponseError
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_ink import ink_run, merge_ink_runs, read_layer, write_run

OGG = b"OggS" + bytes([0, 2]) + bytes(20) + bytes([1, 19]) + b"OpusHead" + bytes(11)


def stroke(x: float):
    builder = StrokeBuilder("pen", "ink", 2.0)
    for step in range(5):
        builder.add(x + step * 3, 10 + step, 0.5, 0.0, step * 16)
    return builder.finish()


class MediaHost(FakeHost):
    """FakeHost that keeps ink and recordings, answers downloads, and can refuse one kind (an older host)."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse_types: set[str] = set()
        self.types: dict[str, str] = {}

    def put_bytes(self, url, data, content_type, *, token=""):
        self.requests.append(("PUT", url))
        sha = url.rsplit("/", 1)[1]
        assert hashlib.sha256(data).hexdigest() == sha
        if content_type in self.refuse_types:
            raise HubResponseError(415, "Unsupported Media Type")
        self.blobs[sha], self.types[sha] = data, content_type
        return {"stored": True}

    def post_json(self, url, payload, *, token=""):
        # Like the live Hub: notes belong to the account, any of its devices may write any of them.
        for item in payload["upserts"] + payload["deletes"]:
            if item["id"] in self.notes:
                self.notes[item["id"]]["device"] = payload["device_id"]
        before = {key: note.get("meta") for key, note in self.notes.items()}
        reply = super().post_json(url, payload, token=token)
        if any(self.notes[key].get("meta") != before.get(key) for key in self.notes):
            self.revision += 1   # the Hub's revision moves with a page's details too
        return reply

    def download(self, url, destination, *, token=""):
        self.requests.append(("GET", url))
        sha = url.rsplit("/", 1)[1]
        if sha not in self.blobs:
            raise HubResponseError(404, "Not Found")
        Path(destination).write_bytes(self.blobs[sha])


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="notes-ink-sync-"))
        self.host = MediaHost()
        self.now = 1_000_000.0
        self.devices = {}

    def device(self, name: str):
        if name not in self.devices:
            store = NotesStore(self.root / name / "notes.sqlite3")
            self.addCleanup(store.close)
            self.devices[name] = (store, {}, self.root / name / "attachments")
        return self.devices[name]

    def sync(self, name: str) -> str:
        store, state, attachments = self.device(name)
        delta = NotesDeltaSync(address="https://host.example", token="t", device_id=name, http=self.host,
                               state=state, scope=f"https://host.example|{name}",
                               store_path=self.root / name / "notes.sqlite3", observed_at=1,
                               clock=lambda: self.now, attachments=attachments)
        self.assertTrue(delta.supported())
        return delta.run()

    def page(self, name: str, *, recording: bool = True, ink: bool = True):
        store, _state, attachments = self.device(name)
        runs = []
        body = "Notes\n"
        if recording:
            files = attachments.parent / "files"
            files.mkdir(parents=True, exist_ok=True)
            sha = hashlib.sha256(OGG).hexdigest()
            (files / f"{sha}.ogg").write_bytes(OGG)
            body = "Notes\n￼\n"
            runs.append({"start": 6, "end": 7, "style": "file", "src": f"{sha}.ogg", "name": "Recording.ogg",
                         "size": len(OGG), "kind": "recording", "seconds": 1.0, "peaks": ""})
        if ink:
            layer = InkLayer(width=600.0, device=name)
            layer.add(stroke(10))
            runs.append(write_run(layer, attachments))
        note = store.create_note(title="Page")
        store.update_note(note.id, title="Page", body=body, runs=tuple(runs))
        return note


class MediaSyncTests(Base):
    def test_ink_and_recordings_go_up_named_only_by_the_details(self) -> None:
        note = self.page("a")
        self.sync("a")
        item = self.host.notes[note.id]
        self.assertEqual(item["attachments"], [])
        self.assertEqual(item["etag"], note_etag("Page", "Notes\n￼\n", None, False, []))
        kinds = detail_blobs(item["meta"]["runs"])
        self.assertEqual(sorted(kinds.values()), ["ink", "ogg"])
        self.assertEqual({self.host.types[sha] for sha in kinds}, {"application/vnd.luma.ink+gzip", "audio/ogg"})

    def test_a_recording_the_host_lacks_never_holds_the_page_back(self) -> None:
        note = self.page("a")
        self.sync("a")
        ogg = next(sha for sha, kind in detail_blobs(self.host.notes[note.id]["meta"]["runs"]).items() if kind == "ogg")
        del self.host.blobs[ogg]
        self.assertIn("received 1", self.sync("b"))
        store, state, attachments = self.device("b")
        taken = store.get_note(note.id)
        self.assertEqual(taken.runs, self.device("a")[0].get_note(note.id).runs, "details and ink taken")
        self.assertIsNotNone(read_layer(ink_run(taken.runs), attachments))
        self.assertIn(ogg, state[next(k for k in state if k.endswith("notes-delta"))]["absent"])
        self.host.blobs[ogg] = OGG
        self.now += 3600
        self.sync("b")
        self.assertTrue((attachments.parent / "files" / f"{ogg}.ogg").is_file(), "fetched on a later pass")

    def test_an_older_host_refusing_a_kind_keeps_text_syncing_and_asks_again_a_day_later(self) -> None:
        self.host.refuse_types = {"audio/ogg"}
        note = self.page("a")
        self.assertIn("sent 1", self.sync("a"))
        puts = lambda: sum(1 for method, url in self.host.requests if method == "PUT")
        first = puts()
        self.now += 600
        self.sync("a")
        self.assertEqual(puts(), first, "not retried within the day")
        self.host.refuse_types = set()
        self.now += 24 * 3600
        self.sync("a")
        self.assertIn(hashlib.sha256(OGG).hexdigest(), self.host.blobs)
        self.assertIn(note.id, self.host.notes)

    def test_ink_written_on_two_devices_converges_without_copies(self) -> None:
        note = self.page("a", recording=False)
        self.sync("a")
        self.sync("b")
        for name, x in (("a", 40), ("b", 80)):
            store, _state, attachments = self.device(name)
            current = store.get_note(note.id)
            layer = read_layer(ink_run(current.runs), attachments)
            layer.add(stroke(x))
            store.update_note(note.id, title=current.title, body=current.body,
                              runs=tuple(r for r in current.runs if r["style"] != "ink") + (write_run(layer, attachments),))
        for name in ("a", "b", "a", "b"):
            self.now += 1
            self.sync(name)
        runs = [ink_run(self.device(name)[0].get_note(note.id).runs) for name in ("a", "b")]
        self.assertEqual(runs[0], runs[1])
        self.assertEqual(len(read_layer(runs[0], self.device("a")[2]).items), 3)
        self.assertEqual([n.title for n in self.device("b")[0].list_notes()], ["Page"])


class MergeOrderTests(unittest.TestCase):
    def test_merge_writes_the_same_bytes_whichever_side_merges(self) -> None:
        a, b = InkLayer(width=600.0, device="a"), InkLayer(width=420.0, device="b")
        a.add(stroke(1), "10.a")
        b.add(stroke(2), "11.b")
        shared = stroke(3)
        a.add(shared, "12.a")
        b.items[shared.id] = a.items[shared.id]
        a.erase([shared.id], "20.a")
        b.erase([shared.id], "20.b")
        a.set_matrix(shared.id, (1, 0, 0, 1, 5, 5), "30.a")
        b.set_matrix(shared.id, (1, 0, 0, 1, 9, 9), "30.a")
        b.set_view(layout="pages", stamp="15.b")
        self.assertEqual(a.merge(b).to_blob(), b.merge(a).to_blob())
        self.assertEqual(a.merge(b).id, min(a.id, b.id))
        self.assertEqual(a.merge(b).layout, "pages")

    def test_merged_runs_name_the_same_blob_on_both_devices(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="notes-ink-order-"))
        a, b = InkLayer(width=600.0, device="a"), InkLayer(width=600.0, device="b")
        a.add(stroke(1))
        b.add(stroke(2))
        mine, theirs = (write_run(a, folder),), (write_run(b, folder),)
        self.assertEqual(merge_ink_runs(mine, theirs, folder), merge_ink_runs(theirs, mine, folder))


class LiveInkTests(unittest.TestCase):
    def test_another_devices_ink_in_the_live_document_reaches_the_open_page_once(self) -> None:
        try:
            from prairie_apps import notes_live
        except (ImportError, ValueError) as error:
            self.skipTest(f"no GTK here: {error}")
        calls = []
        run = {"start": 0, "end": 0, "style": "ink", "src": "a" * 64 + ".ink", "id": "l1"}
        page = object.__new__(notes_live.LivePage)
        page.remote_ink = None
        page.note_id, page.closed = "p1", False
        page.window = type("W", (), {"live_ink": lambda _self, value: calls.append(value),
                                     "current": type("N", (), {"id": "p1"})(), "_page_note_id": "p1"})()
        page.doc = type("D", (), {"ink": lambda _self: run})()
        event = lambda origin: type("E", (), {"transaction": type("T", (), {"origin": origin})()})()
        page._meta_event(event(notes_live.LOCAL))
        page._meta_event(event("remote"))
        page._meta_event(event("remote"))
        self.assertEqual(calls, [run])


class StandaloneTests(unittest.TestCase):
    def test_the_standalone_app_reads_a_page_whose_recording_is_named_only_by_its_details(self) -> None:
        from prairie_apps.notes_library_sync import NotesLibrarySync
        sha = hashlib.sha256(OGG).hexdigest()
        body = "Notes\n￼\n"
        meta = {"version": 1, "mark": None, "order": 0, "parent": None, "runs": [
            {"start": 6, "end": 7, "style": "file", "src": f"{sha}.ogg", "name": "Recording.ogg",
             "size": len(OGG), "kind": "recording", "seconds": 1.0, "peaks": ""}]}
        item = {"id": "n1", "title": "Page", "body": body, "folder_id": None, "favorite": False,
                "created_at": "a", "modified_at": "a", "attachments": [], "meta": meta, "meta_etag": "0" * 64,
                "etag": note_etag("Page", body, None, False, [])}
        self.assertEqual(NotesLibrarySync._validate_remote(None, item)["attachments"], [])
        item_listed = dict(item, attachments=[sha], etag=note_etag("Page", body, None, False, [sha]))
        self.assertEqual(NotesLibrarySync._validate_remote(None, item_listed)["attachments"], [sha])


if __name__ == "__main__":
    unittest.main()
