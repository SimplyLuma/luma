#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Connect Sync hardening: an empty or recreated store never deletes the
account's copy; TVs get no secrets and no photos by default; nothing a device
cannot hold is echoed, stripped or re-sent; contacts move by UID; Tide
playlists and favourites and Notes details follow."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prairie_apps import connect_collections, connect_contacts, connect_guard, connect_messages as cm, connect_photos  # noqa: E402
from prairie_apps import connect_services, connect_sync, connect_tide  # noqa: E402
from prairie_apps.connect_collections import COLLECTIONS, sync_collection  # noqa: E402
from prairie_apps.connect_device import device_class  # noqa: E402
from prairie_apps.connect_photos import PhotoSyncError, sync_photos  # noqa: E402
from prairie_apps.notes_backend import NotesStore  # noqa: E402

import connect_shared_unit as shared  # noqa: E402  (runs its own checks once, then lends its fake Hub)
import connect_notes_unit as notes_unit  # noqa: E402

PLACES = next(c for c in COLLECTIONS if c.name == "weather-places")
LEAF = next(c for c in COLLECTIONS if c.name == "leaf-books")
DEVICE = "ab317fcc-9246-4083-8598-83a485bbc72a"


class Hub2(shared.FakeHub):
    def _identity(self, name, data):
        if name == "leaf-books":
            return data["book"]
        if name == "tide-sources":
            return f"{data['kind']}|{data['uri']}"
        if name == "tide-library":
            return f"favorite|{data['track']}" if data["kind"] == "favorite" else f"playlist|{data['name'].lower()}"
        return super()._identity(name, data)


class Temp(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="connect-hardening-"))
        self.addCleanup(shutil.rmtree, self.root, True)


# ── Device class ─────────────────────────────────────────────────────────────

class DeviceClassTests(Temp):
    def chassis(self, *, info=None, dmi=None, tree=None, declared=None, experience=None):
        root = self.root / f"c{len(list(self.root.iterdir()))}"
        if declared is not None:
            (root / "etc").mkdir(parents=True, exist_ok=True)
            (root / "etc/luma-device-class").write_text(declared)
        if experience is not None:
            (root / "run/luma").mkdir(parents=True)
            (root / "run/luma/experience").write_text(experience)
        if info is not None:
            (root / "etc").mkdir(parents=True, exist_ok=True)
            (root / "etc/machine-info").write_text(info)
        if dmi is not None:
            (root / "sys/class/dmi/id").mkdir(parents=True)
            (root / "sys/class/dmi/id/chassis_type").write_text(dmi + "\n")
        if tree is not None:
            (root / "sys/firmware/devicetree/base").mkdir(parents=True)
            (root / "sys/firmware/devicetree/base/chassis-type").write_bytes(tree.encode() + b"\0")
        root.mkdir(parents=True, exist_ok=True)
        return root

    def test_same_order_as_connect_sync(self):
        self.assertEqual(device_class({"LUMA_DEVICE_CLASS": "tv"}, root=self.chassis(dmi="30")), "tv")
        self.assertEqual(device_class({}, root=self.chassis(info='CHASSIS="tv"\n', dmi="10")), "tv",
                         "machine-info wins over DMI")
        self.assertEqual(device_class({}, root=self.chassis(dmi="30")), "handheld")
        self.assertEqual(device_class({}, root=self.chassis(dmi="9", tree="tablet")), "computer",
                         "a Surface: the device tree is read only without DMI")
        self.assertEqual(device_class({}, root=self.chassis(tree="handset")), "handheld", "a phone has no DMI")
        self.assertEqual(device_class({}, root=self.chassis(tree="watch")), "handheld")
        self.assertEqual(device_class({}, root=self.chassis()), "computer")

    def test_a_declared_tv_is_a_tv(self):
        self.assertEqual(device_class({}, root=self.chassis(declared="tv\n")), "tv", "a Pi TV has no DMI or chassis-type")
        self.assertEqual(device_class({}, root=self.chassis(experience="tv")), "tv")
        self.assertEqual(device_class({}, root=self.chassis(experience="tablet", dmi="32")), "computer")
        self.assertEqual(device_class({}, root=self.chassis(declared="phone", dmi="10")), "handheld", "declared beats DMI")
        self.assertEqual(device_class({}, root=self.chassis(declared="unknown", dmi="30")), "handheld")


# ── Messages and calls ───────────────────────────────────────────────────────

class Hub:
    def __init__(self):
        self.posts, self.pages = [], []

    def post_json(self, url, payload, *, token=""):
        self.posts.append((url, json.loads(json.dumps(payload))))
        return {"accepted": len(payload["items"])}

    def get_json(self, url, *, token=""):
        self.gets = getattr(self, "gets", []) + [url]
        return self.pages.pop(0) if self.pages else {"items": [], "cursor": 0, "more": False}


def message_store(path: Path, rows, *, guard=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS messages(uid TEXT PRIMARY KEY,address TEXT NOT NULL,body TEXT NOT NULL,"
               "timestamp INTEGER NOT NULL,direction TEXT NOT NULL,state TEXT NOT NULL,transport_id TEXT)")
    if guard:
        connect_guard.prepare_store(db)
    db.executemany("INSERT INTO messages VALUES(?,?,?,?,'incoming','read',NULL)",
                   [(uid, "+15555550100", f"m {uid}", 1789000000 + n) for n, uid in enumerate(rows)])
    db.commit()
    db.close()


def tombstones(hub):
    return [item["id"] for _url, payload in hub.posts for item in payload["items"] if item["deleted"]]


class MessagesGuardTests(Temp):
    def setUp(self):
        super().setUp()
        self.env = {"XDG_DATA_HOME": str(self.root / "share"), "HOME": str(self.root)}
        self.path = cm.messages_path(self.env)
        self.state = {}

    def send(self, hub, **extra):
        return cm.sync_log("messages", cm.message_items(self.path), address="https://hub.example", token="t",
                           device_id=DEVICE, http=hub, state=self.state, scope="s", path=self.path, **extra)

    def test_person_deleting_a_conversation_is_sent(self):
        message_store(self.path, [f"m{n}" for n in range(30)])
        self.send(Hub())
        db = sqlite3.connect(self.path)
        gone = [f"m{n}" for n in range(25)]
        connect_guard.journal_deleted(db, gone)
        db.executemany("DELETE FROM messages WHERE uid=?", [(uid,) for uid in gone])
        db.commit(); db.close()
        hub = Hub()
        self.assertIn("deleted 25", self.send(hub))
        self.assertEqual(sorted(tombstones(hub)), sorted(gone))

    def test_rows_lost_without_the_person_send_nothing(self):
        message_store(self.path, [f"m{n}" for n in range(30)])
        self.send(Hub())
        db = sqlite3.connect(self.path)
        db.execute("DELETE FROM messages WHERE uid != 'm0'")
        db.commit(); db.close()
        hub = Hub()
        with self.assertRaises(cm.MessageSyncError) as refused:
            self.send(hub)
        self.assertIn("29 of the 30 messages", str(refused.exception))
        self.assertEqual(hub.posts, [], "nothing at all is sent")
        hub = Hub()
        self.assertIn("deleted 29", self.send(hub, accept_drop=True), "--force confirms it once")

    def test_a_recreated_store_is_a_new_device(self):
        message_store(self.path, [f"m{n}" for n in range(30)])
        self.send(Hub())
        self.path.unlink()
        message_store(self.path, ["fresh1", "fresh2"])
        hub = Hub()
        line = self.send(hub)
        self.assertEqual(tombstones(hub), [], "the old history is never tombstoned")
        self.assertIn("a new messages store: 30 earlier kept in Luma Cloud", line)
        self.assertTrue(self.state["s|messages|restart-pull"])
        self.assertEqual(sorted(item["id"] for _u, p in hub.posts for item in p["items"]), ["fresh1", "fresh2"])
        # Its earlier rows come back as history, like another device's.
        hub.pages = [{"items": [{"id": "m3", "device_id": DEVICE, "thread_id": "t:x", "direction": "in",
                                 "sent_at": 1, "read": True, "deleted": False, "addresses": ["+1"], "body": "old",
                                 "attachments": []},
                                {"id": "fresh1", "device_id": DEVICE, "thread_id": "t:x", "direction": "in",
                                 "sent_at": 2, "read": True, "deleted": False, "addresses": ["+1"], "body": "new",
                                 "attachments": []}], "cursor": 2, "more": False}]
        cm.receive_log("messages", address="https://hub.example", token="t", device_id=DEVICE, http=hub, scope="s",
                       environment=self.env, local_ids={"fresh1", "fresh2"}, restart=True)
        self.assertTrue(hub.gets[0].endswith("after=0&limit=1000"), "the whole log is read again")
        self.assertEqual([m["id"] for m in cm.cloud_messages(self.env)], ["m3"])

    def test_new_row_ids_without_a_store_id_are_a_new_store(self):
        message_store(self.path, [f"m{n}" for n in range(5)], guard=False)
        self.send(Hub())
        db = sqlite3.connect(self.path)
        db.execute("UPDATE messages SET uid = 'x' || uid")
        db.commit(); db.close()
        hub = Hub()
        self.send(hub)
        self.assertEqual(tombstones(hub), [])

    def test_the_apps_journal_what_the_person_deletes(self):
        from prairie_apps.messages_backend import MessageStore
        from prairie_apps.phone_backend import CallStore
        store = MessageStore(self.root / "m.db")
        store._connection.execute("INSERT INTO messages(uid,address,body,timestamp,direction,state) "
                                  "VALUES('a','+15555550100','x',1,'incoming','read')")
        store._connection.commit()
        store.delete_message("a")
        self.assertEqual(connect_guard.deleted_ids(self.root / "m.db"), {"a"})
        self.assertTrue(connect_guard.store_identity(self.root / "m.db").get("id"))
        calls = CallStore(self.root / "c.db")
        calls.add("+15555550100", direction="incoming", uid="c1")
        calls.add("+15555550100", direction="outgoing", uid="c2")
        calls.delete_address("+15555550100")
        self.assertEqual(connect_guard.deleted_ids(self.root / "c.db"), {"c1", "c2"})


# ── Photos ───────────────────────────────────────────────────────────────────

def png(seed: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + hashlib.sha256(str(seed).encode()).digest() * 8


def jpeg_with_exif(stamp: str, offset: str) -> bytes:
    """A minimal JPEG whose EXIF says when it was taken."""
    def entry(tag, kind, count, value):
        return struct.pack("<HHI", tag, kind, count) + value
    stamp_b, offset_b = stamp.encode() + b"\0", offset.encode() + b"\0"
    exif_ifd_at = 8 + 2 + 12 + 4
    data_at = exif_ifd_at + 2 + 2 * 12 + 4
    tiff = b"II*\0" + struct.pack("<I", 8)
    tiff += struct.pack("<H", 1) + entry(0x8769, 4, 1, struct.pack("<I", exif_ifd_at)) + struct.pack("<I", 0)
    tiff += struct.pack("<H", 2) + entry(0x9003, 2, len(stamp_b), struct.pack("<I", data_at))
    tiff += entry(0x9011, 2, len(offset_b), struct.pack("<I", data_at + len(stamp_b))) + struct.pack("<I", 0)
    tiff += stamp_b + offset_b
    app1 = b"Exif\0\0" + tiff
    return b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9" + os.urandom(64)


class PhotosTests(Temp):
    def setUp(self):
        super().setUp()
        self.hub = Hub2()

    def device(self, name):
        return shared.device_env(self.root, name)

    def sync(self, env, state, **extra):
        extra.setdefault("remote_changed", True)
        return sync_photos(address="https://hub.test", token="t", device_id=env["HOME"], http=self.hub, state=state,
                           scope=env["HOME"], environment=env, **extra)

    def fill(self, env, count):
        for n in range(count):
            (Path(env["XDG_PICTURES_DIR"]) / f"IMG_{n:04}.png").write_bytes(png(n))

    def test_photos_lost_without_the_trash_are_refused(self):
        phone, state = self.device("phone"), {}
        self.fill(phone, 30)
        self.sync(phone, state)
        for n in range(25):
            (Path(phone["XDG_PICTURES_DIR"]) / f"IMG_{n:04}.png").unlink()
        calls = len(self.hub.calls)
        with self.assertRaises(PhotoSyncError) as refused:
            self.sync(phone, state)
        self.assertIn("without going to the Trash", str(refused.exception))
        self.assertEqual(len(self.hub.calls), calls, "nothing was sent")
        self.assertIn("5 in library", self.sync(phone, state, accept_drop=True), "--force confirms it once")

    def test_photos_moved_to_the_trash_are_the_persons_choice(self):
        phone, state = self.device("phone"), {}
        self.fill(phone, 30)
        self.sync(phone, state)
        info = Path(phone["XDG_DATA_HOME"]) / "Trash" / "info"
        info.mkdir(parents=True)
        for n in range(25):
            path = Path(phone["XDG_PICTURES_DIR"]) / f"IMG_{n:04}.png"
            path.unlink()
            (info / f"IMG_{n:04}.png.trashinfo").write_text(f"[Trash Info]\nPath={path}\nDeletionDate=2026-11-27T10:00:00\n")
        self.assertIn("5 in library", self.sync(phone, state))

    def test_a_new_pictures_folder_takes_the_account_photos_back(self):
        phone, state = self.device("phone"), {}
        self.fill(phone, 30)
        self.sync(phone, state)
        shutil.rmtree(phone["XDG_PICTURES_DIR"])
        Path(phone["XDG_PICTURES_DIR"]).mkdir()
        (Path(phone["XDG_PICTURES_DIR"]) / "new.png").write_bytes(png(999))
        line = self.sync(phone, state)
        self.assertIn("a new Pictures library", line)
        self.assertTrue(all(phone["HOME"] in holders for holders in self.hub.holders.values()),
                        "the account keeps every photo listed while they come back")
        self.assertIn("downloaded 30", line)
        self.assertEqual(len(list((Path(phone["XDG_PICTURES_DIR"]) / "Luma Hub").iterdir())), 30)

    def test_downloads_are_capped_per_round_and_keep_their_time(self):
        phone, desk = self.device("phone"), self.device("desk")
        self.fill(phone, 5)
        phone_state, desk_state = {}, {}
        self.sync(phone, phone_state)
        for sha, meta in self.hub.photos.items():
            meta["taken_at"] = "2020-05-17T08:30:00+00:00"
        with mock.patch.object(connect_photos, "MAX_DOWNLOADS_PER_ROUND", 2):
            self.assertIn("downloaded 2, more next round", self.sync(desk, desk_state))
            self.assertIn("downloaded 2", self.sync(desk, desk_state, remote_changed=False), "the rest follows")
            self.assertIn("downloaded 1", self.sync(desk, desk_state, remote_changed=False))
        arrived = list((Path(desk["XDG_PICTURES_DIR"]) / "Luma Hub").iterdir())
        self.assertEqual(len(arrived), 5)
        when = connect_photos._timestamp("2020-05-17T08:30:00+00:00")
        self.assertTrue(all(abs(path.stat().st_mtime - when) < 1 for path in arrived), "taken, not arrived, time")
        items, _cache = connect_photos.scan(Path(desk["XDG_PICTURES_DIR"]), {}, desk_state[desk["HOME"] + "|photos"]["taken"])
        self.assertEqual({item["taken_at"] for item in items}, {"2020-05-17T08:30:00+00:00"})
        # The account forgets a photo deleted here: so does the downloaded list.
        gone = next(iter(self.hub.photos))
        next(path for path in arrived if hashlib.sha256(path.read_bytes()).hexdigest() == gone).unlink()
        self.sync(desk, desk_state)
        self.assertIn(gone, desk_state[desk["HOME"] + "|photos"]["downloaded"], "never downloaded again")
        self.hub.holders[gone] = set()
        self.sync(desk, desk_state)
        self.assertNotIn(gone, desk_state[desk["HOME"] + "|photos"]["downloaded"])

    def test_exif_time(self):
        head = jpeg_with_exif("2019:07:04 21:15:00", "-05:00")
        self.assertEqual(connect_photos.sniff(head), "image/jpeg")
        self.assertEqual(connect_photos._exif_taken(head), "2019-07-05T02:15:00+00:00")
        self.assertIsNone(connect_photos._exif_taken(png(1)))
        self.assertIsNone(connect_photos._exif_taken(b"\xff\xd8\xff\xe1\x00\x08Exif\x00\x00II"), "truncated")


# ── Shared lists ─────────────────────────────────────────────────────────────

class CollectionTests(Temp):
    def setUp(self):
        super().setUp()
        self.hub = Hub2()

    def sync(self, collection, env, state, **extra):
        return sync_collection(collection, address="https://hub.test", token="t", http=self.hub, state=state,
                               scope=env["HOME"], environment=env, remote_changed=True, **extra)

    def cities(self, n):
        return [(f"c{i}", f"City {i}", 10.0 + i, 20.0 + i) for i in range(n)]

    def deletes(self):
        return [call for call in self.hub.calls if call[0] == "POST"]

    def test_a_recreated_or_emptied_list_starts_over(self):
        desk, phone = shared.device_env(self.root, "desk"), shared.device_env(self.root, "phone")
        desk_state, phone_state = {}, {}
        shared.write_places(desk, self.cities(4))
        self.sync(PLACES, desk, desk_state)
        shared.write_places(desk, [("fresh", "Default City", 1.0, 1.0)])   # the app wrote a fresh default list
        self.assertIn("started over", self.sync(PLACES, desk, desk_state))
        self.assertEqual(len(shared.places(desk)), 5, "the account's cities come back, the new one is added")
        PLACES.path(desk).write_text("[]")
        self.assertIn("started over", self.sync(PLACES, desk, desk_state))
        self.sync(PLACES, phone, phone_state)
        self.assertEqual(len(shared.places(phone)), 5, "nothing was deleted from the account")
        shared.write_places(phone, self.cities(4)[1:] + [("fresh", "Default City", 1.0, 1.0)])
        self.assertNotIn("started over", self.sync(PLACES, phone, phone_state), "one removal is the person's")
        self.assertEqual(len(self.hub.lists["weather-places"]["items"]), 4)

    def test_a_newer_devices_fields_are_kept_and_nothing_echoes(self):
        old, state = shared.device_env(self.root, "old"), {}
        shared.write_places(old, self.cities(1))
        self.sync(PLACES, old, state)
        self.hub.lists["weather-places"]["items"][0]["data"]["colour"] = "teal"   # a newer device's field
        self.hub.lists["weather-places"]["revision"] += 1
        self.sync(PLACES, old, state)
        rows = json.loads(PLACES.path(old).read_text())
        rows[0]["name"] = "Renamed"
        PLACES.path(old).write_text(json.dumps(rows))
        self.sync(PLACES, old, state)
        self.assertEqual(self.hub.lists["weather-places"]["items"][0]["data"],
                         {"name": "Renamed", "region": "", "country": "US", "latitude": 10.0, "longitude": 20.0,
                          "timezone": "America/Chicago", "colour": "teal"})
        before = PLACES.path(old).stat().st_mtime_ns
        posts = len(self.deletes())
        self.sync(PLACES, old, state)
        self.assertEqual(len(self.deletes()), posts, "nothing is re-sent")
        self.assertEqual(PLACES.path(old).stat().st_mtime_ns, before, "and nothing is rewritten")

    def leaf(self, name, title, *, shelf_at=True):
        env = shared.device_env(self.root, name)
        path = LEAF.path(env)
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE books (id TEXT PRIMARY KEY, title TEXT NOT NULL, authors TEXT NOT NULL DEFAULT '[]',"
                   " shelf TEXT NOT NULL DEFAULT 'new', position TEXT, position_at REAL, position_device TEXT"
                   + (", shelf_at REAL" if shelf_at else "") + ")")
        db.execute("CREATE TABLE highlights (id TEXT PRIMARY KEY, book_id TEXT, range TEXT, colour TEXT, text TEXT,"
                   " note TEXT, spine INTEGER, created_at REAL, updated_at REAL, deleted INTEGER)")
        db.execute("CREATE TABLE bookmarks (id TEXT PRIMARY KEY, book_id TEXT, position TEXT, text TEXT, spine INTEGER,"
                   " created_at REAL, updated_at REAL, deleted INTEGER)")
        db.execute("INSERT INTO books (id, title, shelf, position, position_at, position_device"
                   + (", shelf_at" if shelf_at else "") + ") VALUES ('b1', ?, 'reading', 'epubcfi(/6/4!/4)', 5, 'x'"
                   + (", NULL" if shelf_at else "") + ")", (title,))
        db.commit(); db.close()
        return env

    def test_leaf_devices_never_trade_values_or_delete_a_record(self):
        desk = self.leaf("desk", "Emma")
        older = self.leaf("older", "EMMA (Penguin)", shelf_at=False)
        desk_state, older_state = {}, {}
        self.sync(LEAF, desk, desk_state)
        self.sync(LEAF, older, older_state)
        posts = len(self.deletes())
        for _round in range(3):
            self.sync(LEAF, desk, desk_state)
            self.sync(LEAF, older, older_state)
        self.assertEqual(len(self.deletes()), posts, "no ping-pong of titles or shelves")
        record = self.hub.lists["leaf-books"]["items"][0]["data"]
        self.assertEqual(record["shelf"], "reading", "an older Leaf's shelf is said once, never a default")
        db = sqlite3.connect(LEAF.path(older))
        db.execute("DELETE FROM books")
        db.commit(); db.close()
        self.sync(LEAF, older, older_state)
        self.assertEqual(len(self.hub.lists["leaf-books"]["items"]), 1, "a book leaving a device keeps its reading")
        posts = len(self.deletes())
        self.sync(LEAF, older, older_state)
        self.assertEqual(len(self.deletes()), posts, "and it waits quietly in synced_books")


# ── Snapshots and Notes ──────────────────────────────────────────────────────

class SnapshotTests(Temp):
    def test_snapshot_drop(self):
        previous = {"ids": [f"n{i}" for i in range(30)], "count": 30}
        payload = {"items": [{"id": "n0"}]}
        store = self.root / "notes.sqlite3"
        notes = NotesStore(store)
        self.assertIn("29 of the 30 notes", connect_sync._snapshot_drop("notes", payload, previous, store))
        trashed = []
        for _n in range(29):
            note = notes.create_note(title="x")
            notes.soft_delete_note(note.id)
            trashed.append(note.id)
        notes.close()
        self.assertIsNone(connect_sync._snapshot_drop("notes", payload, {"ids": ["n0", *trashed]}, store),
                          "pages in Recently Deleted are the person's")
        self.assertIn("at once", connect_sync._snapshot_drop("contacts", {"items": []}, {"count": 25}, store))
        self.assertIsNone(connect_sync._snapshot_drop("contacts", {"items": [{"uid": "a"}] * 3}, {"count": 4}, store))


class DetailsHub(notes_unit.AccountHub):
    """The Hub keeps a page's details (meta) as written; an older push without them keeps the stored ones."""

    def post_json(self, url, payload, *, token=""):
        metas = {item["id"]: item.get("meta") for item in payload["upserts"]}
        before = {note_id: row.get("meta") for note_id, row in self.notes.items()}
        reply = super().post_json(url, payload, token=token)
        for accepted in reply["accepted"]:
            meta = metas.get(accepted["id"])
            self.notes[accepted["id"]]["meta"] = meta if meta is not None else before.get(accepted["id"])
        return reply

    def get_json(self, url, *, token="", timeout=None):
        reply = super().get_json(url, token=token, timeout=timeout)
        if url.endswith("/api/hub/sync/notes"):
            for item in reply["items"]:
                item["meta"] = self.notes[item["id"]].get("meta")
        return reply


class NotesDetailsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="connect-notes-details-"))
        self.patch = mock.patch.dict(os.environ, {"HOME": str(self.root), "XDG_DATA_HOME": str(self.root / "xdg")})
        self.patch.start()
        self.hub = DetailsHub()
        self.laptop = notes_unit.Device(self.root, "laptop", self.hub)
        self.phone = notes_unit.Device(self.root, "phone", self.hub)

    def tearDown(self):
        self.laptop.store.close()
        self.phone.store.close()
        self.patch.stop()
        shutil.rmtree(self.root, True)

    def test_formatting_icon_and_place_follow(self):
        parent = self.phone.write("Trips", "all trips")
        child = self.phone.write("Rome", "bold start")
        self.phone.store.update_note(child.id, title="Rome", body="bold start",
                                     runs=({"start": 0, "end": 4, "style": "bold"},))
        self.phone.store.set_mark("note", child.id, {"kind": "emoji", "value": "🏛"})
        self.phone.store.move_note(child.id, None, parent_id=parent.id)
        self.phone.sync()
        self.assertIsNotNone(self.hub.notes[child.id]["meta"], "details go up with the page")
        self.laptop.sync()
        here = self.laptop.store.get_note(child.id)
        self.assertEqual([run["style"] for run in here.runs], ["bold"])
        self.assertEqual(self.laptop.store.get_mark("note", child.id), {"kind": "emoji", "value": "🏛"})
        self.assertEqual(self.laptop.store.parent_of(child.id), parent.id)
        posts = sum(1 for method, _url in self.hub.requests if method == "POST")
        self.assertEqual(self.laptop.sync(), "notes: unchanged", "details taken are not sent back")
        self.assertEqual(sum(1 for method, _url in self.hub.requests if method == "POST"), posts)
        # Only the icon changes on the phone: the laptop takes it without a copy.
        self.phone.store.set_mark("note", child.id, {"kind": "emoji", "value": "🍕"})
        self.phone.sync()
        self.laptop.sync()
        self.assertEqual(self.laptop.store.get_mark("note", child.id), {"kind": "emoji", "value": "🍕"})
        self.assertEqual(self.laptop.copies(), [])

    def test_details_this_device_cannot_keep_are_never_replaced(self):
        note = self.phone.write("Plan", "text")
        self.phone.sync()
        self.hub.notes[note.id]["meta"] = {"version": 1, "runs": [{"start": 0, "end": 1, "style": "file",
                                                                   "src": "a" * 64 + ".pdf", "name": "x.pdf",
                                                                   "size": 1, "type": "application/pdf"}],
                                           "mark": None, "order": 0, "parent": None}
        self.hub.revision += 1
        self.laptop.sync()
        self.laptop.write("Plan", "text, edited here", note.id)
        self.laptop.sync()
        self.assertEqual(self.hub.notes[note.id]["meta"]["runs"][0]["style"], "file",
                         "the richer details on the Hub stay")


class NotesLayoutTests(unittest.TestCase):
    def test_unknown_fields_pass_through_and_first_run_takes_the_account(self):
        from prairie_apps.notes_layout_sync import NotesLayoutSync
        root = Path(tempfile.mkdtemp(prefix="connect-layout-"))
        self.addCleanup(shutil.rmtree, root, True)
        store = NotesStore(root / "notes.sqlite3")
        self.addCleanup(store.close)
        folder = store.create_folder("Local name")
        account = {"revision": 3, "items": [
            {"uid": folder.id, "data": {"kind": "folder", "id": folder.id, "name": "Account name", "parent": None,
                                        "mark": None, "order": 7, "favorite": False, "colour": "teal"}},
        ]}
        posted = []

        def request(method, path, value=None):
            if method == "GET":
                return account
            posted.append(value)
            items = {item["uid"]: item for item in account["items"]}
            for change in value["changes"]:
                items[change["uid"]] = {"uid": change["uid"], "data": change["data"]}
            return {"revision": 4, "items": list(items.values())}

        NotesLayoutSync(request).run(store)
        self.assertEqual(store.get_folder(folder.id).name, "Account name", "the account's layout, no copies")
        self.assertEqual([f.name for f in store.list_folders()], ["Account name"])
        self.assertTrue(all("colour" in change["data"] for value in posted for change in value["changes"]
                            if change["uid"] == folder.id), "a newer device's field is sent back unchanged")


# ── TVs ──────────────────────────────────────────────────────────────────────

class TvTests(Temp):
    def test_photos_default_off_on_a_tv(self):
        with mock.patch.dict(os.environ, {"LUMA_DEVICE_CLASS": "tv"}):
            self.assertFalse(connect_services.enabled_services(self.root)["photos"])
            # Written by an older version, every default was stored: not a choice.
            (self.root / "services.json").write_text(json.dumps({"photos": True, "notes": True}))
            self.assertFalse(connect_services.enabled_services(self.root)["photos"])
            connect_services.save_enabled(self.root, {**connect_services.enabled_services(self.root), "photos": True})
            self.assertTrue(connect_services.enabled_services(self.root)["photos"], "the person may turn it on")
            self.assertFalse(next(s for s in connect_services.catalogue() if s["id"] == "photos")["default"])
        with mock.patch.dict(os.environ, {"LUMA_DEVICE_CLASS": "computer"}):
            (self.root / "services.json").unlink()
            self.assertTrue(connect_services.enabled_services(self.root)["photos"])

    def test_tide_passwords_never_reach_a_tv(self):
        database = self.root / "library.db"
        db = sqlite3.connect(database)
        db.executescript(TIDE_SCHEMA)
        db.commit(); db.close()
        hub, model_calls, keyring = shared.FakeHub(), [], {}
        hub.lists["tide-sources"] = {"revision": 1, "gone": set(), "items": [{"uid": "nav", "data": {
            "name": "Navidrome", "kind": "subsonic", "uri": "https://music.example", "account": "nick",
            "capabilities": []}}]}
        secret_gets = []
        real_get = hub.get_json

        def get_json(url, *, token="", timeout=None):
            if "/secrets" in url:
                secret_gets.append(url)
                return {"secret": "hunter2", "items": []}
            return real_get(url, token=token)
        hub.get_json = get_json
        hub.put_json = lambda *a, **k: secret_gets.append("PUT")
        with mock.patch.object(connect_tide, "_model", lambda path, code, request: model_calls.append(request) or tide_model(path, request)), \
                mock.patch.object(connect_tide, "keyring_store", lambda ref, label, secret, code="": keyring.__setitem__(ref, secret)), \
                mock.patch.object(connect_tide, "keyring_lookup", lambda ref, code="": keyring.get(ref)):
            env = {"HOME": str(self.root), "LUMA_TIDE_LIBRARY": str(database), "LUMA_DEVICE_CLASS": "tv"}
            line = connect_tide.sync_tide(address="https://hub.test", token="t", http=hub, state={}, scope="s",
                                          environment=env, remote_changed=True)
        self.assertIn("passwords stay off this TV", line)
        self.assertEqual(secret_gets, [], "no password is asked for or sent")
        self.assertEqual(keyring, {})
        self.assertEqual([call["op"] for call in model_calls if call["op"] == "add"], ["add"], "the server itself follows")


# ── Tide playlists and favourites ────────────────────────────────────────────

TIDE_SCHEMA = """
CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT, kind TEXT, uri TEXT UNIQUE, local INTEGER, capabilities TEXT,
  state TEXT, auth_ref TEXT, created_at INTEGER, last_seen INTEGER, account TEXT);
CREATE TABLE tracks (id TEXT PRIMARY KEY, title TEXT, favorite INTEGER NOT NULL DEFAULT 0);
CREATE TABLE playlists (id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, created_at INTEGER, updated_at INTEGER);
CREATE TABLE playlist_items (playlist_id TEXT, position INTEGER, track_id TEXT, PRIMARY KEY (playlist_id, position));
"""


def tide_model(path, request):
    """Tide's LibraryStore, as far as sync uses it."""
    db = sqlite3.connect(path)
    with db:
        if request["op"] == "add":
            item = request["item"]
            db.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?,?,0,?,'online',?,0,0,?)",
                       (item["id"], item["name"], item["kind"], item["uri"], ",".join(item["capabilities"]),
                        item["auth_ref"], item["account"]))
        elif request["op"] == "library":
            for change in request["changes"]:
                if change["op"] == "favorite":
                    db.execute("UPDATE tracks SET favorite=? WHERE id=?", (int(change["on"]), change["track"]))
                elif change["op"] == "playlist":
                    row = db.execute("SELECT id FROM playlists WHERE name=?", (change["name"],)).fetchone()
                    playlist = row[0] if row else os.urandom(8).hex()
                    db.execute("INSERT OR REPLACE INTO playlists VALUES(?,?,0,0)", (playlist, change["name"]))
                    db.execute("DELETE FROM playlist_items WHERE playlist_id=?", (playlist,))
                    db.executemany("INSERT INTO playlist_items VALUES(?,?,?)",
                                   [(playlist, n, track) for n, track in enumerate(change["tracks"])])
                elif change["op"] == "remove-playlist":
                    db.execute("DELETE FROM playlists WHERE name=?", (change["name"],))
    db.close()


class TideLibraryTests(Temp):
    def library(self, name, tracks):
        path = self.root / name / "library.db"
        path.parent.mkdir()
        db = sqlite3.connect(path)
        db.executescript(TIDE_SCHEMA)
        db.executemany("INSERT INTO tracks(id,title) VALUES(?,?)", [(t, t) for t in tracks])
        db.commit(); db.close()
        return path

    def edit(self, path, sql, *args):
        db = sqlite3.connect(path)
        db.execute(sql, args)
        db.commit(); db.close()

    def playlist(self, path, name):
        db = sqlite3.connect(path)
        rows = db.execute("SELECT i.track_id FROM playlist_items i JOIN playlists p ON p.id=i.playlist_id "
                          "WHERE p.name=? ORDER BY i.position", (name,)).fetchall()
        db.close()
        return [row[0] for row in rows]

    def test_playlists_and_favourites_follow_and_wait_for_missing_songs(self):
        hub = Hub2()
        desk = self.library("desk", ["t-a", "t-b", "t-c", "t-d"])
        phone = self.library("phone", ["t-a", "t-c"])            # the phone lacks two songs
        states = {desk: {}, phone: {}}

        def sync(path):
            collection = connect_tide.library_collection(path, "")
            return sync_collection(collection, address="https://hub.test", token="t", http=hub, state=states[path],
                                   scope=str(path), environment={}, remote_changed=True)

        with mock.patch.object(connect_tide, "_model", lambda path, code, request: tide_model(path, request)):
            self.edit(desk, "UPDATE tracks SET favorite=1 WHERE id IN ('t-b','t-c')")
            self.edit(desk, "INSERT INTO playlists VALUES('p1','Road trip',0,0)")
            for n, track in enumerate(["t-a", "t-b", "t-c", "t-d"]):
                self.edit(desk, "INSERT INTO playlist_items VALUES('p1',?,?)", n, track)
            sync(desk)
            sync(phone)
            self.assertEqual(self.playlist(phone, "Road trip"), ["t-a", "t-c"], "the songs this phone has")
            db = sqlite3.connect(phone)
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM tracks WHERE favorite=1")], ["t-c"])
            db.close()
            posts = len([c for c in hub.calls if c[0] == "POST"])
            sync(phone)
            self.assertEqual(len([c for c in hub.calls if c[0] == "POST"]), posts,
                             "missing songs are not read as removals or edits")
            # The phone reorders: each song it lacks stays after the song it followed.
            self.edit(phone, "UPDATE playlist_items SET track_id=CASE track_id WHEN 't-a' THEN 't-c' ELSE 't-a' END")
            sync(phone)
            sync(desk)
            self.assertEqual(self.playlist(desk, "Road trip"), ["t-c", "t-d", "t-a", "t-b"])
            # Unfavouriting on the phone reaches the desk; a favourite for a song it lacks stays.
            self.edit(phone, "UPDATE tracks SET favorite=0 WHERE id='t-c'")
            sync(phone)
            sync(desk)
            db = sqlite3.connect(desk)
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM tracks WHERE favorite=1")], ["t-b"])
            db.close()

    def test_a_tide_library_made_again_starts_over(self):
        hub = Hub2()
        path = self.library("dev", [])
        self.edit(path, "INSERT INTO sources VALUES('nav','Navidrome','subsonic','https://music.example',0,'','online',"
                        "'secret-service:nav',0,0,'nick')")
        state = {}
        collection = connect_tide.tide_collection(path, "", fetch_secret=lambda uid: None, on_pulled=lambda *a: None)
        sync = lambda: sync_collection(collection, address="https://hub.test", token="t", http=hub, state=state,
                                       scope="s", environment={}, remote_changed=True)
        sync()
        moved = path.with_name("old.db")
        path.rename(moved)                        # keep the old inode alive, as a reset app does
        db = sqlite3.connect(path)
        db.executescript(TIDE_SCHEMA)
        db.commit(); db.close()
        with mock.patch.object(connect_tide, "_model", lambda p, code, request: tide_model(p, request)):
            sync()
        self.assertEqual(len(hub.lists["tide-sources"]["items"]), 1, "the server is not removed everywhere")
        db = sqlite3.connect(path)
        self.assertEqual(db.execute("SELECT id FROM sources").fetchall(), [("nav",)], "it comes back here")
        db.close()

    def test_lists_the_app_sorts_never_trade_orders(self):
        hub = Hub2()
        desk, phone = self.library("desk", []), self.library("phone", [])
        for path, uid, name in ((desk, "z", "Zeta"), (phone, "a", "Alpha")):
            self.edit(path, "INSERT INTO sources VALUES(?,?,'subsonic',?,0,'','online',?,0,0,'')",
                      uid, name, f"https://{uid}.example", f"secret-service:{uid}")
        states = {desk: {}, phone: {}}

        def sync(path):
            collection = connect_tide.tide_collection(path, "", fetch_secret=lambda uid: None, on_pulled=lambda *a: None)
            return sync_collection(collection, address="https://hub.test", token="t", http=hub, state=states[path],
                                   scope=str(path), environment={}, remote_changed=True)

        with mock.patch.object(connect_tide, "_model", lambda p, code, request: tide_model(p, request)):
            for _round in range(2):
                sync(desk); sync(phone)
            posts = len([c for c in hub.calls if c[0] == "POST"])
            for _round in range(3):
                sync(desk); sync(phone)
        self.assertEqual(len([c for c in hub.calls if c[0] == "POST"]), posts, "no order is sent back and forth")

    def test_reinsert(self):
        self.assertEqual(connect_tide._reinsert(["a", "x", "b", "y", "c"], ["c", "b", "a"], {"a", "b", "c"}),
                         ["c", "b", "y", "a", "x"])
        self.assertEqual(connect_tide._reinsert(["x", "a"], ["a"], {"a"}), ["x", "a"])


# ── Contacts ─────────────────────────────────────────────────────────────────

class FakeCard:
    def __init__(self, uid, rev):
        self.uid, self.rev = uid, rev

    def get_property(self, name):
        return self.uid

    def to_string(self):
        return f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:{self.uid}\r\nREV:{self.rev}\r\nFN:{self.uid}\r\nEND:VCARD"


class FakeBook:
    def __init__(self, cards=()):
        self.cards = {card.uid: card for card in cards}
        self.added, self.modified, self.removed = [], [], []

    def get_contacts_sync(self, query, cancellable):
        return True, list(self.cards.values())

    def add_contacts_sync(self, copies, flags, cancellable):
        self.added += [copy.uid for copy in copies]
        return True, [copy.uid for copy in copies]

    def modify_contacts_sync(self, copies, flags, cancellable):
        self.modified += [copy.uid for copy in copies]

    def remove_contacts_sync(self, uids, flags, cancellable):
        self.removed += list(uids)

    def refresh_sync(self, cancellable):
        pass


class ContactsTests(Temp):
    def test_migration_confirms_by_uid_and_never_overwrites_a_newer_account_card(self):
        personal = FakeBook([FakeCard("mine", "20261127T100000Z"), FakeCard("stale", "20261101T000000Z"),
                             FakeCard("edited", "20261127T120000Z")])
        luma = FakeBook()
        server = {"stale": "20261120T000000", "edited": "20261110T000000"}

        class Card:
            def __init__(self, uid):
                self.uid = uid

            @staticmethod
            def new_from_vcard_with_uid(text, uid):
                return Card(uid)

        class Contacts:
            Contact = Card
            BookOperationFlags = type("Flags", (), {"NONE": 0})

        def cards(url, username, password):
            for uid in luma.added + luma.modified:
                server[uid] = connect_contacts._rev(personal.cards[uid].to_string())
            return dict(server)

        registry = mock.Mock()
        registry.ref_source.side_effect = lambda uid: object()
        server_module = mock.Mock()
        server_module.SourceRegistry.new_sync.return_value = registry
        state = {"s|dev|contacts-dav": {"source_uid": "luma-book", "url": "https://hub/dav/u/contacts/", "username": "u"}}
        with mock.patch.object(connect_contacts, "_modules", return_value=(server_module, None, Contacts, None)), \
                mock.patch.object(connect_contacts, "_client", side_effect=lambda reg, uid, book: personal if uid == "system-address-book" else luma), \
                mock.patch.object(connect_contacts, "server_cards", side_effect=cards), \
                mock.patch("prairie_apps.connect_dav.stored_password", return_value="pw"):
            line = connect_contacts.sync_contacts(address="https://hub", token="t", http=None, state=state, scope="s|dev",
                                                  environment={}, remote_changed=False, data_directory=self.root)
        self.assertEqual(luma.added, ["mine"], "only what the account lacks is added")
        self.assertEqual(luma.modified, ["edited"], "a newer Personal copy updates the account's")
        self.assertEqual(sorted(personal.removed), ["edited", "mine", "stale"], "every card confirmed by UID moves")
        self.assertIn("1 already in your account", line)
        self.assertTrue(state["s|dev|contacts-dav"]["migrated"])

    def test_rev(self):
        self.assertEqual(connect_contacts._rev("REV:2026-11-27T10:15:00Z\r\n"), "20261127101500")
        self.assertEqual(connect_contacts._rev("UID:a\r\n"), "")
        self.assertFalse(connect_contacts._newer("", "1"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
