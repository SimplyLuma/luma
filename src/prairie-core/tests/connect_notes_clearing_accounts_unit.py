#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Pages cleared from Recently Deleted, and the accounts: another one signed in and back, "Sync what's on this
computer", a lost sync state, a library put back from a backup. Delete Now under one account clears nothing in another,
and what was cleared neither comes back nor goes up. Real sign-ins, two devices, two accounts; all content is made up."""
from __future__ import annotations

import os
import unittest
from unittest import mock

import connect_adopt_unit as adopting
import connect_library_unit as base
from connect_notes_accounts_versions_unit import Gate
from connect_notes_clearing_unit import ClearingHub, clear
from prairie_apps import connect_services as services, connect_sync as sync, notes_clearing


class ClearingAccount(ClearingHub, base.RecordingAccount):
    def __init__(self, number, **options):
        super().__init__(number=number, **options)


class Clearing:
    """For a LibraryCase whose accounts take Delete Now."""
    def setUp(self):
        patch = mock.patch.object(notes_clearing, "CLEARING", True)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.hub.accounts = {"A": ClearingAccount(1), "B": ClearingAccount(2)}

    def open(self, count=3):
        """``count`` pages on both devices of A, all synced."""
        self.join("A")
        self.join("A", self.other)
        self.ids = [self.write(f"p{n}", f"text {n}") for n in range(count)]
        self.round()

    def round(self, times=2):
        for _ in range(times):
            self.sync()
            self.sync(self.other)

    def delete(self, *ids, env=None):
        for page in ids:
            self.store(env).soft_delete_note(page)

    def says(self, env=None) -> bool:
        """What the question of Delete Now says: from all your devices."""
        with mock.patch.dict(os.environ, env or self.env, clear=True):
            return notes_clearing.reaches_every_device(self.store(env), self.store(env).deleted_stamps())

    def delete_now(self, *ids, env=None, says=None):
        told = self.says(env)
        if says is not None:
            self.assertEqual(told, says)
        clear(self.store(env), *ids, everywhere=told)

    def bin(self, env=None):
        return sorted(note.body for note in self.store(env).list_notes(deleted=True))

    def there(self, name="A"):
        """The account's live pages."""
        return sorted(row["body"] for row in self.hub.accounts[name].rows.values() if not row["deleted"])

    def wishes(self, name="A"):
        return [entry["id"] for payload in self.hub.accounts[name].sent for entry in payload.get("cleared", ())]

    def cleared_there(self, name="A"):
        return {page for page, row in self.hub.accounts[name].rows.items() if row.get("cleared")}

    def settled(self):
        self.round(3)
        before = [(account.posts, account.revision) for account in self.hub.accounts.values()]
        self.round()
        self.assertEqual([(account.posts, account.revision) for account in self.hub.accounts.values()], before)
        for env in (self.env, self.other):
            self.assertTrue(all((*self.bodies(env), *self.bin(env))), "no page without its text")
        for name in "AB":
            self.assertTrue(all(self.there(name)))

    def lose_state(self, env=None):
        sync.state_file(env or self.env).unlink(missing_ok=True)


class Switching(Clearing, Gate):
    """Another account here, and the first one back."""
    locals().update({name: None for name in dir(Gate) if name.startswith("test_")})

    def test_cleared_before_another_account_signed_in(self):
        """The deletion and Delete Now are A's. They wait while B is here, and go up when A is back."""
        for lost in ("", "before", "under B", "after"):
            with self.subTest(state_lost=lost):
                self.setUp()
                self.open()
                self.delete(self.ids[0])
                self.delete_now(self.ids[0], says=True)
                if lost == "before":
                    self.lose_state()
                self.switch("B")
                self.sync()
                if lost == "under B":
                    self.lose_state()
                self.sync()
                self.assertEqual((self.there("B"), self.wishes("B"), self.there()), ([], [], ["text 0", "text 1", "text 2"]))
                self.switch("A")
                if lost == "after":
                    self.lose_state()
                self.round()
                self.assertEqual((self.there(), self.bodies(), self.bodies(self.other)), (["text 1", "text 2"],) * 3)
                self.assertEqual((self.bin(), self.bin(self.other)), ([], []))
                self.settled()

    def test_deleted_for_one_account_and_cleared_under_the_other(self):
        """The deletion was A's and goes up. Delete Now was said where only this computer was meant."""
        self.open()
        self.delete(self.ids[0])
        self.switch("B")
        self.sync()
        self.delete_now(self.ids[0], says=False)
        self.sync()
        self.switch("A")
        self.round()
        self.assertEqual((self.there(), self.bodies(), self.bin()), (["text 1", "text 2"], ["text 1", "text 2"], []))
        self.assertEqual((self.bin(self.other), self.wishes()), (["text 0"], []))
        self.settled()

    def test_known_as_deleted_and_cleared_under_the_other(self):
        self.open()
        self.delete(self.ids[0])
        self.round()
        self.switch("B")
        self.sync()
        self.delete_now(self.ids[0], says=False)
        self.sync()
        self.switch("A")
        self.round()
        self.assertEqual((self.bin(), self.bin(self.other), self.wishes(), self.wishes("B")), ([], ["text 0"], [], []))
        self.settled()

    def test_deleted_and_cleared_under_the_other(self):
        """Nothing done here while B was signed in is A's: A's page is back, whole."""
        for lost in (False, True):
            with self.subTest(state_lost=lost):
                self.setUp()
                self.open()
                self.switch("B")
                self.sync()
                self.delete(self.ids[0])
                self.delete_now(self.ids[0], says=False)
                self.sync()
                self.switch("A")
                if lost:
                    self.lose_state()
                self.round()
                self.assertEqual((self.there(), self.bodies()), (["text 0", "text 1", "text 2"],) * 2)
                self.assertEqual((self.store().cleared_pages(), self.wishes()), ({}, []))
                self.settled()

    def test_the_question_once_notes_does_not_sync_here(self):
        """A Notes window in a sandbox can't read Connect's switches, only the library."""
        def offered():
            return self.store().connection.execute("SELECT 1 FROM metadata WHERE key='sync-clears'").fetchone() is not None
        self.open()
        self.assertTrue(offered() and self.says())
        directory = sync.connect_data_directory(self.env)
        services.save_enabled(directory, {service: False for service in services.SERVICE_IDS}, self.env)
        self.assertFalse(self.says())
        self.sync()
        self.assertFalse(offered())
        services.save_enabled(directory, {service: service == "notes" for service in services.SERVICE_IDS}, self.env)
        self.sync()
        self.assertTrue(offered() and self.says())
        self.switch("B")
        self.assertFalse(self.says())
        self.sync()
        self.assertFalse(offered())

    def test_cleared_signed_out(self):
        self.open()
        self.delete(self.ids[0])
        self.round()
        self.leave()
        self.delete_now(self.ids[0], says=False)
        self.delete(self.ids[1])
        self.delete_now(self.ids[1], says=False)
        self.join("A")
        self.round()
        self.assertEqual((self.there(), self.bodies(), self.bin(), self.bin(self.other)),
                         (["text 2"], ["text 2"], [], ["text 0", "text 1"]))
        self.assertEqual(self.wishes(), [])
        self.settled()

    def test_the_wish_of_one_account_waits_for_it(self):
        """Told that it goes from all devices, then B signed in before the next pass."""
        self.open()
        self.delete(self.ids[0])
        self.round()
        self.delete_now(self.ids[0], says=True)
        self.switch("B")
        self.sync()
        self.assertEqual((self.wishes("B"), self.cleared_there("B"), self.bin(self.other)), ([], set(), ["text 0"]))
        self.switch("A")
        self.round()
        self.assertEqual((self.wishes(), self.bin(self.other)), ([self.ids[0]], []))
        self.settled()


class PutBack(Clearing, Gate):
    """The library from a backup, the sync state kept or lost."""
    locals().update({name: None for name in dir(Gate) if name.startswith("test_")})

    def each(self, history):
        for lost in (False, True):
            with self.subTest(state_lost=lost):
                self.setUp()
                self.open()
                history(lost)

    def again(self, saved, lost):
        self.put_back(saved)
        if lost:
            self.lose_state()
        self.round()

    def test_from_before_the_deletion(self):
        """Delete Now was said since: the page goes again, as on a device that was off meanwhile."""
        def history(lost):
            saved = self.save("saved")
            self.delete(self.ids[0])
            self.round()
            self.delete_now(self.ids[0], says=True)
            self.round()
            self.assertEqual((self.bin(), self.bin(self.other)), ([], []))
            self.again(saved, lost)
            self.assertEqual((self.there(), self.bodies(), self.bodies(self.other)), (["text 1", "text 2"],) * 3)
            self.assertEqual((self.bin(), self.bin(self.other)), ([], []))
            self.settled()

        self.each(history)

    def test_from_before_the_deletion_with_text_never_sent(self):
        def history(lost):
            self.edit(self.ids[0], "never sent")
            saved = self.save("saved")
            self.delete(self.ids[0], env=self.other)
            self.sync(self.other)
            self.delete_now(self.ids[0], env=self.other, says=True)
            self.sync(self.other)
            self.again(saved, lost)
            self.assertEqual((self.there(), self.bodies(), self.bin()), (["text 1", "text 2"], ["text 1", "text 2"], ["never sent"]))
            self.settled()
            self.assertEqual(self.bin(), ["never sent"])
        self.each(history)

    def test_from_when_it_lay_in_recently_deleted(self):
        """Delete Now was said of this very page: it goes again."""
        def history(lost):
            self.delete(self.ids[0])
            self.round()
            saved = self.save("saved")
            self.delete_now(self.ids[0], says=True)
            self.round()
            self.again(saved, lost)
            self.store(self.other).set_note_favorite(self.ids[1], True)     # something moves there: the host is read
            self.sync(self.other), self.round()
            self.assertEqual((self.there(), self.bodies(), self.bin()), (["text 1", "text 2"], ["text 1", "text 2"], []))
            self.settled()
        self.each(history)

    def test_from_when_it_was_cleared_and_brought_back_since(self):
        """The copy says "cleared"; the other device brought the page back and wrote in it after that."""
        def history(lost):
            self.delete(self.ids[0])
            self.round()
            clear(self.store(), self.ids[0])        # its 30 days here were over
            saved = self.save("saved")
            self.store(self.other).restore_note(self.ids[0])
            self.edit(self.ids[0], "written after", self.other)
            self.round(), self.sync(self.other)
            self.assertIn("written after", self.bodies())
            self.again(saved, lost)
            self.assertEqual((self.there(), self.bodies()), (["text 1", "text 2", "written after"],) * 2)
            self.settled()
        self.each(history)

    def test_with_a_wish_that_was_passed_on(self):
        """The same page was written again and deleted again since: the old wish is not about that deletion."""
        def history(lost):
            self.delete(self.ids[0])
            self.round()
            self.store(self.other).restore_note(self.ids[0])
            self.delete_now(self.ids[0], says=True)
            saved = self.save("saved")
            self.round()
            self.edit(self.ids[0], "written after", self.other)
            self.round()
            self.delete(self.ids[0], env=self.other)
            self.sync(self.other)
            self.again(saved, lost)
            self.assertEqual((self.there(), self.bin(self.other)), (["text 1", "text 2"], ["written after"]))
            self.assertEqual(self.cleared_there(), set())
            self.settled()
        self.each(history)


class Adopted(Clearing, adopting.Adopt):
    """"Sync what's on this computer": a library of no known account taken into the one signed in."""
    locals().update({name: None for name in dir(adopting.Adopt) if name.startswith("test_")})

    def setUp(self):
        super().setUp()
        for env in (self.env, self.other):
            services.save_enabled(sync.connect_data_directory(env), {s: s == "notes" for s in services.SERVICE_IDS}, env)

    def adopt(self, name):
        self.write("new", "only here")      # else the library is recognised and nothing is asked
        self.signed_out_at_the_update()
        self.join(name)
        self.sync()
        _asked, held = self.ask()
        self.assertEqual(held, {"notes"}, "the question is asked")
        self.assertTrue(self.say())
        self.sync()
        self.sync()

    def both_have_them(self):
        """A and B have the same pages: B took this library once. It is A's again."""
        self.open()
        self.adopt("B")
        self.assertEqual(self.there("B"), ["only here", "text 0", "text 1", "text 2"])
        self.adopt("A")

    def test_cleared_for_one_account_then_taken_into_another(self):
        self.both_have_them()
        owed, known = self.ids[:2]
        self.delete(known)
        self.round()
        self.delete(owed)
        self.delete_now(owed, known, says=True)
        before = self.hub.holds("B")
        self.adopt("B")
        self.assertEqual(set(self.there("B")), {text for _title, text, _gone in before[0].values()} | {"only here"})
        self.assertEqual((self.wishes("B"), self.cleared_there("B")), ([], set()))
        self.assertEqual(set(self.bodies()), set(self.there("B")), "B's pages are here, whole")
        self.assertEqual(self.store().cleared_pages(), {})

    def test_a_cleared_page_the_account_never_had_does_not_go_up(self):
        self.open()
        self.delete(self.ids[0])
        self.delete_now(self.ids[0], says=True)
        self.adopt("B")
        self.assertEqual((self.there("B"), self.bodies()), (["only here", "text 1", "text 2"],) * 2)
        self.assertEqual((self.bin(), self.wishes("B")), ([], []))

    def test_delete_now_in_the_other_account_leaves_what_was_deleted_for_this_one(self):
        """In Recently Deleted here with A's text; B has the page with its own, deleted and cleared on B's device, at
        the very revision this library remembers of A's deletion."""
        self.both_have_them()
        page = self.ids[0]
        self.edit(page, "written for A")
        self.round()
        self.delete(page)
        self.sync()
        remembered = self.store().account_deletion(page)["rev"]
        there = self.hub.accounts["B"]
        there.rows[page].update(deleted=True, rev=remembered)
        there.revision = max(there.revision, remembered) + 1
        self.adopt("B")
        self.assertEqual(self.store().account_deletion(page)["rev"], remembered)
        there.revision += 1
        there.rows[page].update(cleared=there.revision, title="", body="", attachments=[], etag="", meta=None)
        self.sync()
        self.sync()
        self.assertEqual(self.bin(), ["written for A"])

    def test_delete_now_after_the_library_was_taken(self):
        """From then on it is B's library like any other."""
        self.open()
        self.adopt("B")
        self.delete(self.ids[0])
        self.sync()
        self.delete_now(self.ids[0], says=True)
        self.sync()
        self.assertEqual((self.wishes("B"), self.cleared_there("B"), self.wishes()), ([self.ids[0]], {self.ids[0]}, []))
        self.assertIn("text 0", self.there("A"))


if __name__ == "__main__":
    unittest.main()
