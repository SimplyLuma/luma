# SPDX-License-Identifier: Apache-2.0
"""A library syncs only with its own account (connect_library.py). Two accounts, one Hub, made-up notes.

What counts is what the Hub holds for both accounts before and after, not what the device shows.

The Hub keeps deletion records and the list of folders, as it does today. LUMA_LIBRARY_HUB=plain runs these tests, and
those of the modules built on this one, against one that has neither."""
import copy
from datetime import datetime, timezone
import inspect
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
os.environ["PRAIRIE_EDS_MODE"] = "disabled"
from connect_notes_deletions_unit import Hub
from connect_notes_unit import FakeHost
from prairie_apps import connect_library as library, connect_services as services, connect_sync as sync
from prairie_apps.notes_backend import NotesStore

HUB = "https://hub.example"
PLACES = "/api/hub/sync/collections/weather-places"


class PlainAccount(FakeHost):
    def __init__(self, number, **kw):
        super().__init__(**kw)
        self.number, self.devices, self.places = number, [], {}


class RecordingAccount(Hub):
    """One account of a Hub that keeps deletion records, with its devices and pictures."""
    put_bytes, exists, used = FakeHost.put_bytes, FakeHost.exists, FakeHost.used

    def __init__(self, number, *, delta=True, **kw):
        super().__init__(**{"refuses": True, **kw})
        self.number, self.devices, self.places, self.delta = number, [], {}, delta
        self.blobs, self.quota, self.refuse_blob, self.requests, self.posts = {}, 10 ** 9, None, [], 0
        self.revision = 1

    @property
    def notes(self):
        return self.rows

    @notes.setter
    def notes(self, rows):
        self.rows = rows

    def _whole(self):
        for row in self.rows.values():      # put there by a test
            for key, value in {"deleted": False, "rev": self.revision, "folder_id": None, "favorite": False, "attachments": []}.items():
                row.setdefault(key, value)

    def get_json(self, url, *, token="", timeout=None):
        self._whole()
        if url.endswith("/capabilities"):
            if not self.delta:
                raise sync.HubResponseError(401, "Unauthorized")
            return dict(super().get_json(url, token=token), notes_blobs=1, note_blob_quota_bytes=self.quota,
                        note_blob_used_bytes=self.used)
        if "notes-layout" in url or "/sync/notes" in url or "/events" in url:
            return super().get_json(url, token=token)
        return {"revision": self.revision, "items": []}

    def post_json(self, url, payload, *, token=""):
        if url.endswith("/revoke"):
            return {}
        self._whole()
        self.posts += 1
        reply = super().post_json(url, payload, token=token)
        if "accepted" in reply:
            reply["missing_blobs"] = sorted({sha for item in payload["upserts"] for sha in item.get("attachments", [])
                                             if sha not in self.blobs})
        return reply


PLAIN = os.environ.get("LUMA_LIBRARY_HUB") == "plain"
Account = PlainAccount if PLAIN else RecordingAccount


class TwoAccounts:
    """One Hub with accounts A and B; a token opens the account it was made for."""

    def __init__(self, **kw):
        self.accounts = {"A": Account(1, **kw), "B": Account(2, **kw)}
        self.tokens, self.calls = {}, []
        self.offline = self.nameless = False
        self.during = None

    def _of(self, url, token):
        self.calls.append(url.removeprefix(HUB))
        if self.offline:
            raise sync.ConnectError("The hub could not be reached.")
        return self.accounts[self.tokens[token]]

    def get_json(self, url, *, token="", timeout=None):
        account = self._of(url, token)
        if url.endswith("/sync/account"):
            named = {} if self.nameless else {"dav_username": f"u{account.number}"}
            return {"account": {"name": "Fixture"}, "overview": {"devices": [
                {"id": d, "services": [{"id": "notes", "last_success_at": 1}]} for d in account.devices]}, **named}      # not a new account (connect_start.py)
        if "/collaboration" in url:
            raise sync.HubResponseError(404, "Not Found")
        if url.endswith(PLACES):
            return {"revision": account.revision, "items": [{"uid": u, "data": d} for u, d in account.places.items()]}
        if "/collections/" in url and (PLAIN or "notes-layout" not in url):
            return {"revision": 0, "items": []}
        return account.get_json(url, token=token)

    def post_json(self, url, payload, *, token=""):
        account = self._of(url, token)
        if self.during:
            self.during, run = None, self.during
            run()
        if url.endswith(PLACES):
            account.revision += 1
            for change in payload["changes"]:
                if change["op"] == "delete":
                    account.places.pop(change["uid"], None)
                else:
                    account.places[change["uid"]] = change["data"]
            return self.get_json(url, token=token)
        for note in account.notes.values():     # the account's pages are every device's of it, as on the Hub today
            note["device"] = payload.get("device_id")
        return account.post_json(url, payload, token=token)

    def __getattr__(self, name):       # pictures
        return lambda url, *a, token="", **kw: getattr(self._of(url, token), name)(url, *a, token=token, **kw)

    def holds(self, name):
        account = self.accounts[name]
        return copy.deepcopy(({i: (n["title"], n["body"], bool(n.get("deleted"))) for i, n in account.notes.items()},
                              account.places))


class LibraryCase(unittest.TestCase):
    ON = ("notes", "weather-places")
    hub_options: dict = {}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env = self.device(Path(folder.name) / "desk")
        self.other = self.device(Path(folder.name) / "other")
        self.hub = TwoAccounts(**self.hub_options)
        self.serial = 0

    def device(self, root):
        root.mkdir()
        env = {"HOME": str(root), "XDG_DATA_HOME": str(root / "data"), "XDG_DATA_DIRS": str(root / "none"),
               "XDG_CONFIG_HOME": str(root / "config")}
        services.save_enabled(sync.connect_data_directory(env), {s: s in self.ON for s in services.SERVICE_IDS}, env)
        return env

    def join(self, name, env=None, at=None):
        self.serial += 1
        device = f"{self.serial:08d}-0000-4000-8000-000000000000"
        self.hub.tokens[f"token-{self.serial}"] = name
        self.hub.accounts[name].devices.append(device)
        when = datetime.fromtimestamp(at or time.time(), timezone.utc).isoformat()
        sync.save_identity(sync.DeviceIdentity(device, f"token-{self.serial}", HUB, "Fixture", when), env or self.env)
        return device

    def leave(self, env=None):
        with mock.patch.object(services, "stop_units"), mock.patch.object(
                services, "disconnect_calendar", return_value=""), mock.patch.object(Account, "post_json", return_value={}):
            sync.sign_out(environment=env or self.env, http=self.hub, out=io.StringIO())

    def switch(self, name):
        self.leave()
        return self.join(name)

    def sync(self, env=None, fails=False):
        out = io.StringIO()
        try:
            sync.push(environment=env or self.env, http=self.hub, out=out, force=True)
        except sync.ConnectError:
            if not fails:
                raise
        return out.getvalue()

    def store(self, env=None):
        store = NotesStore(sync.notes_store_path(env or self.env))
        self.addCleanup(store.close)
        return store

    def write(self, title, body, env=None):
        store = self.store(env)
        note = store.create_note(title=title)
        return store.update_note(note.id, title=title, body=body, runs=()).id

    def edit(self, note, body, env=None):
        store = self.store(env)
        store.update_note(note, title=store.get_note(note).title, body=body, runs=())

    def bodies(self, env=None):
        return sorted(note.body for note in self.store(env).list_notes())

    def held(self, service="notes"):
        return library.why_held(service, self.env)

    def a_with_two(self):
        self.join("A")
        self.one, self.two = self.write("One", "one of A"), self.write("Two", "two of A")
        self.sync()


class SwitchTests(LibraryCase):
    def test_another_account_gets_nothing_and_gives_nothing(self):       # scenarios 1 and 2
        self.a_with_two()
        a = self.hub.holds("A")
        self.leave()
        self.write("Three", "written signed out")
        self.join("B")
        self.hub.accounts["B"].notes["b"] = {"id": "b", "title": "B", "body": "of B", "etag": "e", "device": "x"}
        b, here = self.hub.holds("B"), self.bodies()
        self.hub.calls.clear()
        out = self.sync()
        self.sync()
        self.assertEqual((self.hub.holds("A"), self.hub.holds("B"), self.bodies()), (a, b, here))
        self.assertLessEqual({re.sub(r"\?.*", "", call) for call in self.hub.calls},
                             {"/api/hub/sync/events", "/api/hub/sync/account",
                              "/api/hub/sync/collaboration/documents"},   # B's own shared tasks, off here
                             )
        sentence = ("These notes belong to another Luma account, so they stay on this computer and don’t sync. "
                    "Sign in to that account again to sync them.")
        self.assertIn(sentence, out)
        shown = {row["id"]: row for row in sync.status(environment=self.env, http=self.hub)["services"]}
        self.assertEqual(shown["notes"]["held"], sentence)
        self.assertTrue(shown["notes"]["enabled"], "the person's switch is theirs")
        self.assertEqual((shown["notes"]["held_reason"], shown["notes"]["local_count"]), ("other-account", 3))

    def test_back_on_its_account_nothing_done_meanwhile_is_taken_as_its_own(self):     # scenario 4
        self.a_with_two()
        a = self.hub.holds("A")
        self.switch("B")
        b = self.hub.holds("B")
        self.sync()
        self.edit(self.one, "changed under B")
        store = self.store()
        store.soft_delete_note(self.two)
        self.write("New", "written under B")
        with mock.patch("prairie_apps.connect_notes.held_by_document", return_value=True):  # edited in the app
            self.sync()
            self.switch("A")
            self.sync()
            self.sync()
        self.assertEqual((self.hub.holds("A"), self.hub.holds("B")), (a, b))
        self.assertEqual(self.bodies(), ["changed under B", "one of A", "two of A", "written under B"])
        self.assertEqual(self.store().get_note(self.one).body, "one of A")
        self.assertEqual(self.held(), "")
        self.edit(self.one, "A again")      # from here on it syncs as ever
        mine = next(note for note in self.store().list_notes() if note.title == "New")
        self.edit(mine.id, "taken up by A")
        self.sync()
        self.assertEqual({row[1] for row in self.hub.holds("A")[0].values()}, {"A again", "two of A", "taken up by A"})

    def test_changes_elsewhere_arrive_and_those_made_before_the_switch_go_up(self):
        self.a_with_two()
        three, four = self.write("Three", "three"), self.write("Four", "four")
        self.sync()
        self.join("A", self.other)
        self.sync(self.other)
        self.store().soft_delete_note(three)            # offline, still under A
        time.sleep(1.1)
        self.switch("B")
        self.sync()
        self.edit(self.two, "two elsewhere", self.other)
        self.store(self.other).soft_delete_note(four)
        self.sync(self.other)
        self.edit(self.one, "changed under B")
        self.switch("A")
        self.sync()
        self.assertEqual(self.bodies(), ["changed under B", "one of A", "two elsewhere"])
        self.assertEqual({row[1] for row in self.hub.holds("A")[0].values() if not row[2]}, {"one of A", "two elsewhere"})

    def test_same_account_again_goes_on_from_what_was_acknowledged(self):        # scenario 3
        self.a_with_two()
        self.join("A", self.other)
        self.sync(self.other)
        self.leave()
        self.edit(self.two, "two elsewhere", self.other)
        self.sync(self.other)
        self.edit(self.one, "offline edit")
        self.join("A")
        self.sync()
        self.assertEqual(self.bodies(), ["offline edit", "two elsewhere"], "no copies, the newer text stays")
        self.assertEqual({row[1] for row in self.hub.holds("A")[0].values()}, {"offline edit", "two elsewhere"})

    def test_offline_after_the_switch_and_a_hub_that_names_no_account(self):
        self.a_with_two()
        self.switch("B")
        for trouble in ("offline", "nameless"):
            setattr(self.hub, trouble, True)
            b = self.hub.holds("B")
            self.sync(fails=True)
            if trouble == "offline":
                self.assertIn("still checking", self.held())
            self.sync(fails=True)
            self.assertIn("can’t tell yet", self.held(), "it lasts")
            self.assertEqual(self.hub.holds("B"), b)
            setattr(self.hub, trouble, False)
        self.sync()
        self.assertIn("another Luma account", self.held())

    def test_an_account_that_came_and_went_before_anyone_could_ask(self):
        self.a_with_two()
        a = self.hub.holds("A")
        self.switch("B")
        self.hub.offline = True
        self.sync(fails=True)
        self.hub.offline = False
        self.store().soft_delete_note(self.one)
        self.switch("A")
        self.sync()
        self.assertEqual(self.hub.holds("A"), a)
        self.assertEqual(self.bodies(), ["one of A", "two of A"])

    def test_cut_off_at_every_write_on_the_way_back(self):
        for after in range(1, 9):
            with self.subTest(after=after):
                self.setUp()
                self.a_with_two()
                a = self.hub.holds("A")
                self.switch("B")
                self.sync()
                self.edit(self.one, "changed under B")
                self.store().soft_delete_note(self.two)
                self.write("New", "written under B")
                self.switch("A")
                real, left = os.replace, [after]

                def cut(*args):
                    left[0] -= 1
                    if left[0] < 0:
                        raise KeyboardInterrupt
                    return real(*args)
                with mock.patch("os.replace", cut):
                    try:
                        self.sync()
                    except KeyboardInterrupt:
                        pass
                self.sync()
                self.assertEqual(self.hub.holds("A"), a)
                self.assertEqual(self.bodies(), ["changed under B", "one of A", "two of A", "written under B"])

    def test_signing_in_to_another_account_during_a_push(self):
        self.a_with_two()
        b = self.hub.holds("B")
        self.edit(self.one, "last edit under A")
        self.hub.during = lambda: self.join("B")
        self.sync()
        self.sync()
        self.assertEqual(self.hub.holds("B"), b)
        self.assertIn("last edit under A", [row[1] for row in self.hub.holds("A")[0].values()])


class SnapshotHubTests(LibraryCase):
    hub_options = {"delta": False}

    def test_a_snapshot_hub_gets_nothing_of_another_account(self):
        sent = []
        with mock.patch.object(sync, "urlopen", side_effect=lambda request, **_: sent.append(request.full_url) or (_ for _ in ()).throw(sync.URLError("no network"))):
            self.a_with_two_unsent()
            self.assertTrue(sent)
            sent.clear()
            self.switch("B")
            self.sync()
            self.assertEqual(sent, [])
            self.edit(self.one, "changed under B")
            self.switch("A")
            self.sync()
            self.sync()
            self.assertEqual(sent, [], "a snapshot can't be compared first")
        self.assertIn("made while another Luma account", self.held())

    def a_with_two_unsent(self):
        self.join("A")
        self.one = self.write("One", "one of A")
        self.sync(fails=True)


class UpgradeTests(LibraryCase):
    """The first pass after the update: no libraries.json, only the sync state of before."""

    def before(self, *scopes, signed_out=False):
        directory = sync.connect_data_directory(self.env)
        (directory / "libraries.json").unlink(missing_ok=True)
        path = str(sync.notes_store_path(self.env))
        state = {} if signed_out else {f"{HUB}|{device}|notes-delta": {"store": path, "notes": {}, "bootstrapped": True}
                                       for device in scopes}
        sync._save_state(state, self.env)

    def test_the_one_registration_signed_in_now(self):
        device = self.join("A")
        self.write("One", "one")
        self.before(device)
        self.sync()
        self.assertEqual((self.held(), len(self.hub.accounts["A"].notes)), ("", 1))

    def test_an_earlier_registration_of_the_same_account(self):
        old, _now = self.join("A"), self.join("A")
        self.write("One", "one")
        self.before(old)
        self.sync()
        self.assertEqual(self.held(), "")

    def test_a_registration_the_account_does_not_know(self):
        for scopes in ("old", "both"):
            old, now = self.join("A"), self.join("B")
            self.write("One", "one")
            self.before(old, *([now] if scopes == "both" else []))
            self.sync()
            self.assertIn("so they’re paused", self.held())
            self.assertEqual(self.hub.holds("B"), ({}, {}))

    def test_never_signed_in_goes_to_the_first_account(self):
        self.write("One", "one")
        self.join("A")
        self.sync()
        self.assertEqual((self.held(), len(self.hub.accounts["A"].notes)), ("", 1))

    def test_signed_out_before_the_update(self):
        self.write("One", "one")
        self.join("A")
        self.before(signed_out=True)
        lock = sync.connect_data_directory(self.env) / ".sync.lock"
        lock.touch()
        os.utime(lock, (time.time() - 9999,) * 2)
        self.join("A")
        self.sync()
        self.assertIn("so they’re paused", self.held())

    def test_status_says_why_and_how_much_is_here(self):
        old, now = self.join("A"), self.join("B")
        self.write("One", "one"), self.write("Two", "two")
        pictures = Path(self.env["HOME"]) / "Pictures"
        pictures.mkdir()
        (pictures / "a.jpg").write_bytes(b"fixture")
        services.save_enabled(sync.connect_data_directory(self.env), {s: s in (*self.ON, "photos", "messages")
                                                                      for s in services.SERVICE_IDS}, self.env)
        rows = lambda: {row["id"]: {key: row[key] for key in ("held_reason", "local_count") if key in row}
                        for row in sync.status(environment=self.env, http=self.hub)["services"]}
        self.before(old)
        state = sync._load_state(self.env)
        state.update({f"{HUB}|{old}|{key}": {} for key in ("photos", "messages|sent", "collection|weather-places")})
        state[f"{HUB}|{old}|messages|sent"] = {"m1": {"hash": "x"}}     # and the store is gone: none is counted
        sync._save_state(state, self.env)
        self.sync(fails=True)
        shown = rows()
        self.assertEqual(shown["notes"], {"held_reason": "owner-unknown", "local_count": 2})
        self.assertEqual(shown["photos"], {"held_reason": "owner-unknown", "local_count": 1})
        self.assertEqual(shown["messages"], {"held_reason": "owner-unknown"}, "shown without a number")
        self.assertEqual(shown["contacts"], {}, "off")
        self.before(now)
        self.sync(fails=True)
        self.assertEqual(rows()["notes"], {}, "syncing")

    def test_a_second_person_cannot_pass_as_the_owner_on_what_a_sign_out_left(self):
        """A used Notes here and left nothing that says so; B left an address book, a folder of Sync's daemon, or
        both. All of it is B's own, and still proves nothing about the notes: B gets the question, not them."""
        for left in ("nothing", "book", "folder", "both", "one of A's as well", "a malformed one as well"):
            with self.subTest(left):
                self.setUp()
                sources, daemon = (Path(self.env["XDG_CONFIG_HOME"]) / "evolution/sources",
                                   Path(self.env["HOME"]) / ".local/state/luma/connect-sync")
                sources.mkdir(parents=True)
                daemon.mkdir(parents=True)
                a = self.join("A")          # too short for a folder, Contacts off, or the folder was removed
                self.write("One", "one of A")
                b = self.join("B")
                if left in ("book", "both"):
                    (sources / f"luma-connect-contacts-{b.replace('-', '')[:12]}.source").touch()
                if left not in ("nothing", "book"):
                    (daemon / b).mkdir()
                if left == "one of A's as well":
                    (daemon / a).mkdir()
                if left == "a malformed one as well":
                    (daemon / "..device").mkdir()
                self.before(signed_out=True)
                lock = sync.connect_data_directory(self.env) / ".sync.lock"
                lock.touch()
                os.utime(lock, (time.time() - 9999,) * 2)
                self.join("B")
                self.sync()
                self.assertIn("so they’re paused", self.held())
                self.edit(self.store().list_notes()[0].id, "changed by B")
                self.sync()
                self.assertEqual(self.hub.holds("B"), ({}, {}))

    def test_a_service_that_was_off_at_the_update_is_not_the_present_accounts_by_default(self):
        self.join("A")
        self.write("One", "one of A")
        lock = sync.connect_data_directory(self.env) / ".sync.lock"
        lock.touch()
        os.utime(lock, (time.time() - 9999,) * 2)
        b = self.join("B")
        (sync.connect_data_directory(self.env) / "libraries.json").unlink()
        sync._save_state({f"{HUB}|{b}|revision": 3}, self.env)      # B synced before the update, with Notes off
        directory = sync.connect_data_directory(self.env)
        services.save_enabled(directory, {**services.enabled_services(directory), "notes": False}, self.env)
        self.sync()
        services.save_enabled(directory, {**services.enabled_services(directory), "notes": True}, self.env)
        self.sync()
        self.assertIn("so they’re paused", self.held())
        self.assertEqual(self.hub.holds("B"), ({}, {}))

    def test_an_unreadable_record_is_not_a_library_without_owner(self):
        self.a_with_two()
        (sync.connect_data_directory(self.env) / "libraries.json").write_text("{")
        self.switch("B")
        self.sync(fails=True)
        self.assertEqual(self.hub.holds("B"), ({}, {}))


class OneDeviceUpdatedTests(LibraryCase):
    def test_a_mix_from_a_device_not_updated_is_no_worse_than_today(self):
        self.a_with_two()
        self.switch("B")
        self.sync()
        self.edit(self.one, "changed under B")
        # The other device, not updated, puts an edit, a deletion and B's note into A.
        self.join("A", self.other)
        self.sync(self.other)
        self.edit(self.one, "mixed in by the old device", self.other)
        self.store(self.other).soft_delete_note(self.two)
        self.write("Mixed", "B's note", self.other)
        self.sync(self.other)
        a, b = self.hub.holds("A"), self.hub.holds("B")
        self.sync()
        self.assertEqual(self.hub.holds("B"), b)
        self.switch("A")
        self.sync()
        self.assertEqual(self.hub.holds("A"), a, "the updated device adds nothing to the mix")
        self.assertEqual(self.bodies(), ["B's note", "changed under B", "mixed in by the old device"])


class EveryServiceTests(LibraryCase):
    ON = services.SERVICE_IDS

    def test_every_service_and_step_is_in_the_check(self):
        self.assertEqual(set(library.RETURN), set(services.SERVICE_IDS))
        self.assertEqual(set(library.TRACES), set(services.SERVICE_IDS))
        self.assertEqual(set(library.NOUNS), set(services.SERVICE_IDS))
        from prairie_apps.connect_collections import ALARM_COLLECTIONS, COLLECTIONS
        source = inspect.getsource(sync._sync_shared)
        labels = {c.name for c in (*COLLECTIONS, *ALARM_COLLECTIONS.values())} | set(
            re.findall(r'tasks\.append\(\("([a-z-]+)"', source)) | {"messages", "calls"}
        self.assertGreater(len(labels), 12)
        for label in labels:
            self.assertIn(services.SERVICE_OF.get(label, label), library.RETURN, f"{label} has no owner check")

    def test_a_service_unknown_to_the_check_is_held(self):
        self.join("A")
        with sync._sync_lock(self.env):
            enabled = {"new-service": True}
            library.Libraries(environment=self.env, identity=sync.load_identity(self.env), address=HUB, http=self.hub,
                              state={}, scope=f"{HUB}|x").gate(enabled)
        self.assertEqual(enabled, {"new-service": False})

    def test_no_service_runs_for_another_account(self):
        self.join("A")
        directory = sync.connect_data_directory(self.env)
        with sync._sync_lock(self.env):
            state = {f"{HUB}|{sync.load_identity(self.env).device_id}|revision": 1}
            library.Libraries(environment=self.env, identity=sync.load_identity(self.env), address=HUB, http=self.hub,
                              state=state, scope=next(iter(state)).removesuffix("|revision")).gate(
                                  dict.fromkeys(services.SERVICE_IDS, True))
        self.assertEqual(set(json.loads((directory / "libraries.json").read_text())["libraries"]), set(services.SERVICE_IDS))
        self.join("B")
        steps = ("connect_collections.sync_collection", "connect_calendar.sync_calendar", "connect_tasks.sync_tasks",
                 "connect_messages.sync_messages", "connect_messages.sync_calls", "connect_contacts.sync_contacts",
                 "connect_tide.sync_tide", "connect_photos.sync_photos", "connect_sync.contacts_snapshot",
                 "connect_sync.notes_snapshot", "connect_notes.NotesDeltaSync", "connect_sync._sync_notes_layout",
                 "collaboration.sync_notes_collaboration", "tasks_collaboration.sync_tasks_collaboration")
        ran = []
        with contextlib_stack(mock.patch(f"prairie_apps.{step}", side_effect=lambda *a, s=step, **k: ran.append(s))
                              for step in steps):
            self.sync()
            sync.push(environment=self.env, http=self.hub, out=io.StringIO(), observed_revision=1, collaboration_only=True)
        self.assertEqual(ran, [])


def contextlib_stack(patches):
    import contextlib
    stack = contextlib.ExitStack()
    for patch in patches:
        stack.enter_context(patch)
    return stack


class ListTests(LibraryCase):
    def test_cities_changed_meanwhile_stay_out_of_the_account(self):
        from prairie_apps.connect_collections import COLLECTIONS
        weather = next(c for c in COLLECTIONS if c.name == "weather-places")
        path = weather.path(self.env)
        path.parent.mkdir(parents=True)

        def put(*names):
            path.write_text(json.dumps([{"uid": n, "name": n, "latitude": i + 1.0, "longitude": 2.0, "timezone": "UTC"}
                                        for i, n in enumerate(names)]))
        put("Alpha", "Beta")
        self.join("A")
        self.sync()
        a = self.hub.holds("A")
        self.assertEqual(len(a[1]), 2, weather.read(path))
        self.switch("B")
        put("Gamma")
        self.sync()
        self.assertEqual(self.hub.holds("B"), ({}, {}))
        self.switch("A")
        self.sync()
        self.sync()
        self.assertEqual(self.hub.holds("A"), a)
        self.assertEqual(len(weather.read(path)[0]), 2)
        kept = list((sync.connect_data_directory(self.env) / "kept").iterdir())
        self.assertEqual(len(kept), 1)
        self.assertIn("Gamma", kept[0].read_text())


if __name__ == "__main__":
    unittest.main()
