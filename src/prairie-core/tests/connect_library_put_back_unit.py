# SPDX-License-Identifier: Apache-2.0
"""A library that says whose it is, put back at any moment: never another account's text in this one, and no
question where none is needed. Made-up data."""
import os
import sqlite3
import time
import unittest
from unittest import mock

import connect_library_unit as base
import connect_notes_accounts_versions_unit as mod
from prairie_apps import connect_adopt, connect_library as library, connect_notes, connect_sync as sync, notes_versions

OFFLINE = sync.ConnectError("The hub could not be reached.")


class Moments(mod.PutBack):
    locals().update({name: None for name in dir(mod.PutBack) if name.startswith("test_")})

    def b_time(self):
        """A backup of A's library, made while B was signed in and had typed in it; A is back since."""
        self.join("A"); self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); self.write("b", "of B"); saved = self.save("saved")
        self.store().soft_delete_note(next(n.id for n in self.store().list_notes() if n.body == "of B"))
        self.switch("A"); self.sync(); self.sync()
        return saved

    def offline(self):
        return mock.patch.object(sync, "_account", side_effect=OFFLINE)

    # ---- leaks
    def test_leak_offline_first_pass_after_put_back(self):
        saved = self.b_time(); self.put_back(saved)
        with self.offline(): self.sync(fails=True)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_offline_with_everything_failing(self):
        """Nothing at all answers, as without a network."""
        saved = self.b_time(); self.put_back(saved)
        with mock.patch.object(type(self.hub), "get_json", side_effect=OFFLINE): self.sync(fails=True)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_offline_record_lost(self):
        saved = self.b_time(); self.put_back(saved)
        library._file(self.env).unlink()
        with self.offline(): self.sync(fails=True)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def unreadable_once(self):
        real, calls = notes_versions.owner, []
        def owner(store):
            calls.append(1)
            if len(calls) == 1: raise sqlite3.OperationalError("database is locked")
            return real(store)
        return mock.patch.object(notes_versions, "owner", owner)

    def test_leak_unreadable_for_a_moment_library_of_b(self):
        saved = self.of_b(); self.put_back(saved)
        with self.unreadable_once(): self.sync(fails=True)
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.reason()), (["of A"], library.OWNER_UNKNOWN))

    def test_leak_second_turn_of_b_and_state_lost(self):
        """Backup of B's first time here; B was here again; put back before A's first pass, the state lost."""
        for again in (False, True):
            for lost in (False, True):
                with self.subTest(again=again, lost=lost):
                    self.setUp()
                    self.join("A"); self.write("a", "of A"); self.sync()
                    self.switch("B"); self.sync(); self.write("b", "of B"); saved = self.save("saved")
                    self.switch("A"); self.sync(); self.sync()
                    if again: self.switch("B"); self.sync(); self.switch("A")
                    self.put_back(saved)
                    if lost: sync.state_file(self.env).unlink(missing_ok=True)
                    for _ in range(3): self.sync()
                    self.assertEqual(self.all(), ["of A"])

    def test_leak_saved_between_the_check_and_the_comparison(self):
        """A is back, the pass was cut off after the check: the library says A only, with B's text not set apart."""
        for lost in (False, True):
            with self.subTest(lost=lost):
                self.setUp()
                self.join("A"); self.write("a", "of A"); self.sync()
                self.switch("B"); self.sync(); self.write("b", "of B"); self.switch("A")
                real = library.Libraries.gate
                def gate(this, enabled): real(this, enabled); raise OFFLINE
                with mock.patch.object(library.Libraries, "gate", gate): self.sync(fails=True)
                saved = self.save("saved"); self.sync(); self.sync()
                self.put_back(saved)
                if lost: sync.state_file(self.env).unlink()
                for _ in range(3): self.sync()
                self.assertEqual(self.all(), ["of A"])

    def test_leak_folder_saved_before_the_first_whole_pass(self):
        """A is back but offline, a backup is made, then it is put back: the library says only A."""
        for lost in (None, False, True):        # None: nothing is put back
            with self.subTest(lost=lost):
                self.setUp()
                self.join("A"); self.write("a", "of A"); self.sync()
                self.switch("B"); self.sync(); self.store().create_folder("Folder of B"); self.switch("A")
                with self.offline(): self.sync(fails=True)
                saved = self.save("saved"); self.sync(); self.sync()
                if lost is not None: self.put_back(saved)
                if lost: sync.state_file(self.env).unlink()
                for _ in range(3): self.sync()
                self.assertNotIn("Folder of B", str(vars(self.hub.accounts["A"])))

    def test_leak_put_back_between_yes_and_the_pass(self):
        """Yes to a library nobody knows, then B's put back before the pass that takes it (offline: until then)."""
        saved = self.of_b(); self.switch("B"); self.sync(); self.switch("A"); self.sync(); self.sync()
        with self.store().connection as database: database.execute("DELETE FROM metadata WHERE key='sync-owner'")
        self.write("x", "unknown"); self.sync()
        asked = sync.status(environment=self.env, http=self.hub)["library_question"]
        self.assertTrue(connect_adopt.answer("adopt", **asked, services=["notes"], environment=self.env, http=self.hub))
        self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertNotIn("of B", self.all())

    def test_leak_put_back_during_a_pass(self):
        saved = self.of_b(); real = library.Libraries.gate
        def gate(this, enabled):
            found = real(this, enabled); self.put_back(saved); return found
        with mock.patch.object(library.Libraries, "gate", gate): self.sync(fails=True)
        for _ in range(2): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_saved_again_under_b_before_any_pass(self):
        """Put back, typed in and saved again under B before any pass."""
        self.join("A"); self.write("a", "of A"); self.sync(); saved = self.save("saved")
        self.switch("B"); self.sync(); self.put_back(saved); one = self.write("b", "of B")
        library.why_held("notes", self.env)     # Notes, as it saves
        again = self.save("again")
        self.edit(one, "of B, later")
        self.sync(); self.switch("A"); self.sync(); self.sync(); self.put_back(again)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_notes_off_under_b_then_on(self):
        from prairie_apps import connect_services as services
        where = sync.connect_data_directory(self.env)
        def notes(on): services.save_enabled(where, {s: on and s == "notes" for s in services.SERVICE_IDS}, self.env)
        self.join("A"); self.write("a", "of A"); self.sync(); self.switch("B"); notes(False); self.sync()
        self.write("b", "of B"); saved = self.save("saved")
        self.switch("A"); self.sync(); self.put_back(saved); self.sync(); self.sync()
        saved = self.save("saved2"); notes(True); self.sync(); self.sync(); self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_keep_then_put_back(self):
        saved = self.of_b(); self.put_back(saved); self.sync()
        asked = sync.status(environment=self.env, http=self.hub)["library_question"]
        self.assertTrue(connect_adopt.answer("keep", **asked, services=["notes"], environment=self.env, http=self.hub))
        self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_yes_then_put_back(self):
        saved = self.of_b(); self.put_back(saved); self.sync()
        asked = sync.status(environment=self.env, http=self.hub)["library_question"]
        connect_adopt.answer("adopt", **asked, services=["notes"], environment=self.env, http=self.hub)
        for _ in range(3): self.sync()
        self.write("b2", "later of B", self.other); path = sync.notes_store_path(self.other).parent / "saved3"
        self.store(self.other).connection.execute("VACUUM INTO ?", (str(path),)); self.put_back(path)
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.reason()), (["of A", "of B"], library.OWNER_UNKNOWN))

    def test_leak_live_editing_before_the_pass(self):
        """What Notes and luma-coeditd ask before a page opens live (a page without a document is then sent whole)."""
        for what in ("library of B", "used under B"):
            with self.subTest(what=what):
                self.setUp(); saved = self.of_b() if what == "library of B" else self.b_time(); self.put_back(saved)
                page = next(n.id for n in self.store().list_notes() if n.body == "of B")
                self.assertNotEqual(library.why_held("notes", self.env, item=page), "")

    def test_leak_hub_asks_to_wait(self):
        """No check at all while the Hub asked for quiet: put back, typed in and saved under B meanwhile."""
        self.join("A"); self.write("a", "of A"); self.sync(); saved = self.save("saved"); self.switch("B"); self.sync(); self.put_back(saved)
        state = sync._load_state(self.env)
        import time
        for scope in [k.rpartition("|")[0] for k in state if k.endswith("|account-id")]: state[f"{scope}|backoff-until"] = time.time() + 600
        sync._save_state(state, self.env)
        with self.assertRaises(sync.ConnectError): sync.push(environment=self.env, http=self.hub)
        self.assertIn(library._load(self.env)["signed_in"]["registration"], self.owner()["sign_ins"])

    def test_leak_put_back_before_the_comparison_has_finished(self):
        """A is back, its first pass was cut off at the Hub; then the backup of B's time, and a pass that gets through."""
        self.join("A"); self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); self.write("b", "of B"); saved = self.save("saved"); self.switch("A")
        with mock.patch.object(type(self.hub), "post_json", side_effect=OFFLINE): self.sync(fails=True)
        self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_put_back_under_b_and_seen_by_its_pass(self):
        """The backup of B's first time is put back in its second: B's pass looks at it, then A is back."""
        for said in (True, False):
            for lost in (False, True):
                with self.subTest(said=said, lost=lost):
                    self.setUp(); self.join("A"); self.write("a", "of A"); self.sync()
                    self.switch("B"); self.sync(); self.write("b", "of B")
                    if not said: self.store().connection.execute("DELETE FROM metadata WHERE key='sync-owner'").connection.commit()
                    saved = self.save("saved"); self.switch("A"); self.sync(); self.sync()
                    self.switch("B"); self.put_back(saved); self.sync(); self.sync()
                    self.switch("A")
                    if lost: sync.state_file(self.env).unlink(missing_ok=True)
                    for _ in range(3): self.sync()
                    self.assertEqual(self.all(), ["of A"])

    # the mark is put into whatever library is there by then
    def test_leak_put_back_between_the_look_and_the_mark(self):
        """The gate looks at notes first, then at every other service (Hub, photo folder), then marks the library."""
        for what in ("used under B", "library of B"):
            with self.subTest(what=what):
                self.setUp(); saved = self.b_time() if what == "used under B" else self.of_b()
                real, done = library.Libraries._reason, []
                def reason(this, service, on):
                    if service == "contacts" and not done:
                        done.append(1); self.put_back(saved)
                    return real(this, service, on)
                with mock.patch.object(library.Libraries, "_reason", reason): self.sync(fails=True)
                for _ in range(3): self.sync()
                self.assertEqual(self.all(), ["of A"])

    def test_leak_put_back_before_settled(self):
        """A's first pass after B: the backup of B's time is put back after the pages went, before the folders did."""
        self.join("A"); self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); self.write("b", "of B"); saved = self.save("saved"); self.switch("A")
        real, done = library.Libraries.settled, []
        def settled(this, service, left=()):
            if service == "notes" and not done: done.append(1); self.put_back(saved)
            return real(this, service, left)
        with mock.patch.object(library.Libraries, "settled", settled): self.sync(fails=True)
        self.assertTrue(done)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def test_leak_older_text_put_back_before_settled(self):
        """The same, with B having typed on after the backup."""
        self.join("A"); self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); one = self.write("b", "of B"); saved = self.save("saved")
        time.sleep(1.1); self.edit(one, "more of B"); self.switch("A")
        real, done = library.Libraries.settled, []
        def settled(this, service, left=()):
            if service == "notes" and not done: done.append(1); self.put_back(saved)
            return real(this, service, left)
        with mock.patch.object(library.Libraries, "settled", settled): self.sync(fails=True)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    def look_fails(self):
        """The library can't be read at the gate's look, and can be right after."""
        real, done = library.Libraries._says, []
        def says(this):
            if done: return real(this)
            done.append(1)
            with mock.patch.object(notes_versions, "owner", side_effect=sqlite3.OperationalError("database is locked")): return real(this)
        return mock.patch.object(library.Libraries, "_says", says)

    def test_leak_look_fails_here(self):
        for what in ("used under B", "library of B"):
            with self.subTest(what=what):
                self.setUp(); self.put_back(self.b_time() if what == "used under B" else self.of_b())
                with self.look_fails(): self.sync(fails=True)
                for _ in range(3): self.sync()
                self.assertEqual(self.all(), ["of A"])

    # unreadable for a moment, no owner written down yet
    def test_leak_look_fails_on_a_new_computer(self):
        """Nothing is written down here yet, so the failed look counts as "held, or asked about, as it is"."""
        from pathlib import Path
        saved = self.of_b(); third = self.device(Path(self.env["HOME"]).parent / "third")
        path = sync.notes_store_path(third); path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(saved.read_bytes()); self.join("A", third)
        with self.look_fails(): self.sync(third, fails=True)
        for _ in range(3): self.sync(third)
        self.assertEqual(self.all(), ["of A"])

    # pages that can't be dealt with yet
    def test_leak_saved_while_a_page_waits(self):
        """A page of B's time waits (its version in the account can't be taken yet): the library says A only."""
        self.join("A"); one = self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); self.edit(one, "of B"); self.switch("A")
        with mock.patch.object(connect_notes.NotesDeltaSync, "_take", return_value=False): self.sync(fails=True)
        self.assertEqual(library._load(self.env)["libraries"]["notes"].get("left"), [one])
        self.assertIn("of B", [n.body for n in self.store().list_notes()])
        saved = self.save("saved"); said = self.owner()
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])
        for lost in (False, True):
            with self.subTest(lost=lost, said=said):
                self.put_back(saved)
                if lost: sync.state_file(self.env).unlink()
                for _ in range(3): self.sync()
                self.assertNotIn("of B", self.all())

    # a pass marks a library it didn't compare: the next account's return trusts a ``before`` taken with the text in it
    def test_leak_typed_in_the_others_library_then_the_other_signs_in(self):
        """A puts B's library back, is asked, and types in it; then B signs in."""
        for passes in (0, 1):
            with self.subTest(passes=passes):
                self.setUp(); saved = self.of_b(); self.put_back(saved); self.sync()
                self.write("x", "typed by A"); library.why_held("notes", self.env)
                for _ in range(passes): self.sync()
                self.switch("B")
                for _ in range(3): self.sync()
                self.assertNotIn("typed by A", self.all("B"))

    def test_leak_library_used_under_b_seen_by_b_whose_own_library_was_here(self):
        """The library here was B's. B puts A's back, used under B before: B's pass marks it. Then A signs in."""
        theirs = self.of_b()
        self.switch("B"); self.sync(); self.write("b", "typed by B"); saved = self.save("used")
        self.put_back(theirs); self.sync(); self.sync()
        self.put_back(saved); self.sync()
        self.switch("A")
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    # ---- answers
    def test_false_own_library_after_a_yes_for_another(self):
        saved = self.of_b(); mine = self.save("mine"); self.put_back(saved); self.sync()
        asked = sync.status(environment=self.env, http=self.hub)["library_question"]
        self.assertTrue(connect_adopt.answer("adopt", **asked, services=["notes"], environment=self.env, http=self.hub))
        self.put_back(mine)
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.reason()), (["of A"], ""))

    def test_leak_yes_for_one_then_another_before_it_is_pressed(self):
        saved = self.of_b(); self.switch("B"); self.sync(); self.switch("A"); self.sync(); self.sync()
        with self.store().connection as database: database.execute("DELETE FROM metadata WHERE key='sync-owner'")
        self.write("x", "unknown"); self.sync()
        asked = sync.status(environment=self.env, http=self.hub)["library_question"]
        self.put_back(saved)
        connect_adopt.answer("adopt", **asked, services=["notes"], environment=self.env, http=self.hub)
        for _ in range(3): self.sync()
        self.assertNotIn("of B", self.all())

    # two writers
    def test_signed_in_while_the_pass_of_the_one_before_writes(self):
        """B signs in between the pass's read of the row and its write (a sign-in doesn't wait for the pass)."""
        self.join("A"); self.write("a", "of A"); self.sync(); self.join("A")      # so that the row is written
        real, done = notes_versions.put_owner, []
        def put(store, *args):
            if not done and len(args) == 3 and args[2]:
                done.append(1); self.join("B")
            return real(store, *args)
        with mock.patch.object(notes_versions, "put_owner", put):
            self.sync(fails=True)
        self.assertTrue(done)
        self.write("b", "of B"); library.why_held("notes", self.env); saved = self.save("saved")
        self.sync(); self.switch("A"); self.sync(); self.sync(); self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertEqual(self.all(), ["of A"])

    # folder names: the account is put right with a library replaced after the pages
    def test_leak_folders_put_back_after_the_pages(self):
        self.join("A"); self.write("a", "of A"); self.sync()
        self.switch("B"); self.sync(); self.store().create_folder("Folder of B"); saved = self.save("saved")
        self.switch("A"); self.sync(); self.sync()
        real, done = sync._sync_notes_layout, []
        def layout(*a, **kw):
            if not done: done.append(1); self.put_back(saved)
            return real(*a, **kw)
        with mock.patch.object(sync, "_sync_notes_layout", layout): self.sync(fails=True)
        self.assertTrue(done)
        for _ in range(3): self.sync()
        self.assertNotIn("Folder of B", str(vars(self.hub.accounts["A"])))

    def test_leak_page_of_b_edited_under_a_then_the_library_of_before_put_back(self):
        """B's text stays here on a page A then writes in, which goes up; the backup has B's text on that page."""
        for lost in (False, True):
            with self.subTest(lost=lost):
                self.setUp(); self.join("A"); self.write("a", "of A"); self.sync()
                self.switch("B"); self.sync(); two = self.write("b", "of B"); self.switch("A"); self.sync(); self.sync()
                saved = self.save("saved"); self.edit(two, "A wrote here"); self.sync(); self.put_back(saved)
                if lost: sync.state_file(self.env).unlink()
                for _ in range(3): self.sync()
                self.assertEqual(self.all(), ["A wrote here", "of A"])
                self.assertEqual(sorted(self.bodies()), ["A wrote here", "of A", "of B"])

    def test_asked_again_and_again_it_is_opened_once(self):
        """Opening the library touches its directory, which starts a pass (luma-connect-sync.path)."""
        self.join("A"); one = self.write("a", "of A"); self.sync(); self.close(); opened = []
        real = library.note_use
        with mock.patch.object(library, "note_use", lambda *a: opened.append(1) or real(*a)):
            for _ in range(5): library.why_held("notes", self.env, item=one)
            self.assertLessEqual(len(opened), 2)
            self.edit(one, "more of A"); library.why_held("notes", self.env); self.assertLessEqual(len(opened), 3)
            opened.clear(); library.held_row("notes", self.env); self.assertEqual(opened, [], "status only reads")

    def test_replaced_in_place_with_the_same_size_and_time(self):
        """cp -p over the file, no -wal on either side: the window's answer and who uses it."""
        self.join("A"); self.write("a", "of A"); self.sync(); self.close(); path = sync.notes_store_path(self.env)
        library._asked.clear(); self.assertEqual(library.why_held("notes", self.env), "")
        library.why_held("notes", self.env)
        at = path.stat(); raw = path.read_bytes(); mark = self.owner()["mark"].encode(); self.close()
        now = path.stat(); self.assertEqual(now.st_size, at.st_size)
        with open(path, "r+b") as file: file.write(raw.replace(mark, b"0" * 16))
        os.utime(path, ns=(now.st_atime_ns, now.st_mtime_ns))
        self.assertNotEqual(library.why_held("notes", self.env), "")

    def taken_up(self, back):
        self.join("A"); self.write("a", "of A"); self.sync(); self.switch("B"); self.sync(); one = self.write("b", "of B")
        self.switch("A"); self.sync(); self.sync(); saved = self.save("s"); time.sleep(1.1)
        self.edit(one, "A goes on")
        if back in ("sent between", "put back"): self.sync()
        if back in ("sent between", "unsent"): time.sleep(1.1); self.edit(one, "of B")      # A's own words now
        self.sync(); self.sync()
        return saved, one

    def test_changed_and_changed_back(self):
        for back in ("sent between", "unsent"):
            with self.subTest(back=back):
                self.setUp(); self.taken_up(back); self.sync()
                self.assertEqual(self.all(), ["of A", "of B"], "A wrote it itself")

    def test_put_back_after_it_was_changed_back(self):
        """The account has the very words; nothing may be lost, doubled or go on for ever."""
        for back in ("sent between", "put back"):
            with self.subTest(back=back):
                self.setUp(); saved, one = self.taken_up(back); had = self.all(); self.put_back(saved)
                for _ in range(3): self.sync()
                here = self.bodies(); sent = []
                self.assertEqual(self.all(), had); self.assertIn("of B", here); self.assertIn("of A", here)
                if back == "put back": self.assertIn("A goes on", here)
                post = type(self.hub).post_json
                with mock.patch.object(type(self.hub), "post_json", lambda h, *a, **k: (sent.append(a[0]), post(h, *a, **k))[1]):
                    for _ in range(3): self.sync()
                self.assertEqual((sent, self.bodies(), self.all()), ([], here, had))
                self.edit(one, "taken up again"); self.sync(); self.sync()
                self.assertIn("taken up again", self.all())

    def test_settles_after_another(self):
        """Replaced once between look and mark: how many passes fail, and nothing is left of it."""
        for what in ("b_time", "of_b", "own"):
            with self.subTest(what=what):
                self.setUp()
                if what == "own": self.join("A"); self.write("a", "of A"); self.sync(); saved = self.save("s"); self.join("A")
                else: saved = getattr(self, what)()
                real, done = library.Libraries._reason, []
                def reason(this, service, on):
                    if service == "contacts" and not done: done.append(1); self.put_back(saved)
                    return real(this, service, on)
                failed = []
                with mock.patch.object(library.Libraries, "_reason", reason):
                    for _ in range(4):
                        try: sync.push(environment=self.env, http=self.hub, force=True, out=__import__("io").StringIO()); failed.append(0)
                        except sync.ConnectError: failed.append(1)
                self.assertEqual((failed[1:], self.all()), ([0, 0, 0], ["of A"]))
                self.assertEqual(self.reason(), library.OWNER_UNKNOWN if what == "of_b" else "")

    def test_sync_off_or_held_library_marked_another(self):
        """Held as another account's: a replacement meanwhile doesn't make the pass fail again and again."""
        self.join("A"); self.write("a", "of A"); self.sync(); saved = self.save("s"); self.switch("B")
        real, done = library.Libraries._reason, []
        def reason(this, service, on):
            if service == "contacts" and not done: done.append(1); self.put_back(saved)
            return real(this, service, on)
        with mock.patch.object(library.Libraries, "_reason", reason):
            for _ in range(3): self.sync()
        self.write("b", "of B"); self.sync(); self.switch("A")
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.reason()), (["of A"], ""))

    def test_one_write_per_pass_state(self):
        self.join("A"); self.write("a", "of A"); self.sync(); self.sync(); n = []
        real = notes_versions.put_owner
        with mock.patch.object(notes_versions, "put_owner", lambda *a: (n.append(1), real(*a))):
            for _ in range(3): self.sync()
        self.assertEqual(n, [])

    @unittest.skipIf(os.geteuid() == 0, "as root SQLite sets the journal's owner at every open")
    def test_a_quiet_pass_leaves_the_files_alone(self):
        """Notes open: else the next presence (every 15 s with someone else in the page) opens the library again,
        its directory says so, and the path unit starts the next pass, for as long as the page is open."""
        self.join("A"); self.write("a", "of A"); path = sync.notes_store_path(self.env); keep = self.store(); keep.list_notes()
        for _ in range(3): self.sync()
        files = lambda: [(f.stat().st_ino, f.stat().st_size, f.stat().st_ctime_ns) for f in (path, path.with_name(path.name + "-wal"))]
        before = files(); self.sync()
        self.assertEqual(files(), before)

    # ---- a pass cut off
    def test_cut_off_around_the_mark(self):
        """Between the record and the library: neither put back nor asked about."""
        real = notes_versions.put_owner
        for after in (False, True):
            with self.subTest(after=after):
                self.setUp(); self.join("A"); one = self.write("a", "of A")
                def cut(*args):
                    if after: real(*args)
                    raise RuntimeError("cut off")
                with mock.patch.object(notes_versions, "put_owner", cut), self.assertRaises(RuntimeError):
                    self.sync()
                self.assertTrue(library._last_seen(library._load(self.env), self.owner() or {}))
                self.edit(one, "more of A"); self.sync()
                self.assertEqual((self.all(), self.reason(), library.why_held("notes", self.env)), (["more of A"], "", ""))

    def test_live_editing_waits_for_the_pass_with_one_account_too(self):
        self.join("A"); one = self.write("a", "of A"); self.sync(); saved = self.save("saved"); self.sync()
        self.assertEqual(library.why_held("notes", self.env, item=one), "")
        self.store().connection.execute("DELETE FROM metadata WHERE key='sync-owner'").connection.commit(); other = self.save("other")
        self.put_back(saved); self.assertEqual(library.why_held("notes", self.env, item=one), "", "the same library")
        self.put_back(other); said = library.why_held("notes", self.env, item=one)
        self.assertTrue(said and library.passing("notes", said), "nothing to tell a person")
        self.sync(); self.assertEqual(library.why_held("notes", self.env, item=one), "")

    # ---- false holds
    def test_false_own_library_while_the_record_says_the_others(self):
        """The device's library was A's; B signs in and puts B's own backup back."""
        saved = self.of_b(); self.switch("B"); self.sync(); self.put_back(saved)
        for _ in range(3): self.sync()
        self.assertEqual(self.reason(), "")

    def test_false_own_library_then_at_least_a_question(self):
        saved = self.of_b(); self.switch("B"); self.sync(); self.put_back(saved); self.write("more", "more of B")
        for _ in range(3): self.sync()
        self.assertNotEqual(self.reason(), library.OTHER)

    def test_false_back_to_its_own_library_with_newer_text(self):
        """As test_back_to_its_own_library, with one edit that hadn't gone up, or one page newer in the account."""
        for what in ("unsent", "newer there"):
            with self.subTest(what=what):
                self.setUp(); saved = self.of_b(); one = self.store().list_notes()[0].id
                if what == "unsent": self.edit(one, "more of A")
                mine = self.save("mine")
                if what == "newer there": self.edit(one, "more of A"); self.sync()
                self.put_back(saved); self.sync(); self.put_back(mine)
                for _ in range(3): self.sync()
                self.assertEqual((self.all(), self.reason()), (["more of A"], ""))

    def test_false_back_to_its_own_library_where_two_have_been(self):
        for what in ("the same", "unsent", "newer there"):
            with self.subTest(what=what):
                self.setUp(); saved = self.of_b(); one = self.store().list_notes()[0].id
                self.switch("B"); self.sync(); self.switch("A"); self.sync(); self.sync()
                if what == "unsent": self.edit(one, "more of A")
                mine = self.save("mine")
                if what == "newer there": self.edit(one, "more of A"); self.sync()
                self.put_back(saved); self.sync(); self.put_back(mine)
                for _ in range(3): self.sync()
                self.assertEqual(self.reason(), "")

    def test_false_copied_to_a_new_computer(self):
        for used_by_b in (False, True):
            with self.subTest(used_by_b=used_by_b):
                self.setUp(); self.join("A"); one = self.write("a", "of A"); self.sync()
                if used_by_b: self.switch("B"); self.sync(); self.switch("A"); self.sync(); self.sync()
                self.edit(one, "unsent"); saved = self.save("saved")
                path = sync.notes_store_path(self.other); path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(saved.read_bytes()); self.join("A", self.other)
                self.sync(self.other); self.sync(self.other)
                self.assertEqual((self.all(), library.held_row("notes", self.other).get("held_reason", "")), (["unsent"], ""))

    def test_new_computer_after_the_hub_moved_is_asked_about(self):
        self.join("A"); one = self.write("a", "of A"); self.sync(); self.edit(one, "unsent")
        notes_versions.put_owner(self.store(), library.account_fingerprint("https://old.example", {"dav_username": "u1"}), self.owner()["sign_ins"])
        saved = self.save("saved")
        path = sync.notes_store_path(self.other); path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(saved.read_bytes()); self.join("A", self.other); self.sync(self.other); self.sync(self.other)
        self.assertEqual(library.held_row("notes", self.other).get("held_reason", ""), library.OWNER_UNKNOWN)

    def test_false_update(self):
        """The first pass with this version: one account, two accounts, signed in again before it, offline."""
        for two in (False, True):
            for again in (False, True):
                with self.subTest(two=two, again=again):
                    self.setUp(); self.join("A"); one = self.write("a", "of A")
                    with mock.patch.object(library.Libraries, "_say_whose"), mock.patch.object(notes_versions, "put_owner"):
                        self.sync()
                        if two: self.switch("B"); self.sync(); self.switch("A"); self.sync(); self.sync()
                        self.edit(one, "unsent")
                        if again: self.switch("A")
                    with self.offline(): self.sync(fails=True)
                    self.sync(); self.sync()
                    self.assertEqual((self.all(), self.reason()), (["unsent"], ""))

    def test_new_library_file_after_two_accounts_is_asked_about(self):
        """The file is gone, Notes made another and something was typed, all before a pass."""
        self.join("A"); self.write("a", "of A"); self.sync(); self.switch("B"); self.sync(); self.switch("A"); self.sync(); self.sync()
        self.close()
        for name in ("", "-wal", "-shm"):
            path = sync.notes_store_path(self.env); (path.parent / (path.name + name)).unlink(missing_ok=True)
        self.write("n", "new")
        for _ in range(3): self.sync()
        self.assertEqual((self.all(), self.reason()), (["of A"], library.OWNER_UNKNOWN))

    def test_false_unreadable_for_a_moment(self):
        self.join("A"); one = self.write("a", "of A"); self.sync(); self.edit(one, "unsent")
        with self.unreadable_once(): self.sync(fails=True)
        self.sync()
        self.assertEqual((self.all(), self.reason()), (["unsent"], ""))

    # ---- costs
    def test_cost_quiet_pass(self):
        self.join("A"); self.write("a", "of A")
        for _ in range(3): self.sync()
        self.close(); path = sync.notes_store_path(self.env)
        changes = []
        self.hub.calls.clear()
        with mock.patch.object(library.Libraries, "_say_whose"), mock.patch.object(library.Libraries, "_put_back", return_value=False):
            self.sync(); without = list(self.hub.calls)
        self.hub.calls.clear(); real, record = library.Libraries._say_whose, library._file(self.env).read_bytes()
        def say(this):
            before = path.read_bytes(), path.stat().st_mtime_ns
            real(this); changes.append(before != (path.read_bytes(), path.stat().st_mtime_ns))
        with mock.patch.object(library.Libraries, "_say_whose", say): self.sync()
        self.assertEqual((self.hub.calls, changes), (without, [False]))
        self.assertEqual(library._file(self.env).read_bytes(), record)


if __name__ == "__main__":
    unittest.main()
