# SPDX-License-Identifier: Apache-2.0
"""Live co-editing (coedit.py): rooms, sealed frames and durable copies.

Two member devices of one account derive the same room and key for a
document; a frame opens only for that room, kind, sending device and account
key; another app, another account or the Hub can't read or forge one. The
durable copy is a Sync record that refuses a stale write and hands back the
stored state, and a large copy goes in a blob.
"""
from __future__ import annotations

import base64
import shutil
import unittest
import uuid

from harness import enrol_fake, make_device, temporary_root

from luma_connect_sync import coedit, crypto
from luma_connect_sync.crypto import CryptoError
from fake_hub import FakeHub, serve

APP = "org.projectluma.Notes"


class Devices(unittest.TestCase):
    def setUp(self) -> None:
        self.root = temporary_root()
        self.account = "acct-" + uuid.uuid4().hex[:12]
        self.fake = FakeHub()
        self.server = serve(self.fake)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.a, self.b = self.device("Dell"), self.device("Surface")
        pending = self.a.account.begin_setup()
        self.a.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.b.account.request_join()
        self.a.account.join_requests()
        code = self.b.account.join_view().code
        card = self.a.account.join_requests()[0]
        self.a.account.approve(card["id"], code)
        self.b.account.confirm_join(True)
        self.b.account.refresh()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.root, ignore_errors=True)

    def device(self, name: str):
        device, token = enrol_fake(self.url, self.account, name)
        return make_device(name, self.url, device, token, self.root / name)

    def test_same_room_and_key_on_both_devices(self):
        ba, bb = self.a.account.bundle(), self.b.account.bundle()
        self.assertEqual(coedit.room_id(ba, APP, "note-1"), coedit.room_id(bb, APP, "note-1"))
        self.assertNotEqual(coedit.room_id(ba, APP, "note-1"), coedit.room_id(ba, APP, "note-2"))
        self.assertNotEqual(coedit.room_id(ba, APP, "note-1"), coedit.room_id(ba, "org.example.Other", "note-1"))
        self.assertRegex(coedit.room_id(ba, APP, "note-1"), r"^[0-9a-f]{32}$")
        frame = coedit.seal_frame(ba, APP, "note-1", "u", self.a.hub.device, b"yjs update")
        self.assertEqual(coedit.open_frame(bb, APP, "note-1", "u", self.a.hub.device, frame), b"yjs update")
        self.assertNotIn(b"yjs", coedit.unb64u(frame))

    def test_a_frame_opens_only_where_it_was_sealed(self):
        ba, bb = self.a.account.bundle(), self.b.account.bundle()
        frame = coedit.seal_frame(ba, APP, "note-1", "u", self.a.hub.device, b"x")
        for args in [(APP, "note-2", "u", self.a.hub.device),        # another page
                     (APP, "note-1", "p", self.a.hub.device),        # passed off as presence
                     (APP, "note-1", "u", self.b.hub.device),        # passed off as another device
                     ("org.example.Other", "note-1", "u", self.a.hub.device)]:
            with self.assertRaises(CryptoError, msg=str(args)):
                coedit.open_frame(bb, *args, frame)
        raw = bytearray(coedit.unb64u(frame))
        raw[-1] ^= 1
        with self.assertRaises(CryptoError):
            coedit.open_frame(bb, APP, "note-1", "u", self.a.hub.device, coedit.b64u(bytes(raw)))
        # Another account's key, with the same epoch number, opens nothing.
        other = crypto.Bundle(ba.account, ba.epoch, b"\1" * 32, ba.names, ba.recovery_pub, ba.recovery_auth_pub, ba.members)
        with self.assertRaises(CryptoError):
            coedit.open_frame(other, APP, "note-1", "u", self.a.hub.device, frame)
        self.assertEqual(coedit.frame_epoch(frame), ba.epoch)

    def test_only_listed_apps_and_sane_ids(self):
        coedit.check_doc(APP, "6407837d-aaaa")
        coedit.check_doc("com.rhyme.viola", "tabs")
        with self.assertRaises(PermissionError):
            coedit.check_doc("org.example.Spy", "6407837d")
        with self.assertRaises(PermissionError):
            coedit.check_doc("", "6407837d")
        for bad in ("", "a" * 200, "../x", "a b"):
            with self.assertRaises(ValueError):
                coedit.check_doc(APP, bad)

    def test_hop_has_one_signals_room_for_the_host_program(self):
        coedit.check_doc(coedit.HOP_APP, coedit.HOP_DOC)
        with self.assertRaises(ValueError):
            coedit.check_doc(coedit.HOP_APP, "6407837d")
        self.assertEqual(coedit.host_app("/usr/libexec/luma-hop"), coedit.HOP_APP)
        self.assertEqual(coedit.host_app("/usr/libexec/luma-hop (deleted)"), coedit.HOP_APP)
        for other in ("/usr/bin/python3", "/tmp/luma-hop", "/usr/libexec/luma-hop-viewer", ""):
            self.assertEqual(coedit.host_app(other), "")

    def test_borrow_and_my_devices_have_signals_rooms_of_their_own(self):
        for app in (coedit.BORROW_APP, coedit.FILES_APP):
            coedit.check_doc(app, coedit.HOP_DOC)
            with self.assertRaises(ValueError):
                coedit.check_doc(app, "6407837d")

    def test_programs_that_hide_themselves_are_known_by_their_group(self):
        from unittest import mock
        from luma_connect_sync import coedit_service as service
        pid = mock.Mock(); pid.call_sync.return_value.unpack.return_value = (4242,)
        for group, app in (("luma-borrow", coedit.BORROW_APP), ("luma-device-files", coedit.FILES_APP), ("", "")):
            with mock.patch.object(service.Path, "read_text", side_effect=PermissionError), \
                 mock.patch.object(service.callers, "is_borrowd", side_effect=lambda c, s, group="luma-borrow", g=group: group == g):
                self.assertEqual(service.caller_app(pid, ":1.5"), app)

    def test_durable_copy_refuses_a_stale_write(self):
        da, db = coedit.Durable(self.a.engine), coedit.Durable(self.b.engine)
        self.assertEqual(da.fetch(APP, "note-1"), (0, None))
        self.assertEqual(da.commit(APP, "note-1", b"state from A"), (True, None))
        self.assertEqual(db.fetch(APP, "note-1")[1], b"state from A")
        self.assertEqual(db.commit(APP, "note-1", b"A merged with B"), (True, None))
        saved, stored = da.commit(APP, "note-1", b"A again, without B")
        self.assertFalse(saved)
        self.assertEqual(stored, b"A merged with B")
        self.assertEqual(da.commit(APP, "note-1", b"everything"), (True, None))
        self.assertEqual(db.fetch(APP, "note-1")[1], b"everything")
        # Ciphertext only on the Hub.
        for row in self.fake.records.values() if hasattr(self.fake, "records") else []:
            self.assertNotIn(b"everything", base64.b64decode(row.get("ciphertext", "")))

    def test_large_copies_go_in_a_blob(self):
        da, db = coedit.Durable(self.a.engine), coedit.Durable(self.b.engine)
        big = bytes(range(256)) * (coedit.INLINE_STATE // 256 + 10)
        self.assertEqual(da.commit(APP, "note-big", big), (True, None))
        self.assertEqual(db.fetch(APP, "note-big")[1], big)


class Libraries(unittest.TestCase):
    """Notes of another account are never edited live, whatever Notes asks (an older one doesn't look)."""

    def test_held_notes_and_withheld_pages_are_refused(self):
        import hashlib
        import json
        import os
        import sqlite3
        from contextlib import closing
        from unittest import mock
        from luma_connect_sync import coedit_service
        from luma_connect_sync.hub import Registration
        root = temporary_root()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        connect = root / "luma/connect"
        connect.mkdir(parents=True)
        now = Registration("device-2", "t", "https://hub.example", "Fixture")
        check = lambda reg=now, joining=True, app=APP, doc="page": coedit_service.check_library(app, doc, reg, joining=joining)
        def record(held=(), account="a", registration="device-2", left=()):
            (connect / "libraries.json").write_text(json.dumps({
                "signed_in": {"account": account, "registration": hashlib.sha256(registration.encode()).hexdigest()},
                "libraries": {"notes": {"left": list(left)}}, "held": dict.fromkeys(held, "other-account")}))
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(root)}), \
                mock.patch.object(coedit_service, "load_registration", return_value=now):
            check()                                     # prairie-core-apps from before the record
            record()
            check()
            with self.assertRaises(PermissionError):
                check(Registration("device-1", "t", now.hub, "Fixture"), joining=False)   # a room from before the switch
            for wrong in ({"held": ("notes",)}, {"account": ""}, {"registration": "device-1"}):
                record(**wrong)
                with self.assertRaises(PermissionError, msg=wrong):
                    check(joining=False)
                check(app="org.projectluma.Hop")
            record(left=("page",))
            with self.assertRaises(PermissionError):
                check(joining=False)
            check(joining=False, doc="another")
            record(held=("photos",))
            (connect / "sync-state.json").write_text(json.dumps(
                {"https://hub.example|device-2|notes-delta": {"withheld": {"page": "then"}}, "https://hub.example|device-2|revision": 3}))
            with self.assertRaises(PermissionError):
                check()
            check(doc="another")
            # A library put back since the last pass: that left a mark in the one it looked at.
            library = root / "notes ?#1.sqlite3"
            with closing(sqlite3.connect(library)) as database:
                database.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT)")
                database.execute("INSERT INTO metadata VALUES('sync-owner', ?)", (json.dumps({"mark": "m2"}),))
                database.commit()
            for mark, allowed in (({"mark": "m2"}, True), ({"mark": "m3", "was": "m2"}, True), ({"mark": "m3"}, False),
                                  ({"mark": "m2", "path": str(root / "gone")}, False)):
                record()
                data = json.loads((connect / "libraries.json").read_text())
                data["libraries"]["notes"]["mark"] = {"path": str(library), **mark}
                (connect / "libraries.json").write_text(json.dumps(data))
                with self.subTest(mark=mark):
                    if allowed:
                        check(doc="another")
                    else:
                        with self.assertRaises(PermissionError):
                            check(doc="another")
            (connect / "libraries.json").write_text("{")
            with self.assertRaises(PermissionError):
                check(doc="another")


class Bookkeeping(unittest.TestCase):
    class FakeBundle:
        account, names = "acct", b"\2" * 32

    def test_rooms_open_and_close_with_subscribers(self):
        rooms = coedit.Rooms()
        room, new = rooms.open(self.FakeBundle, APP, "n1", ":1.5")
        self.assertTrue(new)
        _, new = rooms.open(self.FakeBundle, APP, "n1", ":1.6")
        self.assertFalse(new)
        self.assertIs(rooms.by_room[room.room], room)
        self.assertIsNone(rooms.close(APP, "n1", ":1.5"))
        self.assertEqual(rooms.gone(":1.6"), [room])
        self.assertEqual(rooms.all(), [])

    def test_presence_paced_at_five_a_second(self):
        room = coedit.Room(APP, "n", "r")
        self.assertEqual(coedit.presence_due(room, 100.0), 0.0)
        room.presence_at = 100.0
        self.assertAlmostEqual(coedit.presence_due(room, 100.05), 0.15)

    def test_recent_updates_kept_for_a_resend(self):
        room = coedit.Room(APP, "n", "r")
        coedit.remember_sent(room, "a", 10.0)
        coedit.remember_sent(room, "b", 10.5)
        self.assertEqual(room.last_update, ["a", "b"])
        coedit.remember_sent(room, "c", 12.0)
        self.assertEqual(room.last_update, ["c"])


if __name__ == "__main__":
    unittest.main()
