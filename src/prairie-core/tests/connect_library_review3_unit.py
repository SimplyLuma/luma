# SPDX-License-Identifier: Apache-2.0
"""One person with one account is no worse off than in the release before, and a library away for a while is
not an empty one (connect_library.py). Made-up data."""
import hashlib
import io
from pathlib import Path
import time
import unittest
from unittest import mock

import connect_library_unit as base
import connect_library_return_unit as ret
from connect_library_unit import LibraryCase, library, sync
from prairie_apps.connect_notes import NotesDeltaSync
from prairie_apps.connect_photos import library_directory


class OnePerson(ret.DavReturn):
    ON = ("notes", "contacts", "calendar", "messages")
    test_there_and_back = test_and_signing_in_to_the_same_account_once_more = test_replaced_without_signing_out = None

    def start(self):
        for kind in self.evo.personal:
            self.evo.put(kind, "one", "one")
        self.write("One", "one"); self.join("A"); self.sync(fails=True); self.sync(fails=True)

    def passes(self):
        for _ in range(3):
            self.sync(fails=True)

    def test_signed_in_twice_before_the_first_pass(self):
        """The first pass is 20 s or more after a sign-in. Nobody else was ever here, and the account lists both
        registrations; what was added while signed out stays behind, and messages are held for good."""
        self.start(); self.leave()
        self.evo.put("VEVENT", "new", "added while signed out", 5); self.write("New", "new")
        self.join("A"); self.join("A"); self.passes()
        self.assertEqual((sorted(self.evo.server["A", "VEVENT"]), sorted(n[1] for n in self.hub.holds("A")[0].values()), self.held("messages")),
                         (["new", "one"], ["new", "one"], ""))

    def test_sign_out_tried_offline_then_done_online(self):
        """An event made offline: the release sends it at the next sign-in, this keeps it here without a word."""
        self.start()
        for uid, items in self.evo.sources.items():
            self.evo.sources[uid] = dict(items)         # the device's cache
            self.evo.sources[uid]["new"] = ("made offline", "20261213090700")
        self.hub.offline = True
        with mock.patch("prairie_apps.connect_calendar.server_event_versions", side_effect=OSError("offline")), \
                mock.patch("prairie_apps.connect_tasks.server_event_versions", side_effect=OSError("offline")), \
                self.assertRaises(sync.ConnectError):
            sync.sign_out(environment=self.env, http=self.hub, out=io.StringIO())
        self.hub.offline = False
        self.passes(); self.leave(); self.join("A"); self.passes()
        self.assertEqual(sorted(self.evo.server["A", "VEVENT"]), ["new", "one"])

    def test_signed_out_after_the_update_before_its_first_pass(self):
        """The first pass comes 2 minutes after the session starts (OnStartupSec)."""
        self.start(); time.sleep(1.1)
        (sync.connect_data_directory(self.env) / "libraries.json").unlink()
        self.leave(); self.join("A"); self.passes()
        self.assertEqual((self.held("notes"), self.held("calendar"), self.held("contacts")), ("", "", ""))

    def test_notes_opened_after_the_update_before_its_first_pass(self):
        """Notes shows an error toast for anything why_held says that isn't ``passing``."""
        self.start()
        (sync.connect_data_directory(self.env) / "libraries.json").unlink()
        said = library.why_held("notes", self.env)
        self.assertTrue(not said or library.passing("notes", said), said)

    def test_sign_out_the_hub_refuses_right_after_the_update(self):
        """The account can't be asked any more; the next sign-in tells whether it is the same one."""
        for name, held in (("A", False), ("B", True)):
            with self.subTest(name):
                self.setUp(); self.start(); time.sleep(1.1)
                (sync.connect_data_directory(self.env) / "libraries.json").unlink()
                with mock.patch.object(library.Libraries, "_ask", side_effect=sync.ConnectError("not now")):
                    self.leave()
                a = self.evo.all("A"); self.join(name); self.passes()
                self.assertEqual([bool(self.held(service)) for service in ("notes", "calendar", "contacts")], [held] * 3)
                self.assertEqual((self.evo.all("A"), self.hub.holds("B")), (a, ({}, {})))

    def test_one_event_the_server_does_not_take_does_not_hold_the_calendar(self):
        self.start()
        for uid, items in self.evo.sources.items():
            self.evo.sources[uid] = dict(items)
            self.evo.sources[uid]["new"] = ("made offline", "20261213090700")
        with mock.patch("prairie_apps.connect_calendar.server_event_versions", side_effect=OSError("offline")):
            self.leave()
        self.join("B"); self.passes(); self.evo.put("VEVENT", "b", "made under B", 8); self.join("A")
        real = self.evo.take
        with mock.patch("prairie_apps.calendar_backend.import_ics", lambda uid, text, **kw: 0 if "UID:new" in text else real(uid, text, **kw)), \
                mock.patch("prairie_apps.connect_calendar.CONFIRM_SECONDS", -1):
            self.passes()
            self.assertEqual((self.held("calendar"), sorted(self.evo.server["A", "VEVENT"])), ("", ["one"]))
        self.passes()
        self.assertEqual((sorted(self.evo.server["A", "VEVENT"]), sorted(self.evo.personal["VEVENT"])), (["new", "one"], ["b"]))


class OneItem(LibraryCase):
    def test_a_page_that_cannot_be_taken_yet_holds_only_itself(self):
        self.a_with_two(); self.switch("B"); self.sync()
        self.edit(self.one, "typed under B"); self.switch("A")
        a, real = self.hub.holds("A"), NotesDeltaSync._take
        with mock.patch.object(NotesDeltaSync, "_take", lambda me, store, item, mine, **kw:
                               item["id"] != self.one and real(me, store, item, mine, **kw)):
            self.sync(); self.sync()
            self.assertEqual((self.held(), library.held_row("notes", self.env)), ("", {"held": ""}))
            self.assertNotEqual(library.why_held("notes", self.env, self.one), "", "not opened live")
            self.assertEqual(library.why_held("notes", self.env, self.two), "")
            self.edit(self.two, "edited by A"); self.sync()
            self.assertEqual(self.hub.holds("A")[0], {**a[0], self.two: ("Two", "edited by A", False)})
        self.sync()
        self.assertEqual((self.store().get_note(self.one).body, library.why_held("notes", self.env, self.one)), ("one of A", ""))
        self.assertEqual((self.hub.holds("A")[0][self.one], self.hub.holds("B")), (a[0][self.one], ({}, {})))
        self.assertEqual(self.bodies(), ["edited by A", "one of A", "typed under B"])


class Drive(LibraryCase):
    ON = ("photos",)

    def photo(self, folder, name):
        data = b"\xff\xd8\xff" + name.encode() * 99
        (folder / name).write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def history(self, *, first):
        """A's photos are on a drive. It isn't mounted when B signs in and syncs, and is there again afterwards.
        ``first``: A synced here with this version; else whose the library is was never written down."""
        manifests, blobs = {"A": [], "B": []}, {"A": set(), "B": set()}
        real_get, real_post = base.TwoAccounts.get_json, base.TwoAccounts.post_json

        def get(hub, url, *, token="", timeout=None):
            if url.endswith("/sync/photos"):
                return {"items": [dict(item) for item in manifests[hub.tokens[token]]]}
            return real_get(hub, url, token=token, timeout=timeout)

        def post(hub, url, payload, *, token=""):
            if url.endswith("/photos/manifest"):
                account = hub.tokens[token]
                manifests[account] = payload["items"]
                return {"missing": [item["sha256"] for item in payload["items"] if item["sha256"] not in blobs[account]]}
            return real_post(hub, url, payload, token=token)

        put = lambda hub, url, _path, _size, *, token="": blobs[hub.tokens[token]].add(url.rsplit("/", 1)[1])
        folder = Path(library_directory(self.env))
        folder.mkdir(parents=True)
        drive = folder.with_name("drive")
        with mock.patch.object(base.TwoAccounts, "get_json", get), mock.patch.object(base.TwoAccounts, "post_json", post), \
                mock.patch.object(base.TwoAccounts, "put_file", put, create=True):
            self.photo(folder, "a.jpg")
            if first:
                self.join("A"); self.sync(fails=True); self.sync(fails=True); self.leave()
                self.assertEqual(len(blobs["A"]), 1)
            else:
                sync.connect_data_directory(self.env).joinpath(".sync.lock").touch()
            folder.rename(drive); folder.mkdir()
            self.join("B"); self.sync(fails=True); self.sync(fails=True)
            folder.rmdir(); drive.rename(folder)
            for _ in range(3):
                self.sync(fails=True)
        return manifests["B"], blobs["B"]

    def test_photos_on_a_drive_that_was_away_never_reach_the_other_account(self):
        for first in (True, False):
            with self.subTest(first=first):
                self.setUp()
                self.assertEqual(self.history(first=first), ([], set()))
                self.assertNotEqual(self.held("photos"), "")


if __name__ == "__main__":
    unittest.main()
