#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""An older copy of the Notes library put back, with the sync state kept, lost or older, and a Hub that went back.
Text that was synced once never replaces newer text; text that is nowhere else stays, once. Made-up content only."""
import json
import sqlite3
import time
import unittest
from unittest import mock

from connect_notes_deletions_unit import Case
from prairie_apps.connect_notes import NotesDeltaSync
from prairie_apps.connect_sync import HubResponseError


class Library(Case):
    def bodies(self, device, deleted=False):
        return sorted(note.body for note in device.store.list_notes(deleted=deleted))

    def same(self, *bodies):
        self.round(3)
        for device in self.devices:
            self.assertEqual(self.bodies(device), sorted(bodies), device.name)
        sent = len(self.hub.sent)
        self.round(2)
        self.assertEqual(len(self.hub.sent), sent, "at rest")

    def before_the_change(self, device, state=True):
        """What a library, and a state, written by an earlier Notes look like."""
        with device.store.connection:
            device.store.connection.execute("DELETE FROM metadata WHERE key LIKE 'sync-version:%' OR key='sync-library'")
        if state:
            device.record.pop("library", None)

    def older(self, text="newer"):
        """b's library from before a wrote ``text``; everything synced since."""
        page, other = self.fill(2)
        copy = self.b.keep_copy()
        self.a.write(page, text)
        self.round()
        return page, other, copy

    def test_the_older_text_takes_the_newer_one(self):
        page, _other, copy = self.older()
        self.b.put_back(copy)
        self.b.sync()
        self.assertEqual(self.b.store.get_note(page).body, "newer", "at once, not at the next full look")
        self.same("newer", "text 1")

    def test_with_the_state_lost_or_registered_again(self):
        page, _other, copy = self.older()
        for name in ("b", "b2"):
            self.b.put_back(copy)
            self.b.state, self.b.name = {}, name
            self.same("newer", "text 1")
            self.assertEqual(self.a.store.get_note(page).body, "newer")

    def test_with_the_state_of_then(self):
        page, _other = self.fill(2)
        copy, state = self.b.keep_copy(), json.dumps(self.b.state)
        self.b.write(page, "newer")
        self.round()
        self.b.put_back(copy)
        self.b.state = json.loads(state)
        self.same("newer", "text 1")

    def test_an_older_state_beside_the_library(self):
        page, _other = self.fill(2)
        state = json.dumps(self.b.state)
        self.b.write(page, "newer")
        self.round()
        self.b.state = json.loads(state)
        self.a.write(page, "newest")
        self.a.sync()
        self.same("newest", "text 1")

    def test_own_newer_text_comes_back_from_the_hub(self):
        page, _other = self.fill(2)
        copy = self.b.keep_copy()
        self.b.write(page, "newer, written here")
        new = self.b.store.create_note(title="Later", body="made after the backup").id
        self.round()
        self.b.put_back(copy)
        self.b.sync()
        self.assertIn(new, self.b.live())
        self.same("newer, written here", "text 1", "made after the backup")

    def test_written_in_after_it_was_put_back(self):
        page, _other, copy = self.older()
        self.b.put_back(copy)
        self.b.write(page, "text 0 and more")
        self.same("newer", "text 0 and more", "text 1")

    def test_an_unsynced_edit_in_the_backup(self):
        page, _other = self.fill(2)
        self.b.write(page, "never synced")
        copy = self.b.keep_copy()
        self.b.write(page, "something else")
        self.a.write(page, "newer")
        self.round(3)
        before = self.bodies(self.a)
        self.b.put_back(copy)
        self.same(*before, "never synced")

    def test_deleted_pages_stay_deleted(self):
        page, _other = self.fill(2)
        copy = self.b.keep_copy()
        self.delete(self.a, [page])
        self.round()
        self.b.put_back(copy)
        self.hub.fail["?since="] = HubResponseError(503, "busy")
        self.b.sync()
        self.hub.fail.clear()
        self.assertNotIn(page, self.hub.live())
        self.same("text 1")
        self.assertIsNone(self.b.says())

    def test_deleted_while_it_is_known_to_nobody_here(self):
        page, _other = self.fill(2)
        self.before_the_change(self.b, state=False)
        copy = self.b.keep_copy()
        self.delete(self.a, [page])
        self.round()
        self.b.put_back(copy)
        self.hub.fail["?since="] = HubResponseError(503, "busy")
        self.b.sync()
        self.hub.fail.clear()
        self.assertNotIn(page, self.hub.live())
        self.same("text 1")

    def test_restored_by_the_person_since_the_backup(self):
        page, _other = self.fill(2)
        self.b.store.soft_delete_note(page)
        copy = self.b.keep_copy()
        self.round()
        self.a.store.restore_note(page)
        self.round()
        self.b.put_back(copy)
        self.same("text 0", "text 1")

    def test_deleted_after_it_was_put_back(self):
        page, other, copy = self.older()
        self.b.put_back(copy)
        self.delete(self.b, [page, other])
        self.same("newer")

    def test_deleted_in_the_older_library_with_the_state_lost(self):
        page, other = self.fill(2)
        copy = self.a.keep_copy()
        self.a.write(page, "newer")   # a sent both versions, so the hub lists the page as a's
        self.round()
        self.a.put_back(copy)
        self.a.state = {}
        self.delete(self.a, [page, other])
        self.same("newer")

    def test_unsent_text_deleted_with_the_state_lost(self):
        page, _other = self.fill(2)
        self.a.write(page, "never sent")
        for device in self.devices:   # as the one who sent the page, and as another
            device.state = {}
        self.delete(self.a, [page])
        self.same("text 1")

    def test_never_synced_and_deleted_since(self):
        self.b.sync()
        state = json.dumps(self.b.state)
        page = self.b.store.create_note(title="p", body="first").id
        copy = self.b.keep_copy()
        self.round()
        self.delete(self.a, [page])
        self.round()
        self.b.put_back(copy)
        self.b.state = json.loads(state)
        self.same()
        self.assertEqual(self.bodies(self.b, deleted=True), ["first"])

    def brought_back(self):
        """b's library with a page deleted by a, followed and brought back here, not sent yet."""
        page, _other = self.fill(2)
        self.delete(self.a, [page])
        self.round()
        self.b.store.restore_note(page)
        return page, self.b.keep_copy()

    def test_brought_back_in_the_backup_and_written_in_since(self):
        page, copy = self.brought_back()
        self.round()
        self.a.write(page, "newer")
        self.round()
        for name in ("b", "b2"):   # with the state lost, and signed in again
            self.b.put_back(copy)
            self.b.state, self.b.name = {}, name
            self.same("newer", "text 1")

    def test_brought_back_in_the_backup_only(self):
        page, copy = self.brought_back()
        self.b.put_back(copy)
        self.b.state, self.b.name = {}, "b2"
        self.same("text 0", "text 1")
        self.assertIn(page, self.hub.live())

    # a page only moved here, and written in elsewhere

    def moved(self):
        page, other = self.fill(2)
        folder = self.b.store.create_folder("place").id
        return page, other, folder

    def test_moved_here_and_written_elsewhere(self):
        page, other, folder = self.moved()
        self.b.store.move_note(page, folder)
        self.b.store.set_mark("note", other, {"kind": "dot", "hue": 20})
        self.a.write(page, "newer")
        self.a.write(other, "newer too")
        self.a.sync()
        self.same("newer", "newer too")
        for device in self.devices:
            self.assertEqual(device.store.get_note(page).folder_id, folder)
            self.assertEqual(device.store.get_mark("note", other), {"kind": "dot", "hue": 20})

    def test_moved_in_the_backup(self):
        page, other, folder = self.moved()
        self.b.store.move_note(page, folder)
        copy = self.b.keep_copy()
        self.b.write(page, "newer")
        self.round()
        self.b.put_back(copy)
        self.same("newer", "text 1")

    def test_inside_another_page_here(self):
        page, other, _folder = self.moved()
        self.b.store.move_note(page, None, parent_id=other)
        self.a.write(page, "newer")
        self.a.sync()
        self.same("newer", "text 1")
        for device in self.devices:
            self.assertEqual(device.store.parent_of(page), other)

    def test_written_there_between_the_list_and_the_answer(self):
        page, _other, folder = self.moved()
        self.b.store.move_note(page, folder)
        post, wrote = self.hub.post_json, []

        def late(url, payload, **options):
            if not wrote:
                wrote.append(1)
                self.a.write(page, "newer")
                self.a.sync()
            return post(url, payload, **options)
        with mock.patch.object(self.hub, "post_json", late):
            self.b.sync()
        self.same("newer", "text 1")
        self.assertEqual(self.a.store.get_note(page).folder_id, folder)

    def test_written_and_moved_here_keeps_both(self):
        page, _other, folder = self.moved()
        self.b.write(page, "mine")
        self.b.store.move_note(page, folder)
        self.a.write(page, "newer")
        self.a.sync()
        self.same("mine", "newer", "text 1")

    # libraries from before the versions were kept in them
    def test_an_older_library_without_versions_keeps_both(self):
        for state in (True, False):
            with self.subTest(first_pass=state):
                page, other = [self.a.store.create_note(title="P", body=body).id for body in ("old", "same")]
                self.round()
                self.before_the_change(self.b, state=False)
                copy = self.b.keep_copy()
                self.a.write(page, "newer")
                self.round()
                self.b.put_back(copy)
                if state:
                    self.before_the_change(self.b)
                self.same("newer", "old", "same")
                self.assertEqual({d.store.get_note(page).body for d in self.devices}, {"newer"})
                for device in self.devices:
                    self.delete(device, device.live())
                self.round(3)

    def test_the_first_pass_after_the_update_makes_no_copies(self):
        page, other = self.fill(2)
        for device in self.devices:
            self.before_the_change(device)
        self.b.write(page, "written before the update")
        self.same("written before the update", "text 1")

    def test_an_earlier_client_in_between(self):
        """It keeps the state but knows nothing of the rows in the library."""
        page, other = self.fill(2)
        rows = self.b.store.connection.execute("SELECT key,value FROM metadata WHERE key LIKE 'sync-%'").fetchall()
        mark = json.dumps(self.b.record.get("library"))
        self.a.write(page, "newer")
        self.round()
        with self.b.store.connection:
            self.b.store.connection.executemany("INSERT OR REPLACE INTO metadata VALUES(?,?)", [tuple(r) for r in rows])
        self.b.record["library"] = json.loads(mark)
        self.b.write(page, "newer, and then")
        self.same("newer, and then", "text 1")

    def test_nothing_is_written_at_rest(self):
        self.fill(5)
        self.round()
        before = self.b.store.connection.execute("PRAGMA data_version").fetchone()[0]
        self.round(3)
        self.assertEqual(self.b.store.connection.execute("PRAGMA data_version").fetchone()[0], before)


class HubWentBack(Case):
    bodies, same = Library.bodies, Library.same

    def restore(self, kept):
        self.hub.rows, self.hub.revision = json.loads(kept)

    def new_page(self):
        earlier = json.dumps([self.hub.rows, self.hub.revision])
        page = self.a.store.create_note(title="New", body="Tuesday").id
        self.round()
        return page, earlier

    def more_pages(self):
        for text in range(8):
            self.b.store.create_note(title="x", body=f"new {text}")
            self.b.sync()

    def test_older_text_sent_again(self):
        self.fill(2)
        page, earlier = self.new_page()
        self.a.write(page, "Wednesday")
        self.a.sync()
        self.restore(earlier)
        self.more_pages()
        self.same("Wednesday", "text 0", "text 1", *(f"new {text}" for text in range(8)))

    def test_older_text_this_device_never_had(self):
        self.fill(2)
        page, earlier = self.new_page()
        self.b.write(page, "Tuesday evening")
        self.b.sync()
        self.a.store.get_note(page)
        self.a.write(page, "x")
        self.a.sync()
        self.a.write(page, "Wednesday")
        for _ in range(2):
            self.a.sync()
        wednesday = page
        # a page b never had news of again
        self.restore(earlier)
        self.more_pages()
        self.round(3)
        self.assertIn("Wednesday", self.bodies(self.a))
        self.assertEqual(self.bodies(self.a), self.bodies(self.b), wednesday)

    def test_an_undo_elsewhere_is_not_an_older_copy(self):
        page, _other = self.fill(2)
        self.a.write(page, "one more word")
        self.round()
        self.a.write(page, "text 0")
        self.same("text 0", "text 1")


class Waiting(Case):
    def test_the_pause_is_time_not_passes(self):
        ids = self.fill(3)
        now, blocked, take = [time.time()], [True], NotesDeltaSync._take

        def sync():
            delta = NotesDeltaSync(address=self.b.address, token="b", device_id="b", http=self.hub, state=self.b.state,
                                   scope=f"{self.b.address}|b", store_path=self.b.path, observed_at=1,
                                   attachments=self.b.path.parent / "attachments", clock=lambda: now[0])
            delta.supported(), delta.run()
        with mock.patch.object(NotesDeltaSync, "_take", lambda sync, store, item, mine, **kw:
                               not (blocked[0] and item["id"] == ids[0]) and take(sync, store, item, mine, **kw)):
            self.a.write(ids[0], "waits")
            for index in range(7):
                self.a.write(ids[1], f"typing {index}")
                self.a.sync()
                sync()
                now[0] += 5
            blocked[0], start = False, now[0]
            while self.b.store.get_note(ids[0]).body != "waits":
                now[0] += 60
                self.assertLessEqual(now[0] - start, 240)
                sync()



class NotesApp(unittest.TestCase):
    """The same rule in the Notes app's own sync."""
    def setUp(self):
        from notes_library_sync_unit import DeletionTests
        self.case = DeletionTests("test_pages_the_hub_lost_go_up_again")
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.a, self.b, self.hub = self.case.stores["a"], self.case.stores["b"], self.case.hub
        self.page = self.a.create_note(title="Page", body="old").id
        self.a.create_note(title="Other", body="other")
        self.case.round()

    def write(self, store, body):
        store.update_note(self.page, title="Page", body=body, runs=())

    def settled(self, *bodies, page):
        self.case.round("ababab")
        for store in (self.a, self.b):
            self.assertEqual(sorted(note.body for note in store.list_notes()), sorted([*bodies, "other"]))
            self.assertEqual(store.get_note(self.page).body, page)
        self.assertEqual(self.hub.rows[self.page]["body"], page)

    def put_back(self, *, versions=True):
        with sqlite3.connect(":memory:") as copy:
            self.b.connection.backup(copy)
            self.write(self.a, "newer")
            self.case.round()
            copy.backup(self.b.connection)
        if not versions:
            with self.b.connection:
                self.b.connection.execute("DELETE FROM metadata WHERE key LIKE 'cloud-ack:%'")

    def test_an_older_library(self):
        self.put_back()
        self.settled("newer", page="newer")

    def test_an_older_library_written_in(self):
        self.put_back()
        self.write(self.b, "old and more")
        self.settled("newer", "old and more", page="old and more")

    def test_an_older_library_that_was_never_synced(self):
        self.put_back(versions=False)
        self.settled("newer", "old", page="newer")

    def test_the_hub_has_an_older_text_again(self):
        self.write(self.a, "Tuesday")
        self.case.round()
        earlier = json.dumps([self.hub.rows, self.hub.revision])
        self.write(self.a, "Wednesday")
        self.case.round("a")
        self.hub.rows, self.hub.revision = json.loads(earlier)
        self.settled("Wednesday", page="Wednesday")


TEXT = "milk\neggs"
HERE = {"ticked": ({"start": 0, "end": 4, "style": "checklist"}, {"start": 5, "end": 9, "style": "checklist"},
                   {"start": 0, "end": 4, "style": "checked"}),
        "link": ({"start": 0, "end": 4, "style": "link", "href": "https://example.org/a"},),
        "highlight": ({"start": 0, "end": 4, "style": "highlight"},)}


def kept(stores, run):
    """The run is still on some page, at least on one device."""
    return any(any(run["style"] == other["style"] for note in store.list_notes() for other in note.runs)
               for store in stores)


class Formatting(Case):
    def stores(self):
        return [device.store for device in self.devices]

    def start(self):
        self.page = "00000000-0000-4000-8000-000000000001"
        self.a.make(self.page, "Page", TEXT)
        self.settle()

    def settle(self):
        self.round(4)

    def put(self, which, body, runs):
        {"a": self.a, "b": self.b}[which].store.update_note(self.page, title="Page", body=body, runs=runs)

    def test_formatting_here_text_there(self):
        for name, runs in HERE.items():
            with self.subTest(name):
                self.doCleanups(); self.setUp(); self.start()
                self.put("b", TEXT, runs)
                self.put("a", TEXT + "\nbread", ())
                self.settle()
                for store in self.stores():
                    self.assertIn(TEXT + "\nbread", [n.body for n in store.list_notes()])
                self.assertTrue(kept(self.stores(), runs[-1]), f"{name}: on no page any more")


class FormattingInTheApp(Formatting):
    def setUp(self):
        from notes_library_sync_unit import DeletionTests
        self.case = DeletionTests("test_pages_the_hub_lost_go_up_again")
        self.case.setUp()
        self.addCleanup(self.case.tearDown)

    def stores(self):
        return [self.case.stores[n] for n in "ab"]

    def start(self):
        self.page = self.case.stores["a"].create_note(title="Page", body=TEXT).id
        self.settle()

    def settle(self):
        self.case.round("abababab")

    def put(self, which, body, runs):
        self.case.stores[which].update_note(self.page, title="Page", body=body, runs=runs)


class DamagedRecords(Case):
    def damaged(self, key, value):
        ids = self.fill(2)
        with self.b.store.connection:
            self.b.store.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                                            (key.format(ids[0]), value))
        self.a.write(ids[1], "newer")
        self.round(3)
        self.assertEqual(sorted(n.body for n in self.b.store.list_notes()), sorted(n.body for n in self.a.store.list_notes()))
        self.assertIn("newer", [n.body for n in self.b.store.list_notes()])

    def test_damaged(self):
        for key in ("sync-version:{}", "sync-library"):
            for value in ("", "{", "null", "[]", "{}", '"x"', '{"etag": 3}'):
                with self.subTest(key=key, value=value):
                    self.doCleanups(); self.setUp(); self.damaged(key, value)


if __name__ == "__main__":
    unittest.main()
