# SPDX-License-Identifier: Apache-2.0
"""Photos sealed on the device (files.py): sending, reading, deleting, the move of readable ones, and a Hub that lies."""
from __future__ import annotations

import copy
import hashlib
import json
import random
import sys
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from luma_connect_sync import crypto, files as files_module  # noqa: E402
from luma_connect_sync.account import SyncStateError  # noqa: E402
from luma_connect_sync.crypto import CryptoError  # noqa: E402
from luma_connect_sync.files import PIECE, Files  # noqa: E402
from luma_connect_sync.hub import HubError, Offline  # noqa: E402

ZONE = "photos-files"
META = {"n": "Beach at Rimini.jpg", "m": "image/jpeg", "t": "2026-07-01T10:00:00+00:00"}


class Cut(Exception):
    """The power goes, here."""


class FilesBase(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.need_fake()
        self.a = self.device("Desktop")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.fa = self.files(self.a)
        self.random = random.Random(7)

    def files(self, device) -> Files:
        return Files(SimpleNamespace(engine=device.engine, account=device.account, settings=lambda: {"enabled": True}))

    def second(self):
        self.b = self.device("Laptop")
        self.joined(self.a, self.b)
        self.fb = self.files(self.b)
        return self.fb

    def photo(self, size: int = 30000) -> tuple[str, Path, bytes]:
        data = b"\xff\xd8\xff Rimini EXIF " + self.random.randbytes(size)
        path = self.root / f"p{self.random.getrandbits(40)}.jpg"
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest(), path, data

    def store(self, files, *photo, **more):
        return files.store(ZONE, photo[0], photo[1], META, **more)

    def hub(self) -> dict:
        return self.fake.accounts[self.account]

    def zone(self) -> dict:
        return self.hub()["zones"][self.a.engine.zone_id(ZONE)]

    def fresh(self, *all_files) -> None:
        for files in all_files:
            files.fetched.clear()
            files.engine.refresh_zones()

    def loads(self, files, photo) -> None:
        target = self.root / f"out{self.random.getrandbits(40)}"
        files.load(ZONE, photo[0], target)
        self.assertEqual(target.read_bytes(), photo[2])


class SendingTests(FilesBase):
    def test_there_and_back_in_every_shape(self) -> None:
        other = self.second()
        for size in (1, 16 * 1024 - 14, 100_000, PIECE - 14, PIECE + 1, 3 * PIECE + 5):
            photo = self.photo(size)
            self.assertTrue(self.store(self.fa, *photo)["stored"])
            self.fresh(other)
            other.listing(ZONE, -1)
            self.loads(other, photo)

    def test_the_hub_holds_nothing_readable(self) -> None:
        photo = self.photo(5000)
        self.store(self.fa, *photo)
        raw = self.fake.everything() + b"".join(self.zone()["blobs"].values())
        for word in (b"Rimini", b"image/jpeg", b"2026-07", photo[0].encode(), photo[2][20:60]):
            self.assertNotIn(word, raw)
        self.assertTrue(self.zone()["bulk"])

    def test_the_same_photo_twice_shares_nothing(self) -> None:
        photo = self.photo(5000)
        self.store(self.fa, *photo)
        before = set(self.zone()["blobs"])
        self.assertEqual(self.store(self.fa, *photo)["sent"], 0)
        self.store(self.fa, *photo, again=True)
        self.assertFalse(before & set(self.zone()["blobs"]), "another upload has other ids, and the old pieces are gone")
        self.assertEqual(len(self.zone()["blobs"]), 1)

    def test_two_devices_at_once(self) -> None:
        other, photo = self.second(), self.photo()
        other.engine.zone(ZONE)
        self.fresh(self.fa, other)
        other._fresh(ZONE)
        self.store(self.fa, *photo)
        self.assertTrue(self.store(other, *photo)["stored"])
        self.assertEqual(len(self.zone()["blobs"]), 1, "the second one's pieces are gone again")
        self.loads(other, photo)

    def test_cut_at_every_request(self) -> None:
        photo = self.photo(2 * PIECE + 100)
        self.fa.engine.zone(ZONE, bulk=True)
        real, cut, done = self.a.hub._send, 0, False
        while not done:
            for after in (False, True):         # the request is lost, or its answer is
                count = 0

                def failing(*args, **kwargs):
                    nonlocal count
                    count += 1
                    if count == cut + 1:
                        if after:
                            real(*args, **kwargs)
                        raise Cut
                    return real(*args, **kwargs)
                fresh = self.files(self.a)
                with mock.patch.object(self.a.hub, "_send", failing):
                    try:
                        self.store(fresh, *photo)
                        done = True
                    except Cut:
                        pass
                if done:
                    break
            cut += 1
            self.assertLess(cut, 40)
        self.fresh(self.fa)
        self.fa.listing(ZONE, -1)
        self.loads(self.fa, photo)
        named = {part[0] for part in self.fa.entry(ZONE, photo[0])["p"]}
        self.assertEqual(named, set(self.zone()["blobs"]), "nothing lies there that no record names")

    def test_a_file_that_changes_meanwhile(self) -> None:
        photo = self.photo()
        photo[1].write_bytes(b"another picture")
        with self.assertRaises(SyncStateError) as caught:
            self.store(self.fa, *photo)
        self.assertEqual(caught.exception.code, "changed")
        self.assertEqual(self.zone()["blobs"], {})

    def test_goes_on_after_its_time(self) -> None:
        photo = self.photo(3 * PIECE)
        rounds = 0
        while not self.store(self.fa, *photo, until=0)["stored"]:
            rounds += 1
        self.assertEqual(rounds, 3)
        self.loads(self.fa, photo)


    def test_loading_goes_on_after_its_time_and_after_a_restart(self) -> None:
        photo, target = self.photo(3 * PIECE), self.root / "slow"
        self.store(self.fa, *photo)
        answer = self.fa.load(ZONE, photo[0], target, 0)
        self.assertEqual((answer["loaded"], answer["done"]), (False, 1))
        with open(target, "r+b") as out:            # written, noted, then lost with the power
            out.seek(100)
            out.write(b"\0" * 5000)
        again, answers = self.files(self.a), []
        while not answers or not answers[-1]["loaded"]:
            answers.append(again.load(ZONE, photo[0], target, 0))
            self.assertLess(len(answers), 12)
        self.assertEqual(target.read_bytes(), photo[2])
        self.assertIn(0, [answer.get("done") for answer in answers], "it noticed, and began anew")
        self.assertEqual(self.fa._note(ZONE, "broken", []), [], "the Hub's copy isn't blamed")

    def test_loading_never_writes_into_a_file_that_isnt_its_own(self) -> None:
        photo, target = self.photo(3 * PIECE), self.root / "slow"
        self.store(self.fa, *photo)
        self.fa.load(ZONE, photo[0], target, 0)
        target.rename(self.root / "moved")
        target.write_bytes(b"mine")
        with self.assertRaises(FileExistsError):
            self.fa.load(ZONE, photo[0], target, 0)
        self.assertEqual(target.read_bytes(), b"mine")

class DeletingTests(FilesBase):
    def some(self, count: int):
        photos = [self.photo(100) for _ in range(count)]
        for photo in photos:
            self.store(self.fa, *photo)
        self.fa.listing(ZONE, -1)
        return photos

    def test_gone_from_the_hub(self) -> None:
        photos = self.some(3)
        self.assertEqual(self.fa.drop(ZONE, [photos[0][0]]), {"deleted": 1})
        self.assertEqual(len(self.zone()["blobs"]), 2)
        self.assertEqual(self.fa.drop(ZONE, [photos[0][0]]), {"deleted": 0})
        self.assertTrue(self.store(self.fa, *photos[0])["stored"], "the same photo may be added again")
        self.loads(self.fa, photos[0])

    def test_many_at_once_and_in_portions(self) -> None:
        photos = self.some(44)
        with self.assertRaises(SyncStateError) as caught:
            self.fa.drop(ZONE, [photo[0] for photo in photos[:30]])
        self.assertEqual(caught.exception.code, "many")
        self.assertEqual(self.fa.drop(ZONE, [photo[0] for photo in photos[:15]])["deleted"], 15)
        with self.assertRaises(SyncStateError):
            self.fa.drop(ZONE, [photo[0] for photo in photos[15:25]])
        self.assertEqual(self.fa.drop(ZONE, [photo[0] for photo in photos[15:25]], asked=True)["deleted"], 10)

    def test_a_wrong_clock_deletes_nothing(self) -> None:
        photo = self.some(1)[0]
        with mock.patch.object(self.a.hub, "clock", lambda: 1000), self.assertRaises(SyncStateError) as caught:
            self.fa.drop(ZONE, [photo[0]])
        self.assertEqual(caught.exception.code, "clock")

    def test_loose_pieces_go_after_a_month(self) -> None:
        self.some(2)
        zone = self.a.engine.zone_id(ZONE)
        blob, _generation, sealed = self.a.engine.seal_blob(zone, b"left by a cut")
        self.a.hub.put_blob(zone, blob, sealed)
        now = self.a.hub.clock()
        for age, left in ((29, 1), (31, 0)):
            with mock.patch.object(self.a.engine, "list_blobs", lambda _z: [{"id": i, "created_at": now - age * 86400000} for i in self.zone()["blobs"]]):
                self.fa._keep(ZONE, "looked", 0)
                self.fa.look_after(ZONE)
            self.assertEqual(blob in self.zone()["blobs"], bool(left))
        self.assertEqual(len(self.fa.listing(ZONE, -1)["items"]), 2)
        self.assertEqual(len(self.zone()["blobs"]), 3, "two photos and the checkpoint's list")


class RemovedDeviceTests(FilesBase):
    """A removed device keeps the keys of its time, and here the Hub helps it."""
    def setUp(self) -> None:
        super().setUp()
        self.photo_a = self.photo()
        self.store(self.fa, *self.photo_a)
        self.second()
        self.fb.listing(ZONE, -1)
        self.key, self.bundle = self.b.engine.key(self.b.engine.zone_id(ZONE), 1), self.b.engine.bundle()
        self.a.account.revoke(self.b.hub.device)
        self.fresh(self.fa)

    def slip_in(self, name: str, value, version: int = 1) -> None:
        zone = self.a.engine.zone_id(ZONE)
        hashed = crypto.record_name(self.bundle.names, zone, name)
        body = {"n": name, "w": self.a.hub.device, "t": 1, **({"d": True} if value is None else {"v": value})}
        sealed = crypto.seal(self.key, zlib.compress(crypto.canonical(body)), crypto.record_ad(self.bundle.account, zone, hashed, 1, version))
        self.hub()["seq"] += 1
        self.zone()["records"][hashed] = {"name": hashed, "version": version, "generation": 1, "seq": self.hub()["seq"], "writer": self.a.hub.device,
                                          "updated_at": 1, "deleted": value is None, "ciphertext": crypto.b64(sealed)}

    def names(self) -> set[str]:
        self.fresh(self.fa)
        return {row["sha256"] for row in self.fa.listing(ZONE, -1)["items"]}

    PLANTED = {"v": 1, "n": "planted.jpg", "m": "", "t": "", "s": 1, "u": "00" * 16, "p": []}

    def test_what_it_adds_and_deletes_afterwards_isnt_used(self) -> None:
        self.assertEqual(self.names(), {self.photo_a[0]})            # read whole under the new key
        self.slip_in("f:" + "ab" * 32, self.PLANTED)
        self.slip_in("f:" + self.photo_a[0], None, 9)
        with self.assertLogs("luma-connect-sync", "WARNING"):
            self.assertEqual(self.names(), {self.photo_a[0]})
        again = self.photo()
        self.slip_in("f:" + again[0], None, 3)
        self.assertTrue(self.store(self.fa, *again)["stored"], "written over what it put in the way")
        self.assertEqual(self.names(), {self.photo_a[0], again[0]})

    def test_what_was_written_before_is_read(self) -> None:
        self.slip_in("f:" + "ab" * 32, self.PLANTED)
        self.assertIn("ab" * 32, self.names(), "not read whole since the key was replaced: it may be from before")


class LyingHubTests(FilesBase):
    def test_swapped_repeated_and_damaged_pieces(self) -> None:
        photo, other = self.photo(3 * PIECE), self.photo(3 * PIECE)
        self.store(self.fa, *photo)
        self.store(self.fa, *other)
        blobs = self.zone()["blobs"]
        first, second = (part[0] for part in self.fa.entry(ZONE, photo[0])["p"][:2])
        foreign = self.fa.entry(ZONE, other[0])["p"][0][0]
        whole = dict(blobs)
        for change in ({first: whole[second], second: whole[first]}, {second: whole[first]}, {first: whole[foreign]},
                       {first: whole[first][:-1]}, {first: whole[first][:100] + bytes([whole[first][100] ^ 1]) + whole[first][101:]}):
            blobs.update(whole)
            blobs.update(change)
            target = self.root / "never"
            with self.assertRaises(SyncStateError) as caught:
                self.fa.load(ZONE, photo[0], target)
            self.assertEqual(caught.exception.code, "broken")
            self.assertFalse(target.exists())
        blobs.update(whole)
        blobs.pop(first)
        with self.assertRaises(SyncStateError):
            self.fa.load(ZONE, photo[0], self.root / "never")
        self.assertEqual(self.fa.listing(ZONE, -1)["broken"], [photo[0]])
        self.store(self.fa, *photo, again=True)
        self.fa.mended(ZONE, photo[0])
        self.loads(self.fa, photo)

    def test_the_record_of_another_photo(self) -> None:
        one, two = self.photo(), self.photo()
        self.store(self.fa, *one)
        self.store(self.fa, *two)
        records, names = self.zone()["records"], self.a.engine.bundle().names
        a, b = (crypto.record_name(names, self.a.engine.zone_id(ZONE), f"f:{photo[0]}") for photo in (one, two))
        records[a], records[b] = {**records[b], "name": a}, {**records[a], "name": b}
        other = self.second()
        self.assertEqual(other.listing(ZONE, -1)["items"], [], "neither opens under the other's name")

    def test_another_device_couldnt_fetch_it_so_whoever_has_it_sends_it_again(self) -> None:
        photo = self.photo()
        self.store(self.fa, *photo)
        fb = self.second()
        self.fa.answer_joins()
        fb.listing(ZONE, -1)
        self.zone()["blobs"].pop(self.fa.entry(ZONE, photo[0])["p"][0][0])       # sworn to be there, and gone
        with self.assertRaises(SyncStateError):
            fb.load(ZONE, photo[0], self.root / "out")
        self.fresh(self.fa)
        self.assertEqual(self.fa.listing(ZONE, -1)["broken"], [photo[0]], "today, not when its day in the month comes")
        self.store(self.fa, *photo, again=True)
        self.fa.mended(ZONE, photo[0])
        self.assertEqual(self.fa.listing(ZONE, -1)["broken"], [], "sent once")
        self.fresh(fb)
        fb.listing(ZONE, -1)
        self.loads(fb, photo)
        self.assertEqual(fb.listing(ZONE, -1)["broken"], [])

    def test_checking_the_whole_library(self) -> None:
        photos = [self.photo(size) for size in (100, 40000, PIECE + 5)]
        for photo in photos:
            self.store(self.fa, *photo)
        self.assertEqual(self.fa.check(ZONE), (3, []))
        self.zone()["blobs"].pop(self.fa.entry(ZONE, photos[1][0])["p"][0][0])
        self.assertEqual(self.fa.check(ZONE), (2, [photos[1][0]]))

    def test_pieces_dropped_after_they_were_taken(self) -> None:
        photo = self.photo()
        put = self.a.hub.put_blob

        def dropping(zone, blob, sealed):
            put(zone, blob, sealed)
            self.zone()["blobs"].pop(blob)
        with mock.patch.object(self.a.hub, "put_blob", dropping), self.assertRaises(SyncStateError):
            self.store(self.fa, *photo)
        self.assertIsNone(self.fa.entry(ZONE, photo[0]), "no record without its pieces")
        self.assertTrue(self.store(self.fa, *photo)["stored"])

    def newcomer(self, back: bool, answer: bool = True):
        photos = [self.photo(200) for _ in range(4)]
        for photo in photos[:2]:
            self.store(self.fa, *photo)
        self.fa.listing(ZONE, -1)
        earlier = copy.deepcopy(self.zone())
        for photo in photos[2:]:
            self.store(self.fa, *photo)
        self.fa.drop(ZONE, [photos[0][0]])
        self.b = self.device("Laptop")
        self.joined(self.a, self.b)
        other = self.files(self.b)
        self.fresh(self.fa)
        if answer:
            self.fa.look_after(ZONE)
        if back:                                # yesterday's records and pieces, with today's checkpoint
            seen = {name: row for name, row in self.zone()["records"].items() if name not in earlier["records"] and
                    name == crypto.record_name(self.a.engine.bundle().names, self.a.engine.zone_id(ZONE), "seen:" + self.a.hub.device)}
            self.zone()["records"] = {**earlier["records"], **seen}
            self.zone()["blobs"].update(earlier["blobs"])
        return other, photos

    def test_a_new_device_shown_yesterday(self) -> None:
        other, photos = self.newcomer(back=True)
        listing = other.listing(ZONE, -1)
        self.assertEqual((listing["complete"]["ok"], listing["complete"]["why"]), (False, "older"))
        with self.assertRaises(SyncStateError) as caught:
            other.drop(ZONE, [photos[1][0]])
        self.assertEqual(caught.exception.code, "incomplete")

    def test_a_new_device_shown_today(self) -> None:
        other, photos = self.newcomer(back=False)
        listing = other.listing(ZONE, -1)
        self.assertTrue(listing["complete"]["ok"])
        self.assertEqual({row["sha256"] for row in listing["items"]}, {photo[0] for photo in photos[1:]})

    def test_an_approver_that_never_answers(self) -> None:
        self.store(self.fa, *self.photo())
        fb = self.second()
        self.assertEqual(fb.listing(ZONE, -1)["complete"], {"ok": False, "why": "waiting"})
        with mock.patch.object(files_module.time, "time", lambda real=files_module.time.time: real() + 15 * 86400):
            self.assertTrue(fb.complete(ZONE)["ok"], "it is gone for good: not for ever")
            self.assertFalse(self.files(self.b).complete(ZONE).get("count"))

    def test_answered_without_photos_being_asked_for(self) -> None:
        self.store(self.fa, *self.photo())
        fb = self.second()
        self.fa.answer_joins()
        self.assertTrue(fb.listing(ZONE, -1)["complete"]["ok"])

    def test_after_a_restart_no_app_asked_for_the_other_zone_yet(self) -> None:
        self.store(self.fa, *self.photo())
        self.a.engine.save("photos-library", "p:1", {"v": 1})
        fb = self.second()
        self.fa.answer_joins()
        self.b.engine.refuses = lambda label, name="": files_module.device_data.type_of(label, name) or ""       # as the service's
        with mock.patch.object(files_module.device_data, "RECORD_ZONES", {ZONE}):
            self.assertTrue(self.files(self.b).listing(ZONE, -1)["complete"]["ok"])

    def test_a_new_device_told_nothing(self) -> None:
        other, _photos = self.newcomer(back=False, answer=False)
        self.assertEqual(other.complete(ZONE), {"ok": False, "why": "waiting"})
        self.fa.look_after(ZONE)
        self.fresh(other)
        other.listing(ZONE, -1)
        self.assertTrue(other.complete(ZONE)["ok"])

    def test_yesterdays_checkpoint_isnt_for_this_join(self) -> None:
        """The Hub keeps back the approver's answer and shows the checkpoint it left the day before."""
        self.store(self.fa, *self.photo(200))
        self.fa.look_after(ZONE)
        self.assertTrue(any(name.startswith("seen:") for name in self.a.engine.all(ZONE)))
        other = self.second()
        self.assertEqual(other.complete(ZONE), {"ok": False, "why": "waiting"})


class MoveTests(FilesBase):
    def readable(self, count: int, size: int = 3000, **more):
        photos = [self.photo(size) for _ in range(count)]
        self.hub().setdefault("photos", {}).update({sha: {"name": META["n"], "size": len(data), "mime": META["m"], "taken_at": META["t"],
                                                          "hidden": False, "bytes": data, **more} for sha, _path, data in photos})
        return photos

    def finish(self, files, **more) -> dict:
        for _ in range(60):
            files.leased = -files_module.LEASE
            state = files.move(ZONE, {}, set(), **more)
            if state["state"] == "sealed":
                return state
        self.fail(f"not finished: {state}")

    def test_everything_moves(self) -> None:
        photos = self.readable(5) + self.readable(1, 2 * PIECE)
        hidden = self.readable(1, hidden=True)
        deleted = self.readable(1)[0]
        state = self.fa.move(ZONE, {photos[0][0]: str(photos[0][1]), photos[1][0]: "/nowhere"}, {deleted[0]})
        self.assertEqual((state["state"], state["left"]), ("sealed", 0))
        self.assertEqual(self.hub()["photos"], {})
        items = {row["sha256"]: row for row in self.fa.listing(ZONE, -1)["items"]}
        self.assertEqual(set(items), {photo[0] for photo in photos + hidden})
        self.assertTrue(items[hidden[0][0]]["kept"])
        self.assertEqual(state["brought"], [hidden[0][0]], "no device had it: it wants its album")
        self.assertEqual(self.fa.in_album(ZONE, {hidden[0][0]})["brought"], [])
        self.assertEqual(items[photos[0][0]]["name"], META["n"])
        for photo in photos + hidden:
            self.loads(self.fa, photo)
        self.assertEqual([path.name for path in (self.a.local.path.parent).glob("moving-*")], [])

    def test_in_the_trash_isnt_only_on_the_server(self) -> None:
        trashed = self.readable(1, hidden=True)[0][0]
        state = self.fa.move(ZONE, {}, set(), trashed={trashed})
        self.assertEqual((state["state"], state["brought"]), ("sealed", []))
        self.assertNotIn("kept", self.fa.listing(ZONE, -1)["items"][0])

    def test_a_damaged_one_stops_nothing_and_stays(self) -> None:
        photos = self.readable(6)
        bad = sorted(sha for sha, _path, _data in photos)[1]
        self.hub()["photos"][bad]["bytes"] = b"x" * 3000
        state = self.fa.move(ZONE, {}, set())
        self.assertEqual((state["state"], state["left"], state["damaged"]), ("moving", 1, 1))
        self.assertEqual(list(self.hub()["photos"]), [bad])
        self.assertEqual(self.fa.move(ZONE, {}, set())["damaged"], 1)
        path = next(path for sha, path, _data in photos if sha == bad)
        self.assertEqual(self.fa.move(ZONE, {bad: str(path)}, set())["state"], "sealed", "a device that has it mends it")

    def test_cut_at_every_request_and_never_neither(self) -> None:
        photos = self.readable(2, PIECE + 50)
        real, cut = self.a.hub._send, 0
        pending = True
        while pending:
            for after in (False, True):
                count = 0

                def failing(*args, **kwargs):
                    nonlocal count
                    count += 1
                    if count == cut % 23 + 1:
                        if after:
                            real(*args, **kwargs)
                        raise Cut
                    return real(*args, **kwargs)
                files = self.files(self.a)
                files.fetched.clear()
                with mock.patch.object(self.a.hub, "_send", failing):
                    try:
                        pending = files.move(ZONE, {}, set())["state"] != "sealed"
                    except (Cut, SyncStateError):
                        pass
                # Whoever looks now finds every photo: readable, or whole and sealed.
                looker = self.files(self.a)
                looker.listing(ZONE, -1)
                for photo in photos:
                    if photo[0] not in self.hub()["photos"]:
                        looker.read(ZONE, photo[0])
                if not pending:
                    break
            cut += 1
            self.assertLess(cut, 60)

    def test_a_hub_that_breaks_the_copy_keeps_the_readable_one(self) -> None:
        photo = self.readable(1)[0]
        put = self.a.hub.put_blob
        with mock.patch.object(self.a.hub, "put_blob", lambda zone, blob, sealed: put(zone, blob, sealed[:-1] + bytes([sealed[-1] ^ 1]))):
            self.fa.move(ZONE, {}, set())
        self.assertIn(photo[0], self.hub()["photos"])
        self.finish(self.files(self.a))
        self.loads(self.fa, photo)

    def test_a_damaged_readable_one_stays(self) -> None:
        photo = self.readable(1)[0]
        self.hub()["photos"][photo[0]]["bytes"] = b"x" * len(photo[2])
        self.assertEqual(self.fa.move(ZONE, {}, set())["state"], "moving")
        self.assertIn(photo[0], self.hub()["photos"])
        self.assertIsNone(self.fa.entry(ZONE, photo[0]))

    def test_waits_for_older_devices_but_not_for_ever(self) -> None:
        self.readable(1)
        self.hub()["photo_state"] = {"state": "open", "ready": set(), "old": {"old-laptop"}}
        state = self.fa.move(ZONE, {}, set())
        self.assertEqual((state["state"], state["closed"], state["waiting"]), ("open", False, ["old-laptop"]))
        self.fa._keep(ZONE, "could_move", self.fa._note(ZONE, "could_move") - 15 * 86400)
        self.assertEqual(self.finish(self.fa)["state"], "sealed")

    def test_nothing_begins_and_no_time_runs_until_the_hub_offers_it(self) -> None:
        self.readable(1)
        self.hub()["photo_state"] = {"state": "open", "ready": set(), "old": set(), "offered": False}
        state = self.fa.move(ZONE, {}, set(), now=True)
        self.assertEqual((state["state"], state["closed"], state["offered"]), ("open", False, False))
        self.assertIsNone(self.fa._note(ZONE, "could_move"))
        self.hub()["photo_state"]["offered"] = True
        self.assertEqual(self.finish(self.fa)["state"], "sealed")
        self.hub()["photo_state"]["offered"] = False
        self.assertTrue(self.fa.move_state(ZONE)["closed"], "and never back")

    def test_waits_until_somebody_has_kept_the_recovery_key(self) -> None:
        self.readable(1)
        self.hub()["photo_state"] = {"state": "open", "ready": set(), "old": set()}
        self.a.engine.local.put("recovery_later", True)
        self.assertEqual(self.fa.move(ZONE, {}, set(), now=True)["key"], "later")
        self.assertIsNone(self.fa._note(ZONE, "could_move"), "no time runs")
        fb = self.second()
        self.assertEqual(fb.move(ZONE, {}, set(), now=True)["key"], "later", "the other device knows it too")
        self.b.engine.local.put("recovery_saved_at", 1)
        self.assertEqual(self.finish(fb)["state"], "sealed", "kept on any of them")
        self.assertFalse(self.fa._key_later(ZONE))

    def test_a_device_that_just_came_isnt_told_to_send_readable(self) -> None:
        self.readable(1)
        self.finish(self.fa)
        fb = self.second()
        self.hub()["photo_state"].update(state="open", offered=False)
        self.assertTrue(fb.move_state(ZONE)["closed"])
        self.assertTrue(self.fa.move_state(ZONE)["closed"])

    def test_a_hub_from_before_changes_nothing(self) -> None:
        real = self.a.hub.get

        def get(path, *more, **how):
            if path.startswith("photos/"):
                raise HubError(404, "no")
            return real(path, *more, **how)
        with mock.patch.object(self.a.hub, "get", side_effect=get):
            state = self.fa.move_state(ZONE)
        self.assertEqual((state["offered"], state["closed"]), (False, False))

    def test_reading_back_in_portions(self) -> None:
        photo = self.readable(1, 3 * PIECE)[0]
        got, real = [], self.a.engine.get_blob
        with mock.patch.object(self.a.engine, "get_blob", side_effect=lambda zone, blob: got.append(blob) or real(zone, blob)):
            for _ in range(60):
                self.fa.leased = -files_module.LEASE
                if self.fa.move(ZONE, {photo[0]: str(photo[1])}, set(), seconds=0)["state"] == "sealed":
                    break
        self.assertEqual(len(self.hub()["photos"]), 0)
        self.assertEqual(len(got), len(set(got)), "no piece is fetched twice")
        self.loads(self.fa, photo)

    def test_the_hub_cant_open_it_again(self) -> None:
        self.readable(1)
        self.finish(self.fa)
        self.hub()["photo_state"]["state"] = "open"
        self.assertTrue(self.fa.move_state(ZONE)["closed"])
        # nor by answering "open" from the start, to an account that never had readable ones
        self.hub()["photo_state"] = {"state": "open", "ready": set(), "old": {"x"}}
        fresh = self.second()
        self.assertTrue(fresh.move_state(ZONE)["closed"])

    def test_two_devices_moving(self) -> None:
        photos = self.readable(3)
        other = self.second()
        self.fa._zone(ZONE)
        self.assertTrue(self.fa._lease(ZONE))
        self.fresh(other)
        self.assertTrue(other.move(ZONE, {}, set()).get("elsewhere"))
        self.finish(self.fa)
        self.fresh(other)
        other.listing(ZONE, -1)
        for photo in photos:
            self.loads(other, photo)


if __name__ == "__main__":
    unittest.main()
