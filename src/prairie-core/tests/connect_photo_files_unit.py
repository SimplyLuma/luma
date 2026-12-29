#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Photos through luma-connect-sync's own Files and Records code over its fake Hub: both ways, deleted for good, the way
from readable to locked, an account without keys, a full one, one taken on, and a Hub that forgets. Needs that source
(LUMA_CONNECT_SYNC_SOURCE, else beside this one)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from connect_photo_library_unit import png  # noqa: E402
from connect_records_fake import RealAccounts, Service, sync_source  # noqa: E402
from prairie_apps import connect_photo_files as cpf, connect_photo_library as cpl, connect_photos  # noqa: E402
from prairie_apps.connect_sync import HubResponseError  # noqa: E402
from prairie_apps.photos_backend import PhotoLibrary  # noqa: E402

SOURCE = sync_source()
if SOURCE is not None and not (SOURCE / "luma_connect_sync/files.py").is_file():
    SOURCE = None


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Files:
    """FilesClient without the bus: the service's own methods, and its errors as the client names them."""

    def __init__(self, device) -> None:
        from connect_records_fake import RealSide
        from luma_connect_sync.files_dbus import FilesMethods

        class Served(FilesMethods):
            _json = staticmethod(json.dumps)
        self.sync = RealSide(device).records.sync
        self.sync.settings = lambda: {"enabled": True}
        self.served, self.calls = Served(), []
        self.served.sync = self.sync
        self.off = ""

    def _call(self, name, *args):
        from luma_connect_sync.account import SyncStateError
        from luma_connect_sync.hub import HubError
        self.calls.append(name)
        self.served.files.fetched.clear()
        if self.off:
            raise cpl.ZoneUnavailable(self.off)
        try:
            return json.loads(getattr(self.served, f"m_{name}")(":1", *args))
        except (SyncStateError, HubError) as error:
            raise cpf.FileError("".join(part.capitalize() for part in (error.code or "hub").split("_")), str(error)) from None

    def status(self, zone): return self._call("FilesState", zone)
    def list(self, zone, known): return self._call("FilesList", zone, known)
    def store(self, zone, file): return self._call("FilesStore", zone, json.dumps(file))
    def load(self, zone, name, path): return self._call("FilesLoad", zone, name, path)
    def drop(self, zone, shas, asked): return self._call("FilesDrop", zone, shas, asked)
    def move(self, zone, what): return self._call("FilesMove", zone, json.dumps(what))
    def look_after(self, zone): return self._call("FilesLookAfter", zone)


class OldRoutes:
    """The Hub's readable photo routes, on the same account as its fake Sync."""

    def __init__(self, hub: dict) -> None:
        self.hub, self.sent = hub, []
        hub.setdefault("photos", {})
        hub.setdefault("photo_state", {"state": "open", "ready": set(), "old": set(), "offered": True})

    def _open(self):
        if self.hub["photo_state"]["state"] != "open":
            raise HubResponseError(409, "Conflict", "Update Luma to sync photos.", 0, "photos_sealed")

    def get_json(self, url, token=None, **_kw):
        if url.endswith("/api/sync/v1/photos/state"):
            state = self.hub["photo_state"]
            return {"state": state["state"], "offered": state["state"] != "open" or state["offered"], "readable": {"count": len(self.hub["photos"])}}
        self._open()
        return {"items": [{"sha256": name, **{k: row[k] for k in ("name", "size", "mime", "taken_at")}} for name, row in self.hub["photos"].items() if row["bytes"] and not row["hidden"]]}

    def post_json(self, _url, data, token=None):
        self._open()
        for item in data["items"]:
            self.hub["photos"].setdefault(item["sha256"], {**{k: item[k] for k in ("name", "size", "mime", "taken_at")}, "hidden": False, "bytes": b""})
        return {"missing": [name for name, row in self.hub["photos"].items() if not row["bytes"]]}

    def put_file(self, url, path, _size, token=None):
        self._open()
        self.hub["photos"][url.rsplit("/", 1)[1]]["bytes"] = Path(path).read_bytes()
        self.sent.append(url.rsplit("/", 1)[1])

    def download(self, url, target, token=None):
        self._open()
        target.write_bytes(self.hub["photos"][url.rsplit("/", 1)[1]]["bytes"])


class Device:
    def __init__(self, test, name, seeds=()):
        self.test, self.name = test, name
        self.home = test.root / name
        self.pictures = self.home / "Photos"
        self.pictures.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "XDG_DATA_HOME": str(self.home / ".local/share"), "XDG_PICTURES_DIR": str(self.pictures),
                    "XDG_CONFIG_HOME": str(self.home / ".config")}
        for seed in seeds:
            (self.pictures / f"photo-{seed}.png").write_bytes(png(seed))
        side = test.account.connect(name)
        self.device = side.device
        self.id = self.device.hub.device
        self.files = Files(self.device)
        service = Service(None, name)
        service.sign_in(test.account, signal=False)
        self.zone = cpl.Zone(self.env, client=service.client())
        self.state, self.scope = {}, f"hub|{self.id}"
        self.catalog = PhotoLibrary(cpl.catalog_path(self.env))
        self.source = self.catalog.add_source(self.pictures)

    def sync(self, **more):
        self.catalog.scan_source(self.source.id)
        said = cpf.sync(address="http://hub", token="t", device_id=self.id, http=self.test.http, state=self.state, scope=self.scope,
                        environment=self.env, remote_changed=True, files=self.files, zone=self.zone, **more)
        self.catalog.scan_source(self.source.id)
        return said

    def here(self) -> set[str]:
        return {sha(path.read_bytes()) for path in connect_photos._walk(self.pictures)}

    def trash(self, *seeds) -> None:
        db = sqlite3.connect(self.catalog.database)
        rows = db.execute("SELECT c.id,a.display_name FROM copies c JOIN assets a ON a.id=c.asset_id WHERE c.trashed=0").fetchall()
        db.close()
        names = {f"photo-{seed}.png" for seed in seeds}
        for copy_id, name in rows:
            if name in names:
                self.catalog.trash_copy(copy_id, Path(self.env["XDG_DATA_HOME"]))

    def shown(self) -> dict:
        return self.state[f"{self.scope}|photos-shown"]


@unittest.skipIf(SOURCE is None, "luma-connect-sync with Files isn't here")
class PhotoFiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.hub_ = RealAccounts(self.root)
        self.account = self.hub_.account("anna")
        # What the hub's libraries.json knows isn't about this.
        for name in ("withhold",):
            patch = mock.patch(f"prairie_apps.connect_adopt.{name}", return_value=(set(), set()))
            patch.start()
            self.addCleanup(patch.stop)
        self.a = self.b = None

    def tearDown(self):
        self.hub_.close()
        shutil.rmtree(self.root)

    def begin(self, a=(), b=(), readable=(), offered=True):
        self.account.connect("first")
        self.http = OldRoutes(self.hub_.fake.accounts[self.account.name])
        self.http.hub["photo_state"]["offered"] = offered
        for seed in readable:
            data = png(seed)
            self.http.hub["photos"][sha(data)] = {"name": f"photo-{seed}.png", "size": len(data), "mime": "image/png",
                                                  "taken_at": "2026-07-01T10:00:00+00:00", "hidden": False, "bytes": data}
        self.a, self.b = Device(self, "desk", a), Device(self, "phone", b)

    def rounds(self, count=3):
        for _ in range(count):
            self.a.sync()
            Files(self.account.devices[0]).served.files.answer_joins()      # its service does this by itself
            self.b.sync()

    def test_a_new_account_sends_nothing_readable(self):
        self.begin(range(3), range(3, 5))
        self.rounds()
        want = {sha(png(seed)) for seed in range(5)}
        self.assertEqual((self.a.here(), self.b.here()), (want, want))
        self.assertEqual(self.http.hub["photos"], {})
        self.assertEqual(self.http.sent, [])
        kept = repr(self.http.hub["zones"])
        for word in ("photo-1", "image/png", *want):
            self.assertNotIn(word, kept)
        self.assertEqual(cpf.notice(self.a.shown(), "computer"), {})

    def test_nothing_changes_until_the_hub_offers_it_then_everything_moves(self):
        self.begin(range(3), readable=(7, 8), offered=False)
        self.rounds()
        self.assertEqual(self.a.here(), {sha(png(seed)) for seed in (0, 1, 2, 7, 8)}, "as ever")
        self.assertEqual(len(self.http.sent), 3)
        self.assertFalse(self.a.state.get(f"{self.a.scope}|photos-closed"))
        self.assertFalse(cpf.all_locked(self.a.state, self.a.scope))
        self.http.hub["photo_state"]["offered"] = True
        self.rounds()
        self.assertTrue(cpf.all_locked(self.a.state, self.a.scope) and cpf.all_locked(self.b.state, self.b.scope))
        self.assertFalse(cpf.all_locked({f"{self.a.scope}|photos-closed": True, f"{self.a.scope}|photos-shown": {"to_send": 3}}, self.a.scope),
                         "being moved: readable ones are still there")
        self.assertEqual((self.http.hub["photos"], self.http.hub["photo_state"]["state"]), ({}, "sealed"))
        self.assertTrue(self.a.state[f"{self.a.scope}|photos-closed"] and self.b.state[f"{self.b.scope}|photos-closed"])
        self.assertEqual(self.a.here(), self.b.here())
        self.assertEqual(len(self.a.here()), 5)
        late = Device(self, "tablet")
        late.sync(), late.sync()
        self.assertEqual(late.here(), self.a.here())
        # Whatever the Hub says from now on, nothing readable leaves.
        self.http.hub["photo_state"].update(state="open", offered=False)
        (self.a.pictures / "photo-20.png").write_bytes(png(20))
        self.http.sent.clear()
        self.rounds()
        self.assertEqual(self.http.sent, [])
        self.assertIn(sha(png(20)), self.b.here())

    def albums(self, device) -> dict[str, set[str]]:
        db = sqlite3.connect(device.catalog.database)
        rows = db.execute("SELECT b.name,a.display_name FROM album_assets l JOIN albums b ON b.id=l.album_id JOIN assets a ON a.id=l.asset_id").fetchall()
        names = {name: set() for (name,) in db.execute("SELECT name FROM albums")}
        db.close()
        for album, name in rows:
            names[album].add(name)
        return names

    def test_what_no_device_has_comes_into_an_album(self):
        with mock.patch.object(cpf, "no_time_for_more", return_value="power"):
            self.begin(range(3), readable=(7, 8, 9))
            for seed in (7, 8):
                self.http.hub["photos"][sha(png(seed))]["hidden"] = True
            self.rounds(4)
            self.assertEqual((self.http.hub["photos"], self.http.hub["photo_state"]["state"]), ({}, "sealed"), "nothing readable waits for it")
            self.assertEqual(self.a.here(), {sha(png(seed)) for seed in (0, 1, 2, 9)})
            self.assertEqual(cpf.notice(self.a.shown(), "computer"),
                             {"text": "2 older photos from your Luma account will come here when this computer is plugged in."})
        with mock.patch.object(cpf, "no_time_for_more", return_value=""):
            with mock.patch.object(cpf, "KEEP_FREE_EARLIER", 1 << 60):
                self.a.sync()
                self.assertIn("has more room", cpf.notice(self.a.shown(), "computer")["text"])
                self.assertFalse(cpf.goes_on(self.a.state, self.a.scope))
            self.rounds(3)
            for device in (self.a, self.b):
                self.assertEqual(device.here(), {sha(png(seed)) for seed in (0, 1, 2, 7, 8, 9)})
                self.assertEqual(self.albums(device), {cpf.EARLIER_NAME: {"photo-7.png", "photo-8.png"}})
                self.assertEqual(cpf.notice(device.shown(), "computer"), {"text": "2 photos that were only on Luma are in your library now."})
            for device in (self.a, self.b):
                device.state[f"{device.scope}|photos-earlier"]["at"] -= 4 * 86400
            self.rounds()
            self.assertEqual(cpf.notice(self.a.shown(), "computer"), {})
            # Who doesn't want them deletes them like any others, and nothing puts one back into the album.
            self.a.trash(7)
            db = sqlite3.connect(self.a.catalog.database)
            db.execute("DELETE FROM album_assets")
            db.commit(), db.close()
            self.rounds(4)
            self.assertEqual(self.albums(self.b), {cpf.EARLIER_NAME: set()})
            self.assertNotIn(sha(png(7)), self.b.here() | self.a.here())

    def test_power(self):
        supplies = self.root / "power"
        for name, facts in {"BAT0": {"type": "Battery"}, "AC": {"type": "Mains", "online": "0"}, "mouse": {"type": "Battery", "scope": "Device"}}.items():
            (supplies / name).mkdir(parents=True)
            for fact, value in facts.items():
                (supplies / name / fact).write_text(value + "\n")
        self.assertEqual(cpf.no_time_for_more(supplies), "power")
        (supplies / "AC/online").write_text("1\n")
        self.assertNotEqual(cpf.no_time_for_more(supplies), "power")
        shutil.rmtree(supplies / "BAT0"), (supplies / "AC/online").write_text("0\n")
        self.assertNotEqual(cpf.no_time_for_more(supplies), "power")

    def test_waits_for_an_older_device_and_says_so(self):
        self.begin(range(2), readable=(7,))
        self.http.hub["photo_state"]["old"] = {"Kitchen"}
        self.a.sync()
        self.assertEqual(cpf.notice(self.a.shown(), "computer"),
                         {"text": "Your photos lock once Kitchen has updated Luma.", "act": {"id": "now", "label": "Lock Now"}})
        self.a.state[f"{self.a.scope}|photos-now"] = True
        self.a.sync(), self.a.sync()
        self.assertEqual(self.http.hub["photo_state"]["state"], "sealed")

    def test_waits_for_the_recovery_key(self):
        self.begin(range(2), readable=(7,))
        local = self.a.files.sync.engine.local
        local.put("recovery_later", True)
        self.a.sync(), self.a.sync()
        self.assertEqual((len(self.http.hub["photos"]), self.http.hub["photo_state"]["state"]), (3, "open"), "as before")
        self.assertEqual(cpf.notice(self.a.shown(), "computer")["act"]["id"], "key")
        local.put("recovery_saved_at", 1)
        self.a.sync(), self.a.sync()
        self.assertEqual(self.http.hub["photo_state"]["state"], "sealed")
        self.assertEqual(cpf.notice(self.a.shown(), "computer"), {})

    def test_deleted_restored_emptied(self):
        self.begin(range(4))
        self.rounds(2)
        self.a.trash(1, 2)
        self.rounds(2)
        self.assertNotIn(sha(png(1)), self.b.here())
        listed = lambda: {row["sha256"] for row in self.a.files.list(cpf.ZONE, -1)["items"]}  # noqa: E731
        self.assertIn(sha(png(1)), listed(), "in Recently Deleted: still in the account")
        self.a.catalog.empty_trash()
        self.a.sync()
        self.assertEqual(listed(), {sha(png(0)), sha(png(3))}, "gone from the account at once")
        self.rounds(2)
        self.assertEqual(list((Path(self.b.env["XDG_DATA_HOME"]) / "Trash/files").iterdir()), [], "and from the other device")
        self.assertEqual(self.b.here(), {sha(png(0)), sha(png(3))})
        (self.b.pictures / "again.png").write_bytes(png(1))         # added again: it is a photo like any other
        self.rounds(3)
        self.assertIn(sha(png(1)), self.a.here())
        self.assertTrue((self.b.pictures / "again.png").exists())

    def test_deleted_elsewhere_lies_where_photos_in_its_sandbox_can_restore_it(self):
        self.begin(range(3))
        self.rounds(2)
        own = self.b.home / ".var/app/org.projectluma.Photos/data"
        own.mkdir(parents=True)
        self.a.trash(1)
        self.rounds(2)
        self.assertEqual(len(list((own / "Trash/files").iterdir())), 1)
        (copy,) = self.b.catalog.trashed_copy_ids()
        self.b.catalog.restore_copy(copy)
        self.b.sync(), self.a.sync()
        self.assertIn(sha(png(1)), self.a.here())
        self.assertIn(sha(png(1)), self.b.here())

    def test_deleted_and_emptied_before_any_pass_saw_it(self):
        self.begin(range(5))
        self.rounds(2)
        listed = lambda: {row["sha256"] for row in self.a.files.list(cpf.ZONE, -1)["items"]}  # noqa: E731
        self.a.trash(1)
        self.a.catalog.empty_trash()
        self.a.sync()
        self.assertEqual(listed(), {sha(png(seed)) for seed in (0, 2, 3, 4)})
        self.rounds(2)
        self.assertEqual(self.b.here(), {sha(png(seed)) for seed in (0, 2, 3, 4)}, "gone from the other device")
        # The same photo again is a new one, and stays although its file is out of reach for a while.
        (self.a.pictures / "again.png").write_bytes(png(1))
        self.rounds(2)
        self.assertIn(sha(png(1)), self.b.here())
        (self.a.pictures / "again.png").rename(self.root / "away.png")
        self.rounds(2)
        self.assertIn(sha(png(1)), listed(), "a file that is missing isn't a deletion")
        self.assertIn(sha(png(1)), self.b.here())
        self.a.trash(2, 3)          # in the Trash, told in one pass, emptied in the next: as before
        self.a.sync()
        self.a.catalog.empty_trash()
        self.rounds(2)
        self.assertEqual(self.b.here(), {sha(png(seed)) for seed in (0, 1, 4)})

    def many(self, answer):
        self.begin(range(40))
        self.rounds(2)
        self.a.trash(*range(30))
        self.a.sync()
        self.assertEqual(self.a.shown()["trash"], 30)
        self.assertEqual(cpf.notice(self.a.shown(), "computer")["ask"]["title"], "Delete 30 photos on all your devices?")
        self.b.sync()
        self.assertEqual(len(self.b.here()), 40, "nothing on the other device until the person has said so")
        self.a.state[f"{self.a.scope}|photos-answer"] = answer
        self.a.sync()
        return len(self.a.here())

    def test_a_catalog_damaged_by_a_power_cut_is_mended_and_sync_goes_on(self):
        self.begin(range(30))
        self.rounds(2)
        name = lambda device: sorted(row.name for row in device.catalog.albums())  # noqa: E731
        with sqlite3.connect(self.a.catalog.database) as db:
            asset = db.execute("SELECT id FROM assets WHERE display_name='photo-3.png'").fetchone()[0]
        album = self.a.catalog.create_album("Trip")
        self.a.catalog.add_to_album(album.id, [asset])
        self.rounds(2)
        database = self.b.catalog.database

        def stale_index():                      # rows the index doesn't know: what was found after a real power cut
            db = sqlite3.connect(database, isolation_level=None)
            db.execute("PRAGMA writable_schema=1")
            kept = db.execute("SELECT * FROM sqlite_master WHERE name='copies_asset_state_idx'").fetchone()
            db.execute("DELETE FROM sqlite_master WHERE name='copies_asset_state_idx'")
            db.close()
            db = sqlite3.connect(database, isolation_level=None)
            db.execute("UPDATE copies SET trashed=1-trashed")
            db.execute("UPDATE copies SET trashed=1-trashed WHERE rowid>3")
            db.execute("UPDATE copies SET trashed=0")
            db.execute("DELETE FROM copies WHERE rowid=2")
            db.execute("PRAGMA writable_schema=1")
            db.execute("INSERT INTO sqlite_master VALUES(?,?,?,?,?)", kept)
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.close()

        def torn_pages():
            db = sqlite3.connect(database, isolation_level=None)
            pages = [row[0] for row in db.execute("SELECT rootpage FROM sqlite_master WHERE name IN ('copies','assets')")]
            size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.close()
            with open(database, "r+b") as file:
                for page in pages:
                    file.seek((page - 1) * size)
                    file.write(b"\x07" * size)
        for damage, said in ((stale_index, "made anew"), (torn_pages, "a new one takes")):
            with self.subTest(said):
                damage()
                self.a.trash(5 if damage is stale_index else 6)
                self.a.sync()
                files = len(self.b.here())
                if damage is stale_index:       # goes unnoticed until a pass meets one of these rows
                    self.assertFalse(cpl._sound(database))
                    self.assertIn(said, cpl.mend(self.b.env))
                else:
                    with self.assertRaises(sqlite3.DatabaseError):
                        cpf._sync(address="http://hub", token="t", device_id=self.b.id, http=self.http, state=json.loads(json.dumps(self.b.state)),
                                  scope=self.b.scope, environment=self.b.env, remote_changed=True, files=self.b.files, zone=self.b.zone)
                    with mock.patch.object(self.b.catalog, "scan_source"):
                        self.assertIn(said, self.b.sync())
                self.assertTrue(database.with_name("library-damaged.sqlite3").is_file())
                self.assertTrue(cpl._sound(database))
                self.b.catalog = PhotoLibrary(database)
                self.b.source = self.b.catalog.add_source(self.b.pictures)
                self.rounds(3)
                self.assertGreaterEqual(len(self.b.here()), files - 1, "no picture of the person is gone")
                self.assertEqual(name(self.b), ["Trip"], "albums come back from the account")
                self.assertEqual((len(self.a.here()), len(self.b.here())), (29, 29) if damage is stale_index else (28, 28))
        self.assertEqual(cpl.mend(self.b.env), "", "nothing damaged: nothing done")

    def test_a_long_pass_says_what_it_does_meanwhile(self):
        """A computer just added to Sync: its first pass takes minutes, and "add this computer" is over from its start."""
        self.begin(range(8))
        self.rounds(2)
        words = cpl.catalog_path(self.b.env).parent / "sync.json"
        words.parent.mkdir(parents=True, exist_ok=True)
        cpf.write_words(words, cpf.notice({"waits": "not-member"}, "computer"))
        self.b.state[f"{self.b.scope}|photos-shown"] = {"waits": "not-member"}
        for seed in range(20, 24):
            (self.a.pictures / f"later-{seed}.png").write_bytes(png(seed))
        self.a.sync()
        said, saved, load = [], [], self.b.files.load
        self.b.files.load = lambda *args: (said.append(json.loads(words.read_text())["text"]), load(*args))[1]
        with mock.patch.object(cpf, "SAY_EVERY", 0):
            self.b.sync(save=lambda: saved.append(dict(self.b.state.get(f"{self.b.scope}|photos-shown", {}))))
        self.assertEqual(said[:4], ["Getting 4 photos from your other devices.", "Getting 3 photos from your other devices.",
                                    "Getting 2 photos from your other devices.", "Getting 1 photo from your other devices."])
        self.assertEqual(saved[-1]["to_get"], 4)
        self.assertNotIn("to_get", self.b.shown())

    def test_many_at_once_kept(self):
        self.assertEqual(self.many("keep"), 40)

    def test_many_at_once_deleted_then_emptied_by_something_else(self):
        self.assertEqual(self.many("delete"), 10)
        self.b.sync()
        self.assertNotIn("trash", self.b.shown(), "the person has answered on the first one")
        self.assertEqual(len(self.b.here()), 10)
        shutil.rmtree(Path(self.a.env["XDG_DATA_HOME"]) / "Trash")      # not by Photos, which would have asked
        self.a.sync()
        self.assertEqual(self.a.shown()["delete"], 30)
        self.assertEqual(len(self.a.files.list(cpf.ZONE, -1)["items"]), 40, "all still in the account")
        self.b.sync()
        self.assertEqual(len(list((Path(self.b.env["XDG_DATA_HOME"]) / "Trash/files").iterdir())), 30)
        self.a.state[f"{self.a.scope}|photos-answer"] = "keep"
        self.rounds(3)
        self.assertEqual((len(self.a.here()), len(self.b.here())), (40, 40), "back everywhere")

    def test_emptied_in_photos_isnt_asked_twice(self):
        self.many("delete")
        self.a.catalog.empty_trash()
        self.a.sync()
        self.assertNotIn("delete", self.a.shown())
        self.assertEqual(len(self.a.files.list(cpf.ZONE, -1)["items"]), 10)

    def test_without_keys(self):
        self.begin(range(2), range(2, 4), readable=(7,))
        self.a.files.off = self.b.files.off = "Sync is turned off on this device"
        self.a.sync()
        self.assertEqual(len(self.http.sent), 2, "who synced photos before goes on")
        said = cpf.notice(self.a.shown(), "computer")
        self.assertEqual((said["ask"]["id"], said["ask"]["yes"]), ("lock", "Lock Photos"))
        self.assertNotIn("ask", cpf.notice(self.a.shown(), "computer", "not-now"))
        self.http.hub["photos"].clear()                 # an account that never sent one
        self.http.sent.clear()
        self.b.sync()
        self.assertEqual((self.http.sent, self.http.hub["photos"]), ([], {}))
        self.assertIn("stay on this phone", cpf.notice(self.b.shown(), "phone")["text"])
        self.http.hub["photo_state"]["state"] = "sealed"        # another device has locked it
        self.a.sync()
        self.assertEqual(self.http.sent, [])
        self.assertIn("Your photos are locked", cpf.notice(self.a.shown(), "computer")["text"])
        self.assertEqual(self.a.here(), {sha(png(0)), sha(png(1)), sha(png(7))})

    def test_offline_says_nothing_new(self):
        self.begin(range(2), readable=(7,))
        self.rounds()
        self.a.shown().update(moving=[3, 9], more=True)
        with mock.patch.object(self.a.files, "status", side_effect=cpl.ZoneUnavailable(cpl.UNAVAILABLE["Offline"])):
            self.assertIn("offline", self.a.sync())
        self.assertEqual({name: value for name, value in self.a.shown().items() if name != "at"}, {"moving": [3, 9]})
        self.assertFalse(cpf.goes_on(self.a.state, self.a.scope))
        self.assertNotIn("Add", cpf.notice({"waits": "no-service"}, "computer")["text"])

    def test_full(self):
        self.begin(range(3))
        big = png(9) + bytes(3_000_000)
        (self.a.pictures / "big.png").write_bytes(big)
        with mock.patch.object(self.a.files, "status", side_effect=lambda zone, real=self.a.files.status: {
                **(said := real(zone)), "move": {**said["move"], "bytes": 0, "quota": 1_000_000}}):
            said = self.a.sync()
            self.assertIn("sent 3", said)
            self.assertEqual(cpf.notice(self.a.shown(), "phone")["text"], "Your photo storage is full. 1 photo or video is only on this phone.")
            self.assertFalse(cpf.goes_on(self.a.state, self.a.scope), "it waits, it doesn't spin")

    def test_a_hub_that_forgets_everything_takes_nothing_from_a_device(self):
        self.begin(range(4))
        self.rounds(2)
        zones = self.http.hub["zones"]
        for zone in zones.values():
            zone["blobs"].clear()
        self.rounds(2)
        self.assertEqual((len(self.a.here()), len(self.b.here())), (4, 4))
        late = Device(self, "tablet")
        late.sync()
        self.assertEqual(late.here(), set())
        self.assertEqual(late.shown()["not_whole"], 4)
        broken = late.files.list(cpf.ZONE, -1)["broken"]
        with mock.patch.object(self.a.files, "list", side_effect=lambda zone, known, real=self.a.files.list: {**real(zone, known), "broken": broken}):
            self.a.sync()       # it finds the same with its daily look (files.look_after)
        for _ in range(2):
            late.sync()
        self.assertEqual(late.here(), self.a.here())

    def test_a_library_taken_on(self):
        self.begin(range(3), range(2, 6))
        self.a.sync()
        self.b.state[f"{self.b.scope}|adopting"] = ["photos"]
        self.b.sync()
        self.assertEqual(self.b.here(), {sha(png(seed)) for seed in range(6)})
        self.assertIn("downloaded", self.b.state[f"{self.b.scope}|photos"])
        self.assertNotIn(f"{self.b.scope}|photos-more", self.b.state)
        self.b.state.pop(f"{self.b.scope}|adopting")
        self.rounds(2)
        self.assertEqual(self.a.here(), self.b.here())

    def test_another_sign_in(self):
        self.begin(range(3))
        self.assertIn("another sign-in", self.a.sync(signed_in=lambda: False))
        self.a.id = "someone"
        self.assertIn("another sign-in", self.a.sync())
        self.assertEqual(self.a.files.list(cpf.ZONE, -1).get("items", []), [])


class Words(unittest.TestCase):
    def test_every_state_has_plain_words(self):
        said = cpf.notice({"moving": [412, 2000]}, "computer")
        self.assertEqual(said, {"text": "Locking your photos: 412 of 2,000. You can keep using them."})
        for shown in ({"full": 1}, {"server_full": True}, {"no_room": 2}, {"clock": 3}, {"clock_off": True}, {"incomplete": "older"}, {"to_send": 1}, {"to_get": 5},
                      {"others": ["Kitchen"]}, {"others": ["Kitchen", "Phone", "Den"]}, {"too_big": 1}, {"trash": 30}, {"delete": 1},
                      {"waits": "off"}, {"waits": "not-member"}, {"question": "lock"}, {"question": "lock", "waits": "keys"},
                      {"question": "key"}, {"earlier": [42, "room"]}, {"earlier": [1, "power"]}, {"earlier": [2, "metered"]}, {"earlier_here": 42}, {"damaged": 1}):
            text = cpf.notice(shown, "phone")["text"]
            self.assertTrue(text.endswith("."), text)
            self.assertNotIn("{", text)


if __name__ == "__main__":
    unittest.main()
