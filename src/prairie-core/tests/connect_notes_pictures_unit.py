#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A page restored after the sync host let its pictures go gets them back from the device that has them.

The host removes the files of a deleted page 30 days after it was deleted. A device that restores the page
later still has them: the host names them as missing, the device sends them again, another device gets them.

Runs against a small host here. With LUMA_HUB_TREE (a Hub source tree) and LUMA_HUB_SERVER (its tests'
notes-30-days-hub.mjs) the same cases run against the Hub's own routes on a free local port. All content is
made up.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from connect_notes_deletions_unit import Hub
from prairie_apps import connect_notes
from prairie_apps.connect_notes import OBJECT, NotesDeltaSync
from prairie_apps.connect_sync import HubClient, HubResponseError
from prairie_apps.notes_attachments import picture_path
from prairie_apps.notes_backend import NotesStore

TREE, SERVER = os.environ.get("LUMA_HUB_TREE", ""), os.environ.get("LUMA_HUB_SERVER", "")
PICTURE = b"\x89PNG\r\n\x1a\n" + b"a made-up picture " * 9
INK = b"\x1f\x8b" + b"made-up handwriting " * 9
RECORDING = (b"OggS\x00\x02" + bytes(20) + b"\x01\x13" + b"OpusHead\x01\x01" + bytes(9) + b"made-up sound " * 9)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PictureHub(Hub):
    """The same host, holding files too, as store.mjs and note-blobs.mjs do."""
    address, names = "https://hub.example", (("a", "a"), ("b", "b"))

    def __init__(self) -> None:
        super().__init__(refuses=True)
        self.files: dict[str, bytes] = {}
        self.put: list[str] = []

    def get_json(self, url: str, *, token: str = "", timeout=None) -> dict:
        reply = super().get_json(url, token=token, timeout=timeout)
        return {**reply, "notes_blobs": 1, "notes_meta": 1} if url.endswith("/capabilities") else reply

    def post_json(self, url: str, payload: dict, *, token: str = "") -> dict:
        reply = super().post_json(url, payload, token=token)
        if "accepted" in reply:
            taken = {item["id"] for item in reply["accepted"]}
            reply["missing_blobs"] = sorted({name for item in payload["upserts"] if item["id"] in taken
                                             for name in named(item) if name not in self.files})
        return reply

    def put_bytes(self, url: str, data: bytes, content_type: str, *, token: str = "") -> dict:
        assert sha(data) == url.rsplit("/", 1)[1]
        self.files[sha(data)] = data
        self.put.append(sha(data))
        return {"stored": True}

    def exists(self, url: str, *, token: str = "") -> bool:
        return url.rsplit("/", 1)[1] in self.files

    def download(self, url: str, destination: Path, *, token: str = "") -> None:
        data = self.files.get(url.rsplit("/", 1)[1])
        if data is None:
            raise HubResponseError(404, "This image is not held for your account.")
        Path(destination).write_bytes(data)

    def days(self, count: int) -> None:
        used = {name for row in self.rows.values() if not row["deleted"] for name in named(row)}
        if count >= 30:
            self.files = {name: data for name, data in self.files.items() if name in used}

    def close(self) -> None:
        pass


class RealHub(HubClient):
    """The Hub's own code, through the client the apps ship with."""

    def __init__(self) -> None:
        super().__init__(timeout=20)
        self.process = subprocess.Popen(["node", SERVER], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, env={**os.environ, "HUB_TREE": TREE})
        info = json.loads(next(line for line in self.process.stdout if line.startswith("{")))
        self.address = f"http://127.0.0.1:{info['port']}"
        self.names = tuple(zip(info["tokens"], info["devices"]))
        self.put: list[str] = []

    def put_bytes(self, url: str, data: bytes, content_type: str, *, token: str = "") -> dict:
        self.put.append(sha(data))
        return super().put_bytes(url, data, content_type, token=token)

    def days(self, count: int) -> None:
        request = urllib.request.Request(self.address + "/days", data=json.dumps({"days": count}).encode(), method="POST")
        urllib.request.urlopen(request).close()

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(20)
        self.process.stdout.close()


def named(item: dict) -> set[str]:
    runs = (item.get("meta") or {}).get("runs") or []
    return {*item["attachments"], *(run["src"].split(".")[0] for run in runs if "src" in run)}


class Device:
    def __init__(self, root: Path, name: str, hub, token: str, device_id: str) -> None:
        self.hub, self.token, self.device_id, self.state, self.now = hub, token, device_id, {}, 1_790_000_000.0
        self.path = root / name / "notes.sqlite3"
        self.attachments, self.files = self.path.parent / "attachments", self.path.parent / "files"
        self.store = NotesStore(self.path)

    def sync(self) -> None:
        self.now += 60
        delta = NotesDeltaSync(address=self.hub.address, token=self.token, device_id=self.device_id, http=self.hub,
                               state=self.state, scope="test", store_path=self.path, observed_at=int(self.now),
                               clock=lambda: self.now, attachments=self.attachments)
        with redirect_stderr(io.StringIO()):
            assert delta.supported()
            delta.run()
        self.state = json.loads(json.dumps(self.state))

    def page(self):
        (note,) = self.store.list_notes()
        return note

    def has(self) -> dict[str, bool]:
        """Which of the page's files are here."""
        return {"picture": picture_path(f"{sha(PICTURE)}.png", self.attachments).exists(),
                "ink": (self.attachments / f"{sha(INK)}.ink").exists(),
                "recording": (self.files / f"{sha(RECORDING)}.ogg").exists()}


NOTHING, ALL = dict.fromkeys(("picture", "ink", "recording"), False), dict.fromkeys(("picture", "ink", "recording"), True)
BODY = f"Before {OBJECT} after {OBJECT}"
RUNS = ({"start": 7, "end": 8, "style": "image", "src": f"{sha(PICTURE)}.png"},
        {"start": 15, "end": 16, "style": "file", "src": f"{sha(RECORDING)}.ogg", "name": "Recording.ogg",
         "size": len(RECORDING), "kind": "recording", "seconds": 1.0, "peaks": ""})


class RestoreWithoutPictures(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="notes-restore-"))
        self.addCleanup(__import__("shutil").rmtree, self.root, True)
        patch = mock.patch.dict(os.environ, {"HOME": str(self.root), "XDG_DATA_HOME": str(self.root / "xdg")})
        patch.start()
        self.addCleanup(patch.stop)
        self.hub = RealHub() if TREE else PictureHub()
        self.addCleanup(self.hub.close)
        self.a, self.b = (Device(self.root, name, self.hub, *known) for name, known in zip("ab", self.hub.names))
        for device in (self.a, self.b):
            self.addCleanup(device.store.close)

    def write(self, runs=RUNS[:1], body=BODY.rsplit(" ", 1)[0]) -> str:
        for folder, name, data in ((self.a.attachments, f"{sha(PICTURE)}.png", PICTURE),
                                   (self.a.attachments, f"{sha(INK)}.ink", INK),
                                   (self.a.files, f"{sha(RECORDING)}.ogg", RECORDING)):
            if any(run.get("src") == name for run in runs):
                folder.mkdir(parents=True, exist_ok=True)
                (folder / name).write_bytes(data)
        note = self.a.store.create_note(title="Page", body=body)
        self.a.store.update_note(note.id, title="Page", body=body, runs=tuple(runs))
        self.a.sync()
        return note.id

    def held(self, data: bytes) -> bool:
        return self.hub.exists(f"{self.hub.address}/api/hub/sync/notes/blobs/{sha(data)}", token=self.a.token)

    def gone_from_the_host(self, note_id: str) -> None:
        self.a.store.soft_delete_note(note_id)
        self.a.sync()
        self.hub.days(31)
        self.assertFalse(self.held(PICTURE))
        self.assertTrue(self.a.has()["picture"], "the device that deleted it keeps the file")
        self.hub.put.clear()

    def restored_without_the_picture(self, note_id: str) -> None:
        """The page is back on the host and the other device; the picture did not reach the host yet."""
        self.gone_from_the_host(note_id)
        self.b.sync()
        self.assertFalse(self.b.store.list_notes())
        self.a.store.restore_note(note_id)
        with mock.patch.object(NotesDeltaSync, "_upload_pending", return_value=0):
            self.a.sync()
        self.assertFalse(self.held(PICTURE))
        self.b.sync()

    def test_restored_where_the_picture_still_is(self) -> None:
        note_id = self.write()
        self.b.sync()
        self.assertTrue(self.b.has()["picture"])
        self.gone_from_the_host(note_id)
        self.b.sync()
        self.assertFalse(self.b.store.list_notes())
        self.a.store.restore_note(note_id)
        self.a.sync()
        self.assertEqual(self.hub.put, [sha(PICTURE)], "sent once, in the pass that restored the page")
        self.assertTrue(self.held(PICTURE))
        self.b.sync()
        page = self.b.page()
        self.assertEqual((page.body, [dict(run) for run in page.runs]), (self.a.page().body, [RUNS[0]]))
        self.assertTrue(self.b.has()["picture"])
        self.hub.put.clear()
        for device in (self.a, self.b, self.a, self.b):
            device.sync()
        self.assertEqual(self.hub.put, [], "and then nothing more")

    def test_a_device_that_never_had_it_shows_the_page_without_it_until_it_arrives(self) -> None:
        """What the other device shows meanwhile: the whole text, with the picture still in its place. Notes
        draws that as an empty box (the style class "missing") until the file is there."""
        note_id = self.write()
        self.restored_without_the_picture(note_id)
        page = self.b.page()
        self.assertEqual((page.body, [dict(run) for run in page.runs]), (BODY.rsplit(" ", 1)[0], [RUNS[0]]))
        self.assertEqual(self.b.has(), NOTHING)
        # An edit there meanwhile keeps the place of the picture, for both.
        self.b.store.update_note(note_id, title="Page", body=page.body + "!", runs=page.runs)
        self.b.sync()
        self.a.sync()
        self.assertEqual(self.hub.put, [sha(PICTURE)])
        self.assertEqual((self.a.page().body, self.a.page().runs[0]["src"]), (page.body + "!", RUNS[0]["src"]))
        written = self.b.page().modified_at
        self.b.sync()
        self.assertEqual(self.b.has(), NOTHING, "asked again every few minutes, not at every pass")
        self.b.now += connect_notes.ABSENT_RECHECK_SECONDS
        self.b.sync()
        self.assertTrue(self.b.has()["picture"])
        self.assertEqual((self.b.page().modified_at, self.b.page().runs[0]["src"]), (written, RUNS[0]["src"]))
        self.assertEqual([note.id for note in self.a.store.list_notes()], [note_id], "no second copy")

    def test_formatting_is_there_with_or_without_the_picture(self) -> None:
        runs = ({"start": 0, "end": 6, "style": "bold"}, {**RUNS[0], "width": 240})
        note_id = self.write(runs)
        self.restored_without_the_picture(note_id)
        self.assertEqual([dict(run) for run in self.b.page().runs], list(runs), "at once, the picture in its place")
        self.assertFalse(self.b.has()["picture"])
        self.b.store.update_note(note_id, title="Page", body=self.b.page().body + "!", runs=self.b.page().runs)
        self.b.sync()
        self.a.sync()
        self.b.now += connect_notes.ABSENT_RECHECK_SECONDS
        for _ in range(3):
            self.b.sync()
        self.assertTrue(self.b.has()["picture"])
        self.assertEqual([dict(run) for run in self.a.page().runs], list(runs), "an edit there took nothing away")
        self.assertEqual([dict(run) for run in self.b.page().runs], list(runs))

    def test_handwriting_and_recordings_too(self) -> None:
        ink = {"start": 0, "end": 0, "style": "ink", "src": f"{sha(INK)}.ink", "id": "layer"}
        note_id = self.write((ink, *RUNS), BODY)
        self.gone_from_the_host(note_id)
        self.a.store.restore_note(note_id)
        self.a.sync()
        self.assertEqual(sorted(self.hub.put), sorted(map(sha, (PICTURE, INK, RECORDING))))
        self.b.sync()
        self.assertEqual(self.b.has(), ALL)

    def test_no_device_has_it_any_more(self) -> None:
        """The page comes back; nothing is sent for the picture, and nothing is tried forever."""
        note_id = self.write()
        self.gone_from_the_host(note_id)
        (self.a.attachments / f"{sha(PICTURE)}.png").unlink()
        self.a.store.restore_note(note_id)
        for device in (self.a, self.b, self.a, self.b):
            device.sync()
        self.assertEqual((self.hub.put, self.b.page().body), ([], BODY.rsplit(" ", 1)[0]))
        self.assertEqual(self.b.page().runs[0]["src"], RUNS[0]["src"])

    def test_a_page_an_earlier_version_took_without_its_formatting_gets_it(self) -> None:
        runs = ({"start": 0, "end": 6, "style": "bold"}, {**RUNS[0], "width": 240})
        note_id = self.write(runs)
        self.gone_from_the_host(note_id)
        self.a.store.restore_note(note_id)
        self.a.sync()
        with mock.patch.object(NotesDeltaSync, "_usable_details", return_value=None):
            self.b.sync()
        self.assertNotEqual([dict(run) for run in self.b.page().runs], list(runs))
        self.b.now += connect_notes.FULL_PULL_SECONDS
        self.b.sync()
        self.assertEqual([dict(run) for run in self.b.page().runs], list(runs))


class StandaloneApp(unittest.TestCase):
    """The standalone app takes a page only with its pictures: later, but never without its formatting."""

    def test_the_page_waits_for_its_picture_and_comes_whole(self) -> None:
        from notes_library_sync_unit import DeletionTests
        case, files, put = DeletionTests(), {}, []
        case.setUp()
        self.addCleanup(case.tearDown)

        class Blobs:
            MAX_BYTES = 1 << 20

            def transfer(self, method, name, _token, *, data=None, mime=""):
                if method == "PUT":
                    files[name] = data
                    put.append(name)
                elif name not in files:
                    raise HubResponseError(404, "not held")
                return files[name]
        for sync in case.syncs.values():
            sync.blobs = Blobs()
        a, b = case.stores["a"], case.stores["b"]
        runs = ({"start": 0, "end": 6, "style": "bold"}, {**RUNS[0], "width": 240})
        folder = a.path.parent / "attachments"
        folder.mkdir(exist_ok=True)
        (folder / RUNS[0]["src"]).write_bytes(PICTURE)
        page = a.create_note(title="Page", body=BODY.rsplit(" ", 1)[0])
        a.update_note(page.id, title="Page", body=page.body, runs=runs)
        case.round("a")
        a.soft_delete_note(page.id)
        case.round("a")
        a.restore_note(page.id)
        case.round("a")
        files.clear()       # the host let it go, and the app has not sent it again yet
        self.assertEqual(case.syncs["b"].run(), "Notes synced. Some pages are waiting for attachments from another device.")
        self.assertFalse(b.list_notes())
        files[sha(PICTURE)] = PICTURE
        case.round("bab")
        for store in (a, b):
            self.assertEqual([dict(run) for run in store.get_note(page.id).runs], list(runs))


if __name__ == "__main__":
    unittest.main()
