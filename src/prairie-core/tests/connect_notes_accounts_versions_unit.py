# SPDX-License-Identifier: Apache-2.0
"""Where the holding-back of a library (connect_library) meets the versions kept in it (notes_versions). Made-up data."""
import unittest
from unittest import mock

import connect_adopt_unit as adopting
import connect_library_unit as base
import connect_notes_apart_unit as apart
from prairie_apps import connect_adopt, connect_library as library, connect_sync as sync, notes_versions


def bodies(store, deleted=False):
    return sorted(n.body for n in store.list_notes(deleted=deleted))


class Adopted(adopting.Adopt):
    """"Sync what's on this computer" for a library that was synced before, so it has versions, and whose owner is
    no longer written down (libraries.json and the sync state are gone)."""
    locals().update({name: None for name in dir(adopting.Adopt) if name.startswith("test_")})

    def setUp(self):
        super().setUp()
        from prairie_apps import connect_services as services
        for env in (self.env, self.other):
            services.save_enabled(sync.connect_data_directory(env), {s: s == "notes" for s in services.SERVICE_IDS}, env)

    def hub_pages(self, name):
        return {n["title"]: n["body"] for n in self.hub.accounts[name].notes.values() if not n.get("deleted")}

    def synced(self, *names):
        self.join("A"); self.ids = {name: self.write(name, f"{name} text") for name in names}; self.sync(); self.sync()

    def adopt(self, name):
        self.write("new", "only here")      # else the library is recognised and nothing is asked
        self.signed_out_at_the_update(); self.join(name); self.sync()
        asked, services = self.ask()
        self.assertEqual(services, {"notes"}, "the question is asked")
        self.assertTrue(self.say()); self.sync(); self.sync()

    def test_a_page_in_recently_deleted_is_never_deleted_in_the_account(self):
        """connect_adopt: "In Recently Deleted here: never deleted in the account. The account's page comes back"."""
        self.synced("one", "two", "three")
        self.store().soft_delete_note(self.ids["one"])
        self.adopt("A")
        self.assertIn("one", self.hub_pages("A"))

    def test_different_in_the_account_keeps_both(self):
        """The account's is the page, this device's a page of its own; here only unchanged since it was synced."""
        self.synced("one", "two", "three")
        self.join("A", self.other); self.sync(self.other)
        self.edit(self.ids["one"], "newer, from the other device", self.other); self.sync(self.other)
        self.adopt("A")
        self.assertEqual(self.hub_pages("A")["one"], "newer, from the other device")

    def other_account_has_it(self):
        """A and B both have the pages: B took this library once."""
        self.synced("one", "two", "three")
        self.adopt("B")
        self.assertEqual({"one", "two", "three", "new"}, set(self.hub_pages("B")))

    def test_what_was_written_for_one_account_is_kept_when_the_other_takes_the_library(self):
        self.other_account_has_it()
        self.edit(self.ids["one"], "written for B"); self.sync()
        self.join("A", self.other); self.sync(self.other)
        self.edit(self.ids["one"], "newer in A", self.other); self.edit(self.ids["two"], "newer two in A", self.other); self.sync(self.other)
        self.adopt("A")
        here = bodies(self.store()) + bodies(self.store(), True)
        self.assertIn("newer in A", here); self.assertIn("newer two in A", here)
        self.assertIn("written for B", here)

    def test_the_accounts_text_stays_on_its_page_when_this_one_is_later(self):
        """B's text follows A's here; A's is what A has. Adopted into A: A's keeps the page, B's beside it."""
        self.other_account_has_it()
        self.edit(self.ids["one"], "written for B"); self.sync()
        self.adopt("A")
        self.assertEqual(self.hub_pages("A")["one"], "one text")
        self.assertIn("written for B", self.hub_pages("A").values())

    def test_a_page_deleted_for_one_account_stays_in_the_other(self):
        self.other_account_has_it()
        self.store().soft_delete_note(self.ids["one"]); self.sync()
        self.assertNotIn("one", self.hub_pages("B"))
        self.adopt("A")
        self.assertIn("one", self.hub_pages("A"))

    def test_deleted_under_b_not_yet_sent_then_adopted_by_a(self):
        self.other_account_has_it()
        self.store().soft_delete_note(self.ids["one"])
        self.adopt("A")
        self.assertIn("one", self.hub_pages("A"))


    def test_no_version_of_another_account_is_left(self):
        """Recognised, emptied, or taken over on the person's answer: what the library has of versions then."""
        from prairie_apps import notes_versions
        for how in ("recognised", "emptied", "adopted"):
            with self.subTest(how=how):
                self.setUp(); self.synced("one", "two")
                left = []
                real, real_adopt = library.Libraries.start_over, adopting.adopt._forget
                def spy(real):
                    def call(libraries, *a, **kw):
                        real(libraries, *a, **kw)
                        if a[0] == 'notes': left.append((notes_versions.rows(self.store()), notes_versions.library(self.store())))
                    return call
                if how == "emptied":
                    with self.store().connection as c: c.execute("DELETE FROM notes")
                with mock.patch.object(library.Libraries, "start_over", spy(real)), mock.patch.object(adopting.adopt, "_forget", spy(real_adopt)):
                    if how == "adopted": self.adopt("A")
                    else: self.signed_out_at_the_update(); self.join("A"); self.sync()
                self.assertEqual(left, [({}, None)])


class Gate(base.LibraryCase):
    """Another account and back, with real sign-ins: no version synced with one counts for the other."""
    ON = ("notes",)

    def open(self, n=6):
        self.join("A"); self.join("A", self.other)
        self.ids = [self.write(f"p{i}", f"text {i}") for i in range(n)]
        self.sync(); self.sync(self.other)

    def all(self, name="A"):
        return sorted(n["body"] for n in self.hub.accounts[name].notes.values() if not n.get("deleted"))

    def back(self, env=None):
        for _ in range(3):
            self.sync(); self.sync(self.other)

    def test_another_account(self):
        self.open(); self.store().soft_delete_note(self.ids[5]); self.back(); self.store().soft_delete_note(self.ids[4])
        self.switch("B")
        for _ in range(4):
            self.sync()
        self.assertEqual((self.bodies(), self.all("B")), ([f"text {i}" for i in range(4)], []))

    def test_another_account_and_back(self):
        for lost in ("", "state before", "state after"):
            for many in (1, 70):
                with self.subTest(lost=lost, many=many):
                    self.setUp(); self.open(4)
                    if lost == "state before":
                        sync.state_file(self.env).unlink()
                    self.switch("B"); self.sync()
                    for n in range(many):
                        self.edit(self.ids[0], f"on B {n}")
                        if n % 9 == 0: self.sync()
                    self.edit(self.ids[1], "newer", self.other); self.edit(self.ids[0], "newer 0", self.other); self.sync(self.other)
                    self.switch("A")
                    if lost == "state after":
                        sync.state_file(self.env).unlink()
                    self.back()
                    self.assertEqual(self.all(), ["newer", "newer 0", "text 2", "text 3"])
                    self.assertEqual(self.bodies(), sorted(["newer", "newer 0", "text 2", "text 3", f"on B {many - 1}"]))
                    self.assertEqual(self.bodies(self.other), self.all())

    def test_a_page_of_b_after_the_return_when_the_sync_state_is_lost(self):
        """Only the sync state says that a page is from another account's time ("withheld")."""
        self.join("A"); self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); self.write("b", "of B")
        self.switch("A"); self.sync(); self.sync()
        self.assertEqual(self.all(), ["of A"])
        sync.state_file(self.env).unlink(); self.sync(); self.sync()
        self.assertEqual(self.all(), ["of A"])

    def put_back(self, saved):
        path = sync.notes_store_path(self.env); self.close()
        for name in ("-wal", "-shm"):
            (path.parent / (path.name + name)).unlink(missing_ok=True)
        path.write_bytes(saved.read_bytes())

    def save(self, name):
        saved = sync.notes_store_path(self.env).parent / name
        self.store().connection.execute("VACUUM INTO ?", (str(saved),))
        return saved

    def store(self, env=None):
        store = super().store(env); self.__dict__.setdefault("opened", []).append(store)
        return store

    def close(self):
        while self.__dict__.get("opened"):
            self.opened.pop().close()

    def test_a_backup_of_before_the_switch(self):
        """Put back under B, under A before its first pass, or after it; with the state, or the state lost. The other
        device wrote newer text meanwhile."""
        for when in ("under B", "before the first pass", "after it"):
            for lost in (False, True):
                with self.subTest(when=when, lost=lost):
                    self.setUp(); self.open(3); saved = self.save("saved")
                    self.edit(self.ids[0], "later"); self.sync(); self.sync(self.other)
                    self.edit(self.ids[1], "newer", self.other); self.sync(self.other)
                    self.switch("B"); self.sync(); self.edit(self.ids[2], "of B"); self.sync()
                    def accident():
                        self.put_back(saved)
                        if lost: sync.state_file(self.env).unlink(missing_ok=True)
                    if when == "under B": accident(); self.sync()
                    self.switch("A")
                    if when == "before the first pass": accident()
                    self.sync()
                    if when == "after it": accident()
                    self.back()
                    self.assertEqual(self.all(), ["later", "newer", "text 2"])
                    self.assertEqual(self.bodies(self.other), self.all())
                    self.assertLessEqual(set(self.all()), set(self.bodies()))
                    self.assertLessEqual(set(self.bodies()) - set(self.all()), {"of B"})


class PutBack(Gate):
    """A copy of the library that says it is another account's, or was used under another sign-in."""
    locals().update({name: None for name in dir(Gate) if name.startswith("test_")})

    def reason(self):
        return library.held_row("notes", self.env).get("held_reason", "")

    def titles_kept(self):
        return set(self.bodies())

    def of_b(self):
        """Saved under B from a library that is B's."""
        self.join("A"); self.write("a", "of A"); self.sync()
        self.join("B", self.other); self.write("b", "of B", self.other); self.sync(self.other)
        path = sync.notes_store_path(self.other).parent / "saved"
        self.store(self.other).connection.execute("VACUUM INTO ?", (str(path),))
        return path

    def test_made_under_b_then_under_a(self):
        for lost in (False, True):
            with self.subTest(lost=lost):
                self.setUp(); self.join("A"); one = self.write("a", "of A"); self.sync()
                self.switch("B"); self.sync(); self.edit(one, "of B, in a page of A"); self.write("b", "of B"); saved = self.save("saved")
                self.store().soft_delete_note(next(n.id for n in self.store().list_notes() if n.body == "of B"))
                self.switch("A"); self.sync(); self.sync()
                self.put_back(saved)
                if lost: sync.state_file(self.env).unlink()
                for _ in range(3): self.sync()
                self.assertEqual((self.all(), self.reason()), (["of A"], ""))
                self.assertLessEqual({"of A", "of B", "of B, in a page of A"}, self.titles_kept())
                self.edit(one, "more of A"); self.sync()
                self.assertEqual(self.all(), ["more of A"])

    def test_put_back_while_signed_out(self):
        self.join("A"); self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); self.write("b", "of B"); saved = self.save("saved")
        self.switch("A"); self.sync(); self.sync()
        self.put_back(saved); self.join("A")
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_library_of_another_account_is_held_and_asked_about(self):
        saved = self.of_b(); self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.all("B"), self.bodies()), (["of A"], ["of B"], ["of B"]))
        self.assertEqual((self.reason(), library.held_row("notes", self.env).get("answers")), (library.OWNER_UNKNOWN, True))

    def test_the_answer_takes_it_and_it_is_then_the_accounts(self):
        saved = self.of_b(); self.put_back(saved); self.sync()
        asked = sync.status(environment=self.env, http=self.hub)["library_question"]
        self.assertTrue(connect_adopt.answer("adopt", **asked, services=["notes"], environment=self.env, http=self.hub))
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.all("B"), self.reason()), (["of A", "of B"], ["of B"], ""))
        self.assertEqual(self.owner()["account"], library._load(self.env)["signed_in"]["account"])

    def test_back_to_its_own_library(self):
        saved = self.of_b(); mine = self.save("mine"); self.put_back(saved); self.sync(); self.put_back(mine)
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.bodies(), self.reason()), (["of A"], ["of A"], ""))

    def test_a_copy_that_says_nothing(self):
        """Made before libraries said whose they are. With one account ever here it goes on; with two it is asked about."""
        for two in (False, True):
            with self.subTest(two=two):
                self.setUp(); self.join("A"); one = self.write("a", "of A"); self.sync()
                if two:
                    self.switch("B"); self.sync(); self.edit(one, "of B")
                with self.store().connection as database:
                    database.execute("DELETE FROM metadata WHERE key='sync-owner'")
                saved = self.save("saved")
                if two:
                    self.switch("A")
                for _ in range(3): self.sync()
                self.put_back(saved)
                for _ in range(3): self.sync()
                self.assertEqual((self.all(), self.reason()), (["of A"], library.OWNER_UNKNOWN if two else ""))

    def test_an_older_copy_of_this_account_goes_on(self):
        self.join("A"); one = self.write("a", "first"); self.sync(); saved = self.save("saved")
        self.edit(one, "second"); self.sync(); self.join("A"); self.sync()
        self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.bodies(), self.reason()), (["second"], ["second"], ""))

    def test_cut_off_between_the_record_and_the_library(self):
        """The record is saved, the library still says what it did."""
        saved = self.of_b(); self.put_back(saved)
        with mock.patch.object(library.Libraries, "_say_whose", side_effect=RuntimeError("cut off")):
            for _ in range(2):
                with self.assertRaises(RuntimeError): self.sync()
        for _ in range(2): self.sync()
        self.assertEqual((self.all(), self.reason()), (["of A"], library.OWNER_UNKNOWN))

    def test_a_switch_and_back_is_as_before(self):
        self.open(3); self.switch("B"); self.sync(); self.sync()
        self.edit(self.ids[0], "of B"); self.switch("A"); self.sync()
        self.assertEqual((self.owner(), self.reason()), ({"account": library._load(self.env)["signed_in"]["account"],
                                                          "sign_ins": [library._load(self.env)["signed_in"]["registration"]]}, ""))
        self.assertEqual(self.all(), ["text 0", "text 1", "text 2"])

    def test_put_back_and_saved_again_while_the_account_is_not_known(self):
        self.join("A"); one = self.write("a", "of A"); self.sync(); saved = self.save("saved")
        self.leave(); self.join("B")
        with mock.patch.object(sync, "_account", side_effect=sync.ConnectError("The hub could not be reached.")):
            self.put_back(saved); self.sync(fails=True)
            self.edit(one, "of B"); again = self.save("again")
        self.sync(); self.switch("A"); self.sync(); self.sync()
        self.put_back(again)
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.reason()), (["of A"], ""))

    def owner(self):
        return notes_versions.owner(self.store())


if __name__ == "__main__":
    unittest.main()
