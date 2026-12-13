#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Two Luma accounts on one device: A, then B, then A again. Nothing of one reaches the other, nothing one
lacks reads as a deletion, and A goes on where it stopped. The whole photos pass of connect_sync runs, records
and files, against a fake Hub of several accounts; the records come from a fake service and, where its source
names accounts, from luma-connect-sync's own code."""
from __future__ import annotations

from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from connect_photo_library_unit import Device, png  # noqa: E402
from connect_records_fake import FakeAccount, RealAccounts, Service, sync_source  # noqa: E402
from prairie_apps import connect_photo_library as cpl  # noqa: E402
from prairie_apps import connect_photo_owner as owner  # noqa: E402
from prairie_apps import connect_sync as sync  # noqa: E402
from prairie_apps.photos_adjustments import AdjustmentStore  # noqa: E402
from prairie_apps.photos_backend import PhotoLibrary  # noqa: E402

HUB = "https://hub.test"


def sha_of(seed: int) -> str:
    return hashlib.sha256(png(seed)).hexdigest()


class FilesHub:
    """The Hub's photo files for several accounts, told apart by the device token."""

    def __init__(self) -> None:
        self.tokens: dict[str, str] = {}                   # token -> account
        self.items: dict[str, dict[str, dict]] = {}        # account -> sha -> item
        self.manifests: dict[str, set[str]] = {}           # token -> what that device says it holds
        self.offline = False
        self.named = True
        self.waits = iter(())           # what each long-poll of the watch answers (a number, or a call that does)

    def files(self, account: str) -> dict[str, dict]:
        return self.items.setdefault(account, {})

    def add(self, account: str, seed: int) -> None:
        self.files(account)[sha_of(seed)] = {"sha256": sha_of(seed), "name": f"photo-{seed}.png", "size": len(png(seed)),
                                             "mime": "image/png", "taken_at": "2026-01-01T00:00:00+00:00", "bytes": png(seed)}

    def _account(self, token: str) -> str:
        if self.offline:
            raise sync.ConnectError("The hub can't be reached.")
        return self.tokens[token]

    def get_json(self, url, *, token="", timeout=None):
        account = self._account(token)
        if url.endswith("/api/hub/sync/account"):
            return {"account": {"id": account, "name": "Example"} if self.named else {"name": "Example"}}
        if "/sync/v1/wait" in url:
            answer = next(self.waits)
            return {"seq": answer() if callable(answer) else answer}
        if "/sync/events" in url:
            return {"revision": 1}
        if url.endswith("/sync/photos"):
            return {"items": [{key: value for key, value in item.items() if key != "bytes"}
                              for item in self.files(account).values()]}
        raise AssertionError(url)

    def post_json(self, url, payload, *, token=""):
        account = self._account(token)
        assert url.endswith("/photos/manifest"), url
        self.manifests[token] = {item["sha256"] for item in payload["items"]}
        files = self.files(account)
        missing = [item["sha256"] for item in payload["items"] if item["sha256"] not in files]
        for item in payload["items"]:
            files.setdefault(item["sha256"], dict(item))
        return {"missing": missing}

    def put_file(self, url, path, size, *, token=""):
        self.files(self._account(token))[url.rsplit("/", 1)[1]]["bytes"] = Path(path).read_bytes()
        return {}

    def download(self, url, destination, *, token=""):
        Path(destination).write_bytes(self.files(self._account(token))[url.rsplit("/", 1)[1]]["bytes"])


class Shared(Device):
    """The device two accounts use: everything goes through connect_sync's own photos pass."""

    def __init__(self, root: Path, files: FilesHub, seeds=()) -> None:
        self.files = files
        self.identity = None
        super().__init__(root, "shared", FakeAccount("unused"), seeds)
        self.zone.close()
        for path in (self.home / ".local/share/luma/connect").glob("photos-library-*"):
            path.unlink()
        self.service = Service(device="shared")
        self.state = {}

    def sign_in(self, account, *, signal: bool = True) -> None:
        """What Connect does: another registration; a sign-out before it, as the person would."""
        if self.identity is not None:
            self.sign_out()
        self.register(account)
        self.service.sign_in(account, signal)

    def register(self, account) -> None:
        self.identity = sync.DeviceIdentity(str(uuid.uuid4()), uuid.uuid4().hex, HUB, "Desktop", "")
        self.files.tokens[self.identity.token] = account.name
        sync.save_identity(self.identity, self.env)

    def sign_out(self) -> None:
        http = mock.Mock()
        with mock.patch("prairie_apps.connect_services.disconnect_calendar", return_value="no calendar"), \
                mock.patch("prairie_apps.connect_services.stop_units"), \
                mock.patch("prairie_apps.connect_messages.forget_cloud_history", create=True):
            sync.sign_out(environment=self.env, http=http, out=io.StringIO())
        self.identity = None

    def sync(self, **kwargs) -> str:
        """One pass of connect_sync for photos. Raises the first problem, as a push does."""
        self.catalog.scan_source(self.source.id)
        out, problems = io.StringIO(), []
        state = sync._load_state(self.env)
        with mock.patch.object(cpl, "RecordsClient", self.service.client):
            sync._sync_shared(identity=self.identity, address=HUB, http=self.files, state=state,
                              scope=f"{HUB}|{self.identity.device_id}", environment=self.env, stream=out, problems=problems,
                              only=frozenset({"photos"}), **kwargs)
        self.problems = problems
        if problems:
            raise problems[0]
        return out.getvalue()

    def library(self) -> dict:
        """What the person has here: every file and everything the Photos catalog says."""
        files = {str(path.relative_to(self.home)): path.read_bytes() for folder in (self.pictures, self.home / ".local/share/Trash/files")
                 for path in folder.rglob("*") if path.is_file()}
        with closing(sqlite3.connect(self.catalog.database)) as connection:
            rows = {table: sorted(map(repr, connection.execute(query))) for table, query in {
                "assets": "SELECT id,favorite,caption,place FROM assets", "copies": "SELECT id,asset_id,trashed FROM copies",
                "albums": "SELECT id,name FROM albums", "members": "SELECT album_id,asset_id,position FROM album_assets",
                "edits": "SELECT key,value FROM metadata WHERE key LIKE 'photos.adjustments.%'"}.items()}
        return {"files": files, **rows}

    def choice(self) -> bool:
        return owner.choice_open(self.env)


class Accounts:
    """The scenarios; the records' side is the subclass's."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.files = FilesHub()
        self.a, self.b = self.account("a"), self.account("b")
        self.device = Shared(self.root, self.files, range(1, 7))

    def other(self, name: str, account, seeds) -> Device:
        """Another device of one account only."""
        return Device(self.root, name, account, seeds)

    def trash(self, device: Device, seed: int) -> None:
        device.catalog.trash_copy(device.copy_of(seed), Path(device.env["XDG_DATA_HOME"]))

    def names(self, device: Device) -> set[str]:
        return {album.name for album in device.catalog.albums()}

    def states(self, account) -> dict[str, dict]:
        return {sha: st for name, (_version, value) in account.everything().items() if name.startswith("p:") and value
                for sha, st in value.items()}

    def apart(self) -> None:
        """No album, photo state or file of one account in the other."""
        a, b = self.a.everything(), self.b.everything()
        self.assertEqual({n for n in a if n.startswith("a:")} & {n for n in b if n.startswith("a:")}, set())

    def begin(self):
        """A with an album, a favourite, an edit and a deletion, on this device and another; B with its own device."""
        self.device.sign_in(self.a)
        album = self.device.catalog.create_album("A trip")
        self.device.catalog.add_to_album(album.id, [self.device.asset(1), self.device.asset(2)])
        self.device.catalog.set_favorite(self.device.asset(1), True)
        AdjustmentStore(self.device.catalog.database).update(self.device.asset(2), {"e": 10})
        self.trash(self.device, 6)
        self.device.sync()
        a2 = self.other("a2", self.a, range(1, 7))
        a2.sync()
        self.assertTrue(a2.trashed(6))
        self.assertEqual(self.names(a2), {"A trip"})
        # B has photo 3 and 4 too: 3 in its Trash, 4 a favourite, 1 emptied, and its own photo 50.
        b2 = self.other("b2", self.b, (1, 3, 4, 50))
        theirs = b2.catalog.create_album("B home")
        b2.catalog.add_to_album(theirs.id, [b2.asset(4), b2.asset(50)])
        b2.catalog.set_favorite(b2.asset(4), True)
        self.trash(b2, 3)
        self.trash(b2, 1)
        b2.sync()
        (Path(b2.env["XDG_DATA_HOME"]) / "Trash/files/photo-1.png").unlink()
        b2.sync()
        self.assertIn("x", self.states(self.b)[sha_of(1)])
        self.files.add(self.b.name, 4)
        self.files.add(self.b.name, 50)
        return album, a2, b2

    def test_a_then_b_then_a(self):
        album, a2, b2 = self.begin()
        # Done under A, not sent yet.
        self.device.catalog.rename_album(album.id, "A trip 2")
        self.device.catalog.set_metadata(self.device.asset(4), caption="A's words")
        self.trash(self.device, 5)
        here, of_b, files_of_b = self.device.library(), self.b.everything(), dict(self.files.files(self.b.name))

        self.device.sign_in(self.b)
        for _ in range(2):
            line = self.device.sync()
        self.assertIn("another Luma account", line)
        self.assertTrue(self.device.choice(), "that a choice is open is remembered")
        self.assertEqual(self.b.everything(), of_b, "no record of A's went to B")
        self.assertEqual(self.files.files(self.b.name), files_of_b, "no file either")
        self.assertNotIn(self.device.identity.token, self.files.manifests, "B isn't told what is here")
        self.assertEqual(self.device.library(), here, "B's deletions, albums and favourites change nothing here")
        b2.sync()
        self.assertFalse(b2.trashed(4))
        self.assertEqual(self.names(b2), {"B home"})

        # A's other device goes on meanwhile.
        a2.catalog.set_metadata(a2.asset(3), caption="From the other device")
        self.trash(a2, 2)
        a2.catalog.create_album("A later")
        a2.sync()

        self.device.sign_in(self.a)
        self.device.sync()
        self.assertFalse(self.device.choice())
        a2.sync()
        self.assertEqual(self.names(a2), {"A trip 2", "A later"}, "the rename waited and went")
        self.assertEqual(a2.record(4).caption, "A's words")
        self.assertTrue(a2.trashed(5))
        self.assertEqual(self.names(self.device), {"A trip 2", "A later"})
        self.assertEqual(self.device.record(3).caption, "From the other device")
        self.assertTrue(self.device.trashed(2))
        for seed in (1, 3, 4):
            self.assertFalse(self.device.trashed(seed), f"photo {seed} is B's to delete on B's devices only")
            self.assertNotIn("t", self.states(self.a).get(sha_of(seed), {}))
        self.assertFalse(self.device.record(4).favorite)
        self.assertEqual(AdjustmentStore(a2.catalog.database).load(a2.asset(2)), {"e": 10})
        # No duplicates, nothing brought back, nothing of B's.
        before = self.device.library()
        self.device.sync()
        self.assertEqual(self.device.library(), before)
        self.assertEqual(sorted(path.name for path in self.device.pictures.rglob("*.png")),
                         ["photo-1.png", "photo-3.png", "photo-4.png"])
        self.assertNotIn(sha_of(50), self.files.files(self.a.name))
        self.apart()

    def test_a_switch_at_every_call(self):
        """B signs in just before or during each call of a pass that fetches and pushes; A comes back and ends it."""
        for when in ("at", "after"):
            for number in range(1, 40):
                with self.subTest(when=when, call=number):
                    self.setUp()
                    if not self.one_switch(when, number):
                        self.assertGreater(number, 5, "the pass made enough calls to be worth it")
                        break
            else:
                self.fail("never ran out of calls")

    def one_switch(self, when: str, number: int) -> bool:
        album, a2, _b2 = self.begin()
        a2.catalog.set_metadata(a2.asset(3), caption="Fetched")
        for name in ("One", "Two", "Three"):
            a2.catalog.create_album(name)
        a2.sync()
        self.device.catalog.create_album("Pushed")
        self.device.catalog.set_favorite(self.device.asset(5), True)
        self.trash(self.device, 4)
        of_b, files_of_b = self.b.everything(), dict(self.files.files(self.b.name))
        switched = []

        def switch():
            switched.append(True)
            # Connect replaces the registration, the service follows it: the pass under way still holds A's.
            kept = self.device.identity
            self.device.register(self.b)
            self.device.service.sign_in(self.b)
            self.device.identity, self.b_identity = kept, self.device.identity

        self.device.service.calls = 0
        getattr(self.device.service, when)[number] = switch
        try:
            self.device.sync()
        except sync.ConnectError:
            pass
        self.device.service.at.clear(), self.device.service.after.clear()
        if not switched:
            return False
        self.device.identity = self.b_identity
        here = self.device.library()
        self.device.sync()
        self.assertEqual(self.device.library(), here)
        self.assertEqual(self.b.everything(), of_b)
        self.assertEqual(self.files.files(self.b.name), files_of_b)
        self.device.sign_in(self.a)
        self.device.sync()
        a2.sync()
        for device in (self.device, a2):
            self.assertEqual(self.names(device), {"A trip", "One", "Two", "Three", "Pushed"})
            self.assertTrue(device.trashed(4))
            self.assertTrue(device.trashed(6))
            self.assertTrue(device.record(5).favorite)
            self.assertEqual(device.record(3).caption, "Fetched")
            self.assertEqual([seed for seed in range(1, 7) if not device.trashed(seed)], [1, 2, 3, 5])
            self.assertEqual(device.members(album.id), ["photo-1.png", "photo-2.png"])
        self.apart()
        return True

    def test_the_service_restarts_at_every_call(self):
        """AccountChanged on each call in turn, and the account is the same: the pass starts over and ends."""
        for number in range(1, 40):
            with self.subTest(call=number):
                self.setUp()
                _album, a2, _b2 = self.begin()
                a2.catalog.create_album("Fetched")
                a2.sync()
                self.device.catalog.create_album("Pushed")
                self.trash(self.device, 4)
                restarted = []
                self.device.service.calls = 0
                self.device.service.at[number] = lambda: (restarted.append(True), self.device.service.restart())
                self.device.sync()
                if not restarted:
                    self.assertGreater(number, 5)
                    break
                a2.sync()
                self.assertEqual(self.names(a2), {"A trip", "Fetched", "Pushed"})
                self.assertEqual(self.names(self.device), {"A trip", "Fetched", "Pushed"})
                self.assertTrue(a2.trashed(4))
        else:
            self.fail("never ran out of calls")

    def test_offline_when_the_other_account_signs_in(self):
        album, a2, _b2 = self.begin()
        self.device.catalog.rename_album(album.id, "Renamed offline")
        here, of_b = self.device.library(), self.b.everything()
        self.files.offline = self.device.service.offline = True
        with self.assertRaises(sync.ConnectError):
            self.device.sync()
        self.device.sign_in(self.b)
        with self.assertRaises(sync.ConnectError):
            self.device.sync()
        self.assertEqual(self.device.library(), here)
        self.files.offline = self.device.service.offline = False
        self.device.sync()
        self.assertEqual((self.device.library(), self.b.everything()), (here, of_b))
        self.files.offline = self.device.service.offline = True
        self.device.sign_in(self.a)
        with self.assertRaises(sync.ConnectError):
            self.device.sync()
        self.files.offline = self.device.service.offline = False
        self.device.sync()
        a2.sync()
        self.assertEqual(self.names(a2), {"Renamed offline"})

    def test_one_connection_asking_never_lets_another_write(self):
        """The watch's long-lived zone is A's; a push of the same process has already asked for B."""
        _album, _a2, _b2 = self.begin()
        of_b = self.b.everything()
        for signal in (True, False):
            watch = None
            self.device.service.sign_in(self.a)
            watch = cpl.Zone(self.device.env, client=self.device.service.client())
            watch.fetch()
            self.device.service.sign_in(self.b, signal=signal)
            cpl.Zone(self.device.env, client=self.device.service.client()).close()
            for work in (lambda: watch.save("a:of-a", {"n": "A's"}), watch.fetch, lambda: watch.save("a:of-a", None)):
                with self.assertRaises(cpl.AccountChanged):
                    work()
            self.assertEqual(self.b.everything(), of_b)
            watch.open()
            self.assertEqual({name for name in watch.names() if name not in of_b}, set(), "B's own copy")
            watch.fetch()
            self.assertEqual({name for name in watch.names() if name.startswith("a:")}, {name for name in of_b if name.startswith("a:")})

    def test_the_watch_follows_the_zone_of_its_own_sign_in_only(self):
        import threading
        _album, a2, _b2 = self.begin()
        stop = threading.Event()

        def wakes(*waits):
            self.files.waits = iter(waits)
            with mock.patch.object(cpl, "RecordsClient", self.device.service.client), \
                    mock.patch.object(sync, "WATCH_COALESCE_SECONDS", 0), mock.patch("sys.stderr", io.StringIO()):
                sync._zone_wakes(self.device.env, f"{HUB}|{self.device.identity.device_id}", io.StringIO(), stop,
                                 http=self.files, address=HUB, token=self.device.identity.token)

        def moved(work):
            def answer():
                work()
                return 2
            return answer

        def end():
            stop.set()
            return 2
        a2.catalog.create_album("While it waited")
        wakes(1, moved(lambda: (a2.sync(), self.device.service.restart())), end)
        self.assertEqual(self.names(self.device), {"A trip", "While it waited"}, "the service restarted: it starts over")
        stop.clear()
        of_b = self.b.everything()
        self.device.catalog.create_album("Not sent")
        here = self.device.library()
        identity = self.device.identity

        def another():
            self.device.register(self.b)
            self.device.service.sign_in(self.b)
            self.device.identity = identity
        wakes(1, moved(another))        # ends by itself: asking again would run out of answers
        self.assertEqual(self.device.library(), here)
        self.assertEqual(self.b.everything(), of_b)

    def test_an_emptied_library_is_the_next_accounts_and_deletes_nothing(self):
        _album, a2, b2 = self.begin()
        self.empty()
        self.device.sign_in(self.b)
        self.device.sync()
        self.device.catalog.scan_source(self.device.source.id)
        self.device.sync()
        self.assertFalse(self.device.choice())
        self.assertEqual(self.names(self.device), {"B home"}, "nothing of A's was left: it is B's library now")
        self.assertEqual({path.name for path in self.device.pictures.rglob("*.png")}, {"photo-4.png", "photo-50.png"})
        # A is the other account now; then the library is emptied again and is A's.
        self.device.sign_in(self.a)
        of_a, of_b = self.a.everything(), self.b.everything()
        self.assertIn("another Luma account", self.device.sync())
        self.empty()
        self.device.sync()
        self.device.sync()
        a2.sync()
        self.assertEqual(self.names(a2), {"A trip"}, "an album A has and this library lost under B is no deletion")
        self.assertEqual(self.names(self.device), {"A trip"})
        self.assertEqual([seed for seed in range(1, 7) if not a2.trashed(seed)], [1, 2, 3, 4, 5])
        self.assertEqual(self.a.everything(), of_a)
        self.assertEqual(self.b.everything(), of_b)
        b2.sync()
        self.assertEqual(self.names(b2), {"B home"})

    def empty(self) -> None:
        for path in list(self.device.pictures.rglob("*.png")):
            path.unlink()
        shutil.rmtree(Path(self.device.env["XDG_DATA_HOME"]) / "Trash", ignore_errors=True)
        with closing(sqlite3.connect(self.device.catalog.database)) as connection:
            for table in ("album_assets", "albums", "copies", "assets"):
                connection.execute(f"DELETE FROM {table}")
            connection.commit()

    def test_a_library_out_of_reach_is_not_an_empty_one(self):
        _album, _a2, _b2 = self.begin()
        for suffix in ("", "-wal", "-shm"):
            Path(str(self.device.catalog.database) + suffix).unlink(missing_ok=True)
        shutil.rmtree(Path(self.device.env["XDG_DATA_HOME"]) / "Trash", ignore_errors=True)
        away = self.device.home / "disk"
        self.device.pictures.rename(away)
        self.device.sign_in(self.b)
        for mounted in (False, True):           # no folder; then the empty folder the disk is mounted on
            if mounted:
                self.device.pictures.mkdir()
            why = owner.held(self.device.env, self.device.pictures, account="b-account", records="b-records")
            self.assertTrue(why)
        self.device.pictures.rmdir()
        away.rename(self.device.pictures)
        self.assertNotEqual(owner.held(self.device.env, self.device.pictures, account="b-account"), "", "still A's")


class FakeRecordsTest(Accounts, unittest.TestCase):
    def account(self, name):
        return FakeAccount(f"{name}-{uuid.uuid4().hex}")

    def test_the_same_account_again_brings_no_deleted_photo_back(self):
        """A signs out and in with Sync not joined yet: the files come first, the deletions are known."""
        self.begin()
        self.assertIn(sha_of(6), self.files.files(self.a.name) | {sha_of(6): None})
        self.files.add(self.a.name, 6)
        self.files.add(self.a.name, 9)
        self.device.sign_in(self.a)
        self.device.service.state = "not-member"
        self.device.sync()
        self.assertEqual(sorted(path.name for path in self.device.pictures.rglob("*.png")),
                         [f"photo-{seed}.png" for seed in (1, 2, 3, 4, 5, 9)])

    def test_sync_off_for_the_other_account_changes_nothing_for_the_files(self):
        self.begin()
        self.device.sign_in(self.b)
        self.device.service.state = "not-member"
        self.assertIn("another Luma account", self.device.sync())
        self.assertNotIn(self.device.identity.token, self.files.manifests)

    def test_a_hub_without_account_ids_takes_each_sign_in_for_another(self):
        self.files.named = False
        self.device.service.state = "off"
        self.device.sign_in(self.a)
        self.device.sync()
        self.assertEqual(len(self.files.files(self.a.name)), 6)
        self.device.sign_in(self.b)
        self.assertIn("another Luma account", self.device.sync())
        self.assertEqual(self.files.files(self.b.name), {})

    def test_a_service_that_names_no_account_is_not_used(self):
        self.device.sign_in(self.a)
        self.device.service.names_accounts = False
        self.assertIn("doesn't say which Luma account", self.device.sync())
        self.assertEqual(self.a.writes, 0)
        self.assertEqual(list((self.device.home / ".local/share/luma/connect").glob("photos-library-*")), [])
        self.assertEqual(len(self.files.files(self.a.name)), 6, "the files go as before")

    def test_state_kept_for_all_accounts_before(self):
        """Earlier versions of this kept one file. Its merge base is this account's only when the pass that wrote it
        ran under this registration ("skip"); the copy of the zone in it is read again."""
        self.device.sign_in(self.a)
        folder = self.device.home / ".local/share/luma/connect"
        scope = f"{HUB}|{self.device.identity.device_id}"
        for ours in (True, False):
            for path in folder.glob("photos-library*"):
                path.unlink()
            old = cpl.Mirror(folder / "photos-library.sqlite")
            old.put("library", {"photos": {sha_of(1): {"f": 1}}, "albums": {}, "known": {}})
            old.set_record("a:old", 9, {"n": "Old", "c": ""})
            old.set_token(99)
            old.close()
            sync._save_state({f"{scope}|photos": {"skip": []} if ours else {}}, self.device.env)
            zone = cpl.Zone(self.device.env, client=self.device.service.client())
            self.assertEqual((zone.names(), zone.local.token()), ({}, 0))
            self.assertEqual(owner.held(self.device.env, self.device.pictures, records=zone.account), "")
            cpl._adopt(self.device.env, zone, "skip" in sync._load_state(self.device.env)[f"{scope}|photos"])
            self.assertEqual((zone.get("library") or {}).get("photos"), {sha_of(1): {"f": 1}} if ours else None)
            self.assertFalse((folder / "photos-library.sqlite").exists(), "read once")
            zone.close()

    def test_what_is_kept_names_no_account(self):
        self.begin()
        kept = [path for path in (self.device.home / ".local/share/luma/connect").iterdir() if "photos-library" in path.name]
        self.assertTrue(kept)
        for path in kept:
            self.assertNotIn(self.a.name, path.name)
            self.assertEqual(path.stat().st_mode & 0o077, 0, path.name)

    def test_status_says_a_choice_is_open(self):
        self.begin()
        self.device.sign_in(self.b)
        self.device.sync()

        class Http:
            def get_json(self, url, **_):
                return {"account": {"name": "Example"}, "overview": {"devices": []}}
        row = next(item for item in sync.status(environment=self.device.env, http=Http())["services"] if item["id"] == "photos")
        self.assertTrue(row["choice_open"])


def _bus():
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio
    except (ImportError, ValueError):
        return None
    return Gio if shutil.which("dbus-daemon") else None


BUS_XML = """<node><interface name="org.projectluma.ConnectSync1"><signal name="StateChanged"/></interface>
<interface name="org.projectluma.ConnectSync1.Records">
<method name="GetZone"><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
<method name="FetchChanges"><arg type="s" direction="in"/><arg type="t" direction="in"/><arg type="s" direction="out"/></method>
<method name="Put"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="out"/></method>
</interface></node>"""


@unittest.skipUnless(_bus(), "needs GLib and dbus-daemon")
class BusTest(unittest.TestCase):
    """RecordsClient itself, over a private session bus: whom the service takes it for, and what it hears."""

    def setUp(self):
        import threading
        from gi.repository import Gio, GLib
        self.bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        self.bus.up()
        self.addCleanup(self.bus.down)
        self.side, self.told = FakeAccount("of-a"), {}
        ready = threading.Event()
        loops = []

        def call(_connection, sender, _path, _interface, method, parameters, invocation):
            arguments = parameters.unpack()
            if method == "GetZone":
                self.told[sender] = self.side
            elif self.told.get(sender) is not self.side:
                invocation.return_dbus_error("org.projectluma.ConnectSync1.Error.AccountChanged", "Ask GetZone.")
                return
            answer = getattr(self.side, {"GetZone": "status", "FetchChanges": "fetch_changes", "Put": "put"}[method])(sender, *arguments)
            invocation.return_value(GLib.Variant("(s)", (json.dumps(answer),)))

        def serve():
            context = GLib.MainContext.new()
            context.push_thread_default()
            flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
            self.server = Gio.DBusConnection.new_for_address_sync(self.bus.get_bus_address(), flags, None, None)
            for interface in Gio.DBusNodeInfo.new_for_xml(BUS_XML).interfaces:
                self.server.register_object(cpl.OBJECT_PATH, interface, call, None, None)
            self.server.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                                  GLib.Variant("(su)", (cpl.BUS_NAME, 0)), None, Gio.DBusCallFlags.NONE, -1, None)
            loops.append(GLib.MainLoop.new(context, False))
            ready.set()
            loops[0].run()
            self.server.close_sync(None)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.assertTrue(ready.wait(10))
        self.addCleanup(lambda: (loops[0].quit(), thread.join(10)))
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        self.env = {"HOME": str(home), "XDG_DATA_HOME": str(home / "data")}
        patch = mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": self.bus.get_bus_address()})
        patch.start()
        self.addCleanup(patch.stop)

    def zone(self):
        zone = cpl.Zone(self.env)
        self.addCleanup(zone.close)
        return zone

    def test_each_zone_is_a_connection_of_its_own(self):
        watch = self.zone()
        self.assertEqual(watch.account, "of-a")
        self.assertTrue(watch.save("a:1", {"n": "A's"})[0])
        first, self.side = self.side, FakeAccount("of-b")
        push = self.zone()
        self.assertEqual(push.account, "of-b")
        with self.assertRaises(cpl.AccountChanged):
            watch.save("a:2", {"n": "A's"})
        self.assertEqual(self.side.records, {}, "what another zone of this process asked doesn't count for this one")
        self.assertEqual(set(first.records), {"a:1"})
        watch.open()
        self.assertEqual((watch.account, watch.names()), ("of-b", {}))

    def test_the_signal_stops_a_zone(self):
        zone = self.zone()
        zone.fetch()
        before = len(self.told)
        self.server.emit_signal(None, cpl.OBJECT_PATH, cpl.BUS_NAME, "StateChanged", None)
        self.server.flush_sync(None)
        import time
        for _ in range(100):
            time.sleep(0.02)
            if zone.client.context.pending():
                break
        zone.check()
        self.assertEqual((zone.account, len(self.told)), ("of-a", before), "asked again: the same account goes on")
        self.side = FakeAccount("of-b")
        self.server.emit_signal(None, cpl.OBJECT_PATH, cpl.BUS_NAME, "StateChanged", None)
        self.server.flush_sync(None)
        for _ in range(100):
            time.sleep(0.02)
            if zone.client.context.pending():
                break
        with self.assertRaises(cpl.AccountChanged):
            zone.save("a:3", {"n": "A's"})
        with self.assertRaises(cpl.AccountChanged):
            zone.save("a:3", {"n": "A's"})
        self.assertEqual(self.side.records, {})


@unittest.skipUnless(sync_source(), "luma-connect-sync beside this source doesn't name accounts yet, or no cryptography")
class RealRecordsTest(Accounts, unittest.TestCase):
    def setUp(self):
        if getattr(self, "hub", None) is not None:
            self.hub.close()
        self.keys = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.keys, True)
        self.hub = RealAccounts(self.keys)
        super().setUp()

    def tearDown(self):
        self.hub.close()

    def account(self, name):
        return self.hub.account(name)


if __name__ == "__main__":
    unittest.main(verbosity=1)
