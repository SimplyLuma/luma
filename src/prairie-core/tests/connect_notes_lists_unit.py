# SPDX-License-Identifier: Apache-2.0
"""A list changed on two or three devices between two syncs is one page afterwards (notes_merge), in the system's
sync and in the Notes app's own. Made-up lists."""
import copy
import json
import sqlite3
import unittest
from unittest import mock

from connect_notes_deletions_unit import Case, Device
from notes_merge_lines_unit import page, shown
from prairie_apps import notes_merge, notes_versions
from prairie_apps.connect_notes import NotesDeltaSync

BASE = ("- milk", "- eggs", "- bread")


class KeepsBoth:
    """What an earlier Notes does: it neither merges nor keeps the synced page."""
    @staticmethod
    def patches():
        return (mock.patch.object(notes_merge, "items", lambda *_a, **_k: None),
                mock.patch.object(notes_versions, "put_page", lambda *_a: None))


class OldDevice(Device):
    def sync(self):
        one, other = KeepsBoth.patches()
        with one, other:
            super().sync()


class System(Case):
    def stores(self):
        return [device.store for device in self.devices]

    def start(self, *lines, devices=2):
        while len(self.devices) < devices:
            self.device("abc"[len(self.devices)])
        self.page = self.a.store.create_note(title="List").id
        self.put(0, *(lines or BASE))
        self.settle()

    def sync(self, which):
        self.devices[which].sync()

    def settle(self):
        for _ in range(3):
            for which in range(len(self.stores())):
                self.sync(which)

    def sent(self):
        return len(self.hub.sent)

    def put(self, which, *lines, title="List"):
        new = page(*lines)
        self.stores()[which].update_note(self.page, title=title, body=new["body"], runs=tuple(new["runs"]))

    def lines(self, which):
        note = self.stores()[which].get_note(self.page)
        return shown({"body": note.body, "runs": note.runs})

    def one_page(self, *lines, pages=1):
        self.settle()
        for which, store in enumerate(self.stores()):
            self.assertEqual(len(store.list_notes()), pages, [note.title for note in store.list_notes()])
            self.assertEqual(self.lines(which), list(lines), which)
        sent = self.sent()
        self.settle()
        self.assertEqual(self.sent(), sent, "at rest")

    def test_two_boxes(self):
        self.start()
        self.put(0, "x milk", "- eggs", "- bread")
        self.put(1, "- milk", "x eggs", "- bread")
        self.one_page("x milk", "x eggs", "- bread")
        self.put(0, "- milk", "x eggs", "- bread")
        self.put(1, "x milk", "x eggs", "x bread")
        self.one_page("- milk", "x eggs", "x bread")

    def test_a_box_and_a_line(self):
        self.start()
        self.put(0, *BASE, "- tea")
        self.put(1, "- milk", "x eggs", "- bread")
        self.one_page("- milk", "x eggs", "- bread", "- tea")
        self.put(0, "- milk", "- bread", "- tea")
        self.put(1, "- milk", "x eggs", "x bread", "- tea", "- jam")
        self.one_page("- milk", "x bread", "- tea", "- jam")

    def test_a_line_added_after_a_box_was_ticked_elsewhere(self):
        self.start()
        self.put(0, "x milk", "- eggs", "- bread")
        self.put(1, *BASE, "- tea")
        self.one_page("x milk", "- eggs", "- bread", "- tea")

    def test_a_box_and_the_title_and_the_place(self):
        self.start()
        self.put(0, *BASE, title="Shop")
        self.put(1, "x milk", "- eggs", "- bread")
        folder = self.stores()[1].create_folder("Home").id
        self.stores()[1].move_note(self.page, folder)
        self.one_page("x milk", "- eggs", "- bread")
        for store in self.stores():
            note = store.get_note(self.page)
            self.assertEqual((note.title, note.folder_id), ("Shop", folder))

    def test_the_same_line_with_other_words_keeps_both(self):
        self.start()
        self.put(0, "- oat milk", "- eggs", "- bread")
        self.put(1, "x whole milk", "- eggs", "- bread")
        self.settle()
        for store in self.stores():
            self.assertEqual(sorted(shown({"body": note.body, "runs": note.runs})[0] for note in store.list_notes()),
                             ["- oat milk", "x whole milk"])

    def test_three_devices(self):
        self.start(devices=3)
        self.put(0, "x milk", "- eggs", "- bread")
        self.put(1, "- milk", "x eggs", "- bread", "- tea")
        self.put(2, "- milk", "- eggs", "x bread", "- jam")
        self.one_page("x milk", "x eggs", "x bread", *self.lines_added())

    def lines_added(self):
        self.settle()
        added = self.lines(0)[3:]
        self.assertEqual(sorted(added), ["- jam", "- tea"])
        return added

    def test_an_older_notes_in_the_account(self):
        self.old(1)
        self.start(devices=3)
        for which, tick in ((0, 0), (1, 1), (2, 2)):
            self.put(which, *(("x" if at == tick else "-") + line[1:] for at, line in enumerate(BASE)))
        self.settle()
        first = [self.lines(which) for which in range(3)]
        self.assertEqual(first, [first[0]] * 3)
        sent = self.sent()
        self.settle()
        self.assertEqual(self.sent(), sent, "at rest")

    def test_right_after_the_update(self):
        with KeepsBoth.patches()[1]:
            self.start()
        self.forget()
        self.put(0, "x milk", "- eggs", "- bread")
        self.put(1, "- milk", "x eggs", "- bread")
        self.one_page("x milk", "x eggs", "- bread")
        self.put(0, "x milk", "x eggs", "- bread", "- tea")
        self.put(1, "x milk", "- eggs", "- bread")
        self.one_page("x milk", "- eggs", "- bread", "- tea")

    def test_the_update_adds_the_pages_that_were_synced(self):
        with KeepsBoth.patches()[1]:
            self.start()
        self.forget()
        self.settle()
        self.put(0, *BASE, "- tea")
        self.put(1, "- milk", "- eggs", "x bread")
        self.one_page("- milk", "- eggs", "x bread", "- tea")

    def forget(self):
        for device in self.devices:
            device.record.pop("pages_kept", None)

    def test_a_damaged_record(self):
        self.start()
        for value in ("", "{", "null", json.dumps({"title": "List"})):
            with self.stores()[1].connection as connection:
                connection.execute("UPDATE note_synced SET page=?", (value,))
            done = self.lines(0)
            self.put(0, "x milk", *done[1:])
            self.put(1, *done[:2], "x bread")
            self.one_page("x milk", done[1], "x bread")

    def test_a_backup_put_back(self):
        self.start()
        with sqlite3.connect(":memory:") as copy:
            self.stores()[1].connection.backup(copy)
            self.put(0, "x milk", "- eggs", "- bread", "- tea")
            self.settle()
            copy.backup(self.stores()[1].connection)
        self.put(1, "- milk", "x eggs", "- bread")
        self.one_page("x milk", "x eggs", "- bread", "- tea")

    def test_edited_live(self):
        self.start()
        self.stores()[1].put_page_state(self.page, b"", b"", {})
        self.put(0, *BASE, "- tea")
        self.put(1, "x milk", "- eggs", "- bread")
        self.settle()
        self.assertEqual(len(self.stores()[1].list_notes()), 2, "its document merges it, not this")

    def test_what_is_kept_goes_with_the_page(self):
        self.start()
        store = self.stores()[0]
        self.assertEqual(notes_versions.pages(store), {self.page})
        store.soft_delete_note(self.page)
        self.assertEqual(notes_versions.pages(store), set())
        store.restore_note(self.page)
        self.settle()
        self.put(0, "x milk", "- eggs", "- bread")
        self.settle()
        self.assertEqual(notes_versions.pages(store), {self.page})
        with store.connection:
            store.connection.execute(f"DELETE FROM metadata WHERE key='{self.record_key}{self.page}'")
        self.assertEqual(notes_versions.pages(store), set(), "with the record of its version")
    record_key = "sync-version:"

    def test_which_pages_are_kept(self):
        self.start()
        store = self.stores()[0]
        long = {name: store.create_note(title=name).id for name in ("text", "list", "longest")}
        for name, lines in (("text", ["word " * 600]), ("list", ["- " + "word " * 600]), ("longest", ["- " + "word " * 40000])):
            new = page(*lines)
            store.update_note(long[name], title=name, body=new["body"], runs=tuple(new["runs"]))
        self.settle()
        self.assertEqual(notes_versions.pages(store), {self.page, long["list"]})

    def test_the_host_has_a_newer_version_when_this_one_is_sent(self):
        self.start()
        self.put(0, *BASE, "- tea")
        self.put(1, "x milk", "- eggs", "- bread")
        pull = NotesDeltaSync._pull

        def late(sync):
            result = pull(sync)
            if sync.device_id == "b" and late.first:
                late.first = False
                self.sync(0)
            return result
        late.first = True
        with mock.patch.object(NotesDeltaSync, "_pull", late):
            self.sync(1)
        self.assertEqual(self.lines(1), ["x milk", "- eggs", "- bread", "- tea"], "in the same pass")
        self.one_page("x milk", "- eggs", "- bread", "- tea")

    def test_stopped_between_the_merge_and_the_send(self):
        self.start()
        self.put(0, *BASE, "- tea")
        self.put(1, "x milk", "- eggs", "- bread")
        self.sync(0)
        state = json.dumps(self.b.state)
        with mock.patch.object(NotesDeltaSync, "_exchange", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.sync(1)
        self.b.state = json.loads(state)
        self.put(1, *self.lines(1), "- jam")
        self.one_page("x milk", "- eggs", "- bread", "- tea", "- jam")

    def host_went_back(self, writes=1):
        """Another device wrote there since, without the version this one sent."""
        self.start()
        then = copy.deepcopy((self.hub.rows, self.hub.revision))
        self.put(0, *BASE, "- tea", "- jam")
        self.sync(0)
        self.put(0, "x milk", *BASE[1:], "- tea", "- jam", title="Shop")
        self.sync(0)
        self.hub.rows, self.hub.revision = then
        for count in range(writes):
            self.put(1, *BASE, *["- rice"] * (count + 1))
            self.sync(1)
        self.put(0, "x milk", *BASE[1:], "- tea", "- jam", "- oil", title="Shop")
        self.settle()
        for store in self.stores():
            there = {line for note in store.list_notes() for line in note.body.split("\n")}
            self.assertLessEqual({"tea", "jam", "oil", "rice"}, there)

    def test_the_host_went_back_and_another_device_wrote_there(self):
        self.host_went_back()

    def test_the_host_went_back_and_is_further_than_before(self):
        self.host_went_back(writes=6)

    def test_the_last_line_deleted_there_while_this_page_changes(self):
        """It looks the same as a host that went back: both stay. With another of the last lines there, it is one."""
        self.start()
        self.put(0, *BASE, "- tea", "- jam")
        self.settle()
        self.put(0, "x milk", *BASE[1:], "- tea", "- jam")
        self.put(1, *BASE, "- tea")
        self.one_page("x milk", *BASE[1:], "- tea")
        self.put(0, "x milk", *BASE[1:], "- tea", "- oil")
        self.settle()
        self.put(0, "x milk", "x eggs", "- bread", "- tea", "- oil")
        self.put(1, "x milk", *BASE[1:], "- tea")
        self.sync(1)
        self.settle()
        self.assertEqual([len(store.list_notes()) for store in self.stores()], [2, 2])

    def test_the_answer_was_lost(self):
        self.start()
        self.put(1, *BASE, "- tea")
        self.hub.lose_answer = True
        with self.assertRaises(Exception):
            self.sync(1)
        self.sync(0)
        self.put(0, "- milk", "- eggs", "- tea", "- rice")
        self.sync(0)
        self.put(1, "x milk", "- eggs", "- bread", "- tea")
        self.one_page("x milk", "- eggs", "- tea", "- rice")

    def test_ticked_there_and_the_line_perhaps_changed_here(self):
        """The host counts a page with another tick as the same version: it is not sent over unseen."""
        self.start()
        self.put(0, "x milk", "- eggs", "- bread")
        self.put(1, "- eggs", "- bread", "- cream")
        self.settle()
        for store in self.stores():
            there = [shown({"body": note.body, "runs": note.runs}) for note in store.list_notes()]
            self.assertIn(["x milk", "- eggs", "- bread"], there)
            self.assertIn(["- eggs", "- bread", "- cream"], there)
            self.assertEqual(len(there), 2)
        sent = self.sent()
        self.settle()
        self.assertEqual(self.sent(), sent, "at rest")

    def kept(self, store):
        return [tuple(row) for row in store.connection.execute("SELECT note_id,page FROM note_synced")]

    def test_nothing_is_kept_of_pages_gone_for_good(self):
        self.start()
        store = self.stores()[0]
        with sqlite3.connect(store.path) as older:      # any program, without foreign keys
            older.execute("UPDATE notes SET deleted_at='2026-12-01' WHERE id=?", (self.page,))
        self.assertEqual(self.kept(store), [])
        store.restore_note(self.page)
        self.settle()
        self.put(0, "- secret")
        self.settle()
        self.assertIn("secret", str(self.kept(store)))
        self.put(0, "")
        self.settle()
        self.assertNotIn("secret", str(self.kept(store)))
        with store.connection:
            store.connection.execute("DELETE FROM notes WHERE id=?", (self.page,))
        self.assertEqual(self.kept(store), [])

    def test_a_list_too_long_to_keep_replaces_the_earlier_one(self):
        self.start()
        self.put(0, "- " + "word " * 40000)
        self.settle()
        self.assertEqual([self.kept(store) for store in self.stores()], [[], []])

    def test_deleted_and_brought_back_with_a_change_there(self):
        self.start()
        self.stores()[0].soft_delete_note(self.page)
        self.stores()[0].restore_note(self.page)
        self.put(0, *BASE, "- tea")
        self.put(1, "x milk", "- eggs", "- bread")
        self.settle()
        there = {line for note in self.stores()[0].list_notes() for line in shown({"body": note.body, "runs": note.runs})}
        self.assertLessEqual({"x milk", "- tea"}, there)

    def test_another_owner(self):
        self.start()
        self.stores()[0].forget_versions()
        self.assertEqual(notes_versions.pages(self.stores()[0]), set())

    def old(self, which):
        self.devices[which] = OldDevice(self.root, "old", self.hub)
        self.addCleanup(self.devices[which].store.close)


class App(System):
    record_key = "cloud-ack:"

    def setUp(self):
        from notes_library_sync_unit import DeletionTests
        self.case = DeletionTests("test_pages_the_hub_lost_go_up_again")
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.hub, self.older = self.case.hub, set()

    def stores(self):
        return list(self.case.stores.values())

    def start(self, *lines, devices=2):
        if devices == 3:
            self.case.syncs["c"] = self.case.device("c", 3)
        self.page = self.stores()[0].create_note(title="List").id
        self.put(0, *(lines or BASE))
        self.settle()

    def sync(self, which):
        patches = KeepsBoth.patches() if which in self.older else ()
        for patch in patches:
            patch.start()
        try:
            self.assertEqual(self.case.syncs["abc"[which]].run(), "Notes synced")
        finally:
            for patch in patches:
                patch.stop()

    def old(self, which):
        self.older.add(which)

    def forget(self):
        for store in self.stores():
            with store.connection:
                store.connection.execute("DELETE FROM metadata WHERE key='cloud-pages-kept'")

    def test_the_host_has_a_newer_version_when_this_one_is_sent(self):
        from prairie_apps.connect_sync import ConnectError
        self.start()
        self.put(0, *BASE, "- tea")
        self.put(1, "x milk", "- eggs", "- bread")
        syncs, first = self.case.syncs["b"], [True]
        ask = syncs._request

        def late(method, path, value=None):
            if method == "POST" and path == "notes/changes" and first.pop():
                self.sync(0)
            return ask(method, path, value)
        with mock.patch.object(syncs, "_request", late), self.assertRaises(ConnectError):
            self.sync(1)
        self.one_page("x milk", "- eggs", "- bread", "- tea")

    test_stopped_between_the_merge_and_the_send = test_another_owner = None


if __name__ == "__main__":
    unittest.main()
