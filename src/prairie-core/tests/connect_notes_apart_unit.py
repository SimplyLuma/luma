# SPDX-License-Identifier: Apache-2.0
"""Pages and folders from another account's time (connect_notes._set_aside, notes_layout_sync.py) together with the
deletion records, on a Hub that keeps them: one to three devices, accounts A, B and C. Made-up data.

Random histories: LUMA_NOTES_HISTORIES, LUMA_NOTES_FIRST_SEED; or ``connect_notes_apart_unit.py <first seed> <count>
<devices> <accounts>``. Each text and each folder's name begins with the account signed in when it was made."""
import contextlib
import io
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import traceback
import unittest
from unittest import mock

import connect_library_unit as base
from prairie_apps import connect_sync as sync

HISTORIES = int(os.environ.get("LUMA_NOTES_HISTORIES", "40"))
FIRST_SEED = int(os.environ.get("LUMA_NOTES_FIRST_SEED", "0"))
TOKEN = re.compile(r"[ABC-]#\d+#")


class Killed(BaseException):
    pass


class Accounts(base.TwoAccounts):
    def __init__(self, **kw):
        super().__init__()
        self.accounts = {name: base.RecordingAccount(n, **kw) for n, name in enumerate("ABC", 1)}
        self.cut = None         # how many requests from now the process dies; + before, - after the Hub took it

    def _tick(self):
        if self.cut is not None:
            self.cut -= 1
            if self.cut < 0:
                self.cut = None
                return True
        return False

    def get_json(self, url, **kw):
        if self._tick():
            raise Killed
        return super().get_json(url, **kw)

    def post_json(self, url, payload, *, token=""):
        if url.endswith(base.PLACES):
            return super().post_json(url, payload, token=token)
        dies = self._tick()
        reply = self._of(url, token).post_json(url, payload, token=token)
        if dies:
            raise Killed
        return reply


class Devices(base.LibraryCase):
    """``act``: one thing done on one device. ``check``: what must hold after every one."""
    ON = ("notes",)

    def begin(self, seed, devices, accounts, **kw):
        self.rng, self.accounts, self.number = random.Random(seed), accounts, 0
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.hub, self.serial = Accounts(**kw), 0
        self.envs = [self.device(Path(folder.name) / f"d{i}") for i in range(devices)]
        self.who = [""] * devices
        self.acts, self.asked, self.over, self.ids = [], set(), set(), {}
        self.foreign_restore, self.owner = set(), {}

    # every version of a page that a person saw and replaced is over; the rest must be somewhere
    def tokens(self, text):
        return set(TOKEN.findall(text))

    def act(self, what=None, d=None, who=None):
        rng = self.rng
        d = rng.randrange(len(self.envs)) if d is None else d
        env, here = self.envs[d], self.who[d]
        what = what or rng.choice(("write", "write", "edit", "edit", "trash", "trash", "restore", "restore", "sync", "sync", "sync", "sync", "killed",
                                   "leave", "join", "join", "force", "offline", "move", "wait", "folder", "put", "put", "place", "unfolder"))
        store = base.NotesStore(sync.notes_store_path(env))
        try:
            live, bin_ = store.list_notes(), store.list_notes(deleted=True)
            self.number += 1
            text = f"{here or '-'}#{self.number}#"
            if what == "write":
                note = store.create_note(title="Page")
                store.update_note(note.id, title="Page", body=text, runs=())
                self.ids[text] = note.id
                what += f" {text} {note.id[:4]}"
            elif what == "edit" and live:
                note = rng.choice(sorted(live, key=lambda n: (n.title, n.body)))
                self.over |= self.tokens(note.body)
                store.update_note(note.id, title=note.title, body=text, runs=())
                self.ids[text] = note.id
                what += f" {note.body}->{text} {note.id[:4]}"
            elif what == "trash" and live:
                note = rng.choice(sorted(live, key=lambda n: (n.title, n.body)))
                self.asked.add(note.id); self.asked |= self.tokens(note.body)
                store.soft_delete_note(note.id)
                what += f" {note.body} {note.id[:4]}"
            elif what == "restore" and bin_:
                note = rng.choice(sorted(bin_, key=lambda n: (n.title, n.body)))
                store.restore_note(note.id)
                if len(self.envs) == 1:         # another device may still have its own deletion to send
                    self.asked -= {note.id} | self.tokens(note.body)
                for token in self.tokens(note.body):
                    if token[0] not in ("-", here):
                        self.foreign_restore.add(token)
                what += f" {note.body} {note.id[:4]}"
            elif what == "move" and live:
                note = rng.choice(sorted(live, key=lambda n: (n.title, n.body)))
                store.set_note_favorite(note.id, not note.favorite)
                self.foreign_restore |= self.tokens(note.body)
                what += f" {note.body}"
            elif what == "folder":
                store.create_folder(text)
                what += f" {text}"
            elif what == "put" and live:
                note = rng.choice(sorted(live, key=lambda n: (n.title, n.body)))
                folder = rng.choice([None, *sorted(store.list_folders(), key=lambda f: f.name)])
                store.move_note(note.id, folder.id if folder else None)
                # Moved under this account: the person gives it the page, and the folder's name with it.
                self.foreign_restore |= self.tokens(note.body + (folder.name if folder else ""))
                what += f" {note.body} in {folder and folder.name}"
            elif what == "place" and len(items := sorted(store.root_items(), key=lambda i: getattr(i, "body", "") or getattr(i, "name", ""))) > 1:
                item, before = rng.sample(items, 2)
                store.place_root(store.root_key(item).partition(":")[0], item.id, store.root_key(before))
                self.foreign_restore |= self.tokens(getattr(item, "body", ""))      # as moving it: it is taken up here
                what += f" {getattr(item, 'body', '') or getattr(item, 'name', '')}"
            elif what == "unfolder" and store.list_folders():
                folder = rng.choice(sorted(store.list_folders(), key=lambda f: f.name))
                store.trash_folder(folder.id)
                held = {n.id: n.body for n in live if n.folder_id == folder.id}
                self.asked |= held.keys() | self.tokens(" ".join(held.values()))
                what += f" {folder.name}"
            if what.partition(" ")[0] in ("edit", "restore") and "note" in locals() and note.folder_id:
                self.foreign_restore |= self.tokens(" ".join(f.name for f in store.list_folders() if f.id == note.folder_id))
        finally:
            store.close()
        if what == "sync" and here:
            what += self.pass_(env)
        elif what == "killed" and here:
            self.hub.cut = rng.randrange(9)
            what += self.pass_(env)
            self.hub.cut = None
        elif what == "offline" and here:
            self.hub.offline = True
            what += self.pass_(env)
            self.hub.offline = False
        elif what == "leave" and here:
            self.leave_(env); self.who[d] = ""
        elif what in ("join", "force"):
            who = who or rng.choice(self.accounts)
            if here and what == "join":
                self.leave_(env)
            self.join(who, env); self.who[d] = who
            what += f" {who}"
        self.acts.append(f"d{d}{'(' + here + ')'}: {what}")

    def leave_(self, env):
        with mock.patch.object(base.services, "stop_units"), mock.patch.object(
                base.services, "disconnect_calendar", return_value=""):
            sync.sign_out(environment=env, http=self.hub, out=io.StringIO())

    def pass_(self, env):
        self.out = io.StringIO()
        try:
            with contextlib.redirect_stderr(self.out):
                sync.push(environment=env, http=self.hub, out=self.out, force=True)
        except Killed:
            return " KILLED"
        except sync.ConnectError as error:
            return f" FAILED {error}"
        return ""

    def seen(self):
        """(live tokens, tokens in Recently Deleted) over the devices and the Hub's live pages."""
        live, gone = set(), set()
        for env in self.envs:
            store = base.NotesStore(sync.notes_store_path(env))
            for note in store.list_notes():
                live |= self.tokens(note.body)
            for note in store.list_notes(deleted=True):
                gone |= self.tokens(note.body)
            store.close()
        for account in self.hub.accounts.values():
            for row in account.rows.values():
                if not row["deleted"]:
                    live |= self.tokens(row["body"])
        return live, gone

    def check(self):
        bad = []
        for name, account in self.hub.accounts.items():
            for row in account.rows.values():
                for token in self.tokens(row["body"]):
                    if token[0] not in ("-", name) and token not in self.foreign_restore:
                        bad.append(("leak", token, "in", name))
                    if token[0] == "-" and self.owner.setdefault(token, name) != name:
                        bad.append(("leak of signed-out text", token, "in", name, self.owner[token]))
            for token in self.tokens(" ".join(item.get("name", "") for item in account.layout.values())):
                if token[0] not in ("-", name) and token not in self.foreign_restore:
                    bad.append(("leak of a folder", token, "in", name))
            for entry in account.layout.get("root", {}).get("order", ()):
                if entry.startswith("note:") and entry[5:] not in account.rows:
                    bad.append(("the order names a page the account never had", name, entry))
        live, gone = self.seen()
        for token, note_id in self.ids.items():
            if token in self.over:
                continue
            if token not in live | gone:
                bad.append(("lost", token, note_id[:4]))
            elif token not in live and note_id not in self.asked and token not in self.asked:
                bad.append(("deleted unasked", token, note_id[:4]))
        for d, env in enumerate(self.envs):
            store = base.NotesStore(sync.notes_store_path(env))
            found = {}
            for note in store.list_notes():
                found.setdefault(note.body, []).append(note.title)
                if note.title.count("(other copy)") > 1:
                    bad.append(("copy of a copy", d, note.title, note.body))
            store.close()
            if len(self.envs) == 1:     # two devices writing on one page leave each other's text as a copy, also twice
                bad += [("twice", d, body, titles) for body, titles in found.items() if len(titles) > 1]
        return bad

    def settle(self):
        """Everybody signs in to the first account and syncs; then nothing more is sent."""
        for d in range(len(self.envs)):
            self.act("join", d, self.accounts[0])
        for _ in range(4):
            for d in range(len(self.envs)):
                self.act("sync", d)
        account = self.hub.accounts[self.accounts[0]]
        before = [(a.posts, a.revision) for a in self.hub.accounts.values()]
        for _ in range(2):
            for d in range(len(self.envs)):
                self.act("sync", d)
        after = [(a.posts, a.revision) for a in self.hub.accounts.values()]
        bad = [("still sending", before, after)] if before != after else []
        order = account.layout.get("root", {}).get("order", [])
        for d, env in enumerate(self.envs):
            store = base.NotesStore(sync.notes_store_path(env))
            here = [store.root_key(item) for item in store.root_items()]
            store.close()
            mine, theirs = [e for e in here if e in order], [e for e in order if e in here]
            if mine != theirs:
                bad.append(("another order", d, mine, theirs))
            if missing := [e for e in here if e not in order and account.rows.get(e[5:], {"deleted": True})["deleted"] is False]:
                bad.append(("not in the order", d, missing))
        return bad


def run(seed, devices, accounts, steps=26, **kw):
    h = Devices(); h.begin(seed, devices, accounts, **kw)
    try:
        for i in range(steps):
            h.act()
            if bad := h.check():
                return bad, h.acts
        bad = h.settle() + h.check()
        return bad, h.acts
    finally:
        h.doCleanups()


class Apart(Devices):
    def setUp(self):
        self.begin(0, 2, "AB")

    def open(self, d):
        store = base.NotesStore(sync.notes_store_path(self.envs[d])); self.addCleanup(store.close)
        return store

    def page(self, d, body):
        store = self.open(d); note = store.create_note(title="Page")
        return store.update_note(note.id, title="Page", body=body, runs=()).id

    def live(self, d):
        return sorted(n.body for n in self.open(d).list_notes())

    def deleted_on_1(self):
        """Page ``one`` of two is deleted on device 1, and device 0 has followed that."""
        self.act("join", 0, "A"); self.act("join", 1, "A")
        one, _two = self.page(0, "one"), self.page(0, "two")
        self.act("sync", 0); self.act("sync", 1)
        self.open(1).soft_delete_note(one)
        self.act("sync", 1); self.act("sync", 0)
        self.assertEqual(self.live(0), ["two"])
        return one

    def test_restored_in_the_same_sign_in(self):
        one = self.deleted_on_1()
        self.open(0).restore_note(one)
        self.act("sync", 0); self.act("sync", 1)
        self.assertEqual([self.live(0), self.live(1)], [["one", "two"]] * 2)

    def test_restored_while_signed_out(self):
        """A page the person restored while signed out stays, and goes back to the account."""
        one = self.deleted_on_1()
        self.act("leave", 0)
        self.open(0).restore_note(one)
        self.act("join", 0, "A")
        self.act("sync", 0); self.act("sync", 1)
        self.assertEqual([self.live(0), self.live(1)], [["one", "two"]] * 2)

    def test_restored_then_signed_out_before_a_sync(self):
        one = self.deleted_on_1()
        self.open(0).restore_note(one)
        self.act("leave", 0); self.act("join", 0, "A")
        self.act("sync", 0); self.act("sync", 1)
        self.assertEqual([self.live(0), self.live(1)], [["one", "two"]] * 2)

    def test_written_for_another_account_on_a_page_deleted_and_brought_back_here(self):
        """The account's page comes back; the other account's text stays beside it, on this device."""
        self.act("join", 0, "A"); self.act("join", 1, "A")
        page = self.page(0, "one")
        self.act("sync", 0); self.act("sync", 1)
        self.open(1).soft_delete_note(page); self.act("sync", 1)
        self.act("join", 0, "B"); self.act("sync", 0)
        self.open(0).update_note(page, title="Page", body="for B", runs=())
        self.act("join", 0, "A"); self.act("sync", 0)
        self.open(1).restore_note(page); self.act("sync", 1)
        for _ in range(2):
            self.act("sync", 0); self.act("sync", 1)
        self.assertEqual([self.live(0), self.live(1)], [["for B", "one"], ["one"]])

    def test_own_deletion_restored_while_signed_out(self):
        self.act("join", 0, "A"); one, _two = self.page(0, "one"), self.page(0, "two")
        self.act("sync", 0); self.open(0).soft_delete_note(one); self.act("sync", 0)
        self.act("leave", 0); self.open(0).restore_note(one); self.act("join", 0, "A")
        self.act("sync", 0); self.act("sync", 0)
        self.assertEqual(self.live(0), ["one", "two"])

    def test_restored_while_another_account_is_here(self):
        one = self.deleted_on_1()
        self.act("join", 0, "B"); self.act("sync", 0)
        self.open(0).restore_note(one)
        self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
        self.assertEqual(self.live(0), ["one", "two"])

    def test_withheld_page_deleted_and_the_other_way(self):
        """Edited under B, deleted under A elsewhere: it stays, unsent, through further sign-ins."""
        self.act("join", 0, "A"); self.act("join", 1, "A")
        one, _two = self.page(0, "one"), self.page(0, "two")
        self.act("sync", 0); self.act("sync", 1)
        self.act("join", 0, "B"); self.act("sync", 0)
        self.edit(one, "one of B", self.envs[0])
        self.open(1).soft_delete_note(one); self.act("sync", 1)
        for _ in range(4):
            self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
            self.assertEqual(self.live(0), ["one of B", "two"])
            self.assertNotIn("one of B", [r["body"] for r in self.hub.accounts["A"].rows.values()])
        self.edit(one, "one of A again", self.envs[0])
        self.act("sync", 0); self.act("sync", 0); self.act("sync", 1)
        self.assertEqual([self.live(0), self.live(1)], [["one of A again", "two"]] * 2)

    def test_a_page_kept_here_does_not_set_two_devices_against_each_other(self):
        """One page written under B stays on device 0: nothing is sent any more once both devices are in step."""
        self.act("join", 0, "A"); self.act("join", 1, "A")
        self.page(0, "one"); self.act("sync", 0); self.act("sync", 1)
        self.act("join", 0, "B"); self.act("sync", 0)
        self.page(0, "of B")
        self.act("join", 0, "A")
        self.quiet()

    def test_edited_under_another_account_then_deleted(self):
        """What was written and thrown away under B is still in Recently Deleted once A is back."""
        self.act("join", 0, "A"); one, _two = self.page(0, "one"), self.page(0, "two"); self.act("sync", 0)
        self.act("join", 0, "B"); self.act("sync", 0)
        self.edit(one, "a long text", self.envs[0]); self.open(0).soft_delete_note(one)
        self.act("join", 0, "A"); self.act("sync", 0)
        self.assertEqual(self.live(0), ["one", "two"])
        self.assertIn("a long text", [n.body for n in self.open(0).list_notes(deleted=True)])

    def test_unsent_edit_deleted_while_signed_out_after_another_account(self):
        """The same with a text written under A itself that was never sent."""
        self.act("join", 0, "A"); one, _two = self.page(0, "one"), self.page(0, "two"); self.act("sync", 0)
        self.edit(one, "more of A", self.envs[0])
        self.act("join", 0, "B"); self.act("join", 0, "A")
        self.open(0).soft_delete_note(one); self.act("sync", 0)
        self.assertIn("more of A", self.live(0) + [n.body for n in self.open(0).list_notes(deleted=True)])

    def test_a_folder_made_under_another_account(self):
        self.act("join", 0, "A"); self.page(0, "one"); self.act("sync", 0)
        self.act("join", 0, "B"); self.act("sync", 0)
        store = self.open(0); folder = store.create_folder("Only for B")
        note = store.create_note(title="Page", folder_id=folder.id)
        store.update_note(note.id, title="Page", body="of B", runs=())
        for _ in range(3):
            self.act("join", 0, "A")
            for _ in range(3):
                self.act("sync", 0)
            self.assertNotIn("Only for B", str(self.hub.accounts["A"].layout))
            self.assertIn("of B", self.live(0))

    def test_a_page_of_another_account_restored_under_this_one(self):
        """Written and deleted under B, restored under A: the person gives it to A."""
        self.act("join", 0, "A"); self.page(0, "one"); self.act("sync", 0)
        self.act("join", 0, "B"); self.act("sync", 0)
        page = self.page(0, "of B"); self.open(0).soft_delete_note(page)
        self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
        self.assertNotIn("of B", self.sent("A"))
        self.open(0).restore_note(page); self.act("sync", 0)
        self.assertIn("of B", self.sent("A"))
        self.quiet()

    def sent(self, name):
        return [row["body"] for row in self.hub.accounts[name].rows.values()]

    def order(self, d):
        """The sidebar of a device as the texts of its pages and the names of its folders."""
        return [getattr(item, "body", None) or item.name for item in self.open(d).root_items()]

    def quiet(self, rounds=6):
        """After one exchange nothing more is sent."""
        for _ in range(2):
            for d in range(len(self.envs)):
                if self.who[d]:
                    self.act("sync", d)
        before = [(account.posts, account.revision) for account in self.hub.accounts.values()]
        for _ in range(rounds):
            for d in range(len(self.envs)):
                if self.who[d]:
                    self.act("sync", d)
        self.assertEqual([(account.posts, account.revision) for account in self.hub.accounts.values()], before)

    def test_what_stays_here_keeps_its_place_and_is_not_named_there(self):
        """A page and a folder of B between A's pages: both devices arrange the sidebar, neither loses anything."""
        self.act("join", 0, "A"); self.act("join", 1, "A")
        one, two, three = (self.page(0, body) for body in ("one", "two", "three"))
        store = self.open(0)
        for note in (one, two, three):
            store.place_root("note", note, None)
        self.act("sync", 0); self.act("sync", 1)
        self.act("join", 0, "B"); self.act("sync", 0)
        of_b, folder = self.page(0, "of B"), store.create_folder("Only for B")
        self.page_in(folder.id, "in it")
        store.place_root("note", of_b, "note:" + two); store.place_root("folder", folder.id, "note:" + three)
        self.act("join", 0, "A"); self.act("sync", 0)
        self.assertEqual(self.order(0), ["one", "of B", "two", "Only for B", "three"])
        self.quiet()
        self.assertEqual(self.order(0), ["one", "of B", "two", "Only for B", "three"])
        self.assertEqual(self.hub.accounts["A"].layout["root"]["order"], ["note:" + one, "note:" + two, "note:" + three])
        self.open(1).place_root("note", three, "note:" + one)
        self.quiet()
        self.assertEqual(self.order(1), ["three", "one", "two"])
        self.assertEqual(self.order(0), ["three", "one", "of B", "two", "Only for B"])
        store.place_root("note", one, "note:" + three)
        self.quiet()
        self.assertEqual((self.order(0), self.order(1)), (["one", "three", "of B", "two", "Only for B"], ["one", "three", "two"]))
        self.edit(of_b, "taken up by A", self.envs[0])     # now it is A's, in its place
        self.quiet()
        self.assertEqual(self.order(1), ["one", "three", "taken up by A", "two"])
        self.assertNotIn(folder.id, str(self.hub.accounts["A"].layout))

    def page_in(self, folder, body):
        store = self.open(0); note = store.create_note(title="Page", folder_id=folder)
        return store.update_note(note.id, title="Page", body=body, runs=()).id

    def test_a_page_this_device_could_not_take_keeps_its_place(self):
        self.act("join", 0, "A"); self.act("join", 1, "A")
        pages = [self.page(0, body) for body in ("one", "two", "three", "four")]
        for page in pages:
            self.open(0).place_root("note", page, None)
        self.act("sync", 0)
        from prairie_apps.connect_notes import NotesDeltaSync
        real = NotesDeltaSync._take
        with mock.patch.object(NotesDeltaSync, "_take", lambda sync_, store, item, *a, **kw: (
                item["id"] != pages[1] and real(sync_, store, item, *a, **kw))):
            self.act("sync", 1)
            self.assertEqual(self.order(1), ["one", "three", "four"])
            self.open(1).place_root("note", pages[3], "note:" + pages[0])
            self.act("sync", 1)
        self.assertEqual(self.hub.accounts["A"].layout["root"]["order"], ["note:" + pages[n] for n in (3, 0, 1, 2)])
        self.quiet()
        self.assertEqual((self.order(0), self.order(1)), (["four", "one", "two", "three"],) * 2)

    def test_a_folder_deleted_elsewhere_that_stays_here(self):
        """It still holds a page of B: it stays on this device, and the two devices have nothing to say about it."""
        self.act("join", 0, "A"); self.act("join", 1, "A")
        self.page(0, "one"); folder = self.open(0).create_folder("Of A")
        self.act("sync", 0); self.act("sync", 1)
        self.act("join", 0, "B"); self.act("sync", 0); self.page_in(folder.id, "of B")
        self.act("join", 0, "A"); self.act("sync", 0)
        self.open(1).delete_folder(folder.id); self.act("sync", 1)
        self.quiet()
        self.assertEqual([f.name for f in self.open(0).list_folders()], ["Of A"])
        self.assertNotIn(folder.id, str(self.hub.accounts["A"].layout))

    def test_a_page_in_recently_deleted_is_no_reason_to_send(self):
        self.act("join", 0, "A"); self.act("join", 1, "A")
        pages = [self.page(0, body) for body in ("one", "two", "three")]
        self.act("sync", 0); self.act("sync", 1)
        self.open(1).soft_delete_note(pages[0])
        self.quiet()
        self.act("join", 0, "B"); self.open(0).soft_delete_note(pages[1]); self.act("join", 0, "A")
        self.quiet()
        self.assertEqual((self.live(0), self.live(1)), (["three", "two"],) * 2)

    def test_a_folder_made_under_another_account_before_this_one_had_any_layout(self):
        self.act("join", 0, "B"); self.act("join", 0, "A")
        folder = self.open(0).create_folder("Only for A")
        self.act("sync", 0); self.act("join", 0, "B")
        for _ in range(3):
            self.act("sync", 0)
        self.assertNotIn("Only for A", str(self.hub.accounts["B"].layout))
        self.page_in(self.open(0).create_folder("Of B").id, "of B")
        self.quiet()
        self.assertEqual([item["name"] for item in self.hub.accounts["B"].layout.values() if item["kind"] == "folder"], ["Of B"])
        self.assertNotIn(folder.id, str(self.hub.accounts["B"].layout))

    def test_the_kept_text_is_kept_once(self):
        """Written under B and deleted, then signed in to and fro: one copy, in Recently Deleted, sent to nobody."""
        self.act("join", 0, "A"); one = self.page(0, "one"); self.act("sync", 0)
        self.act("join", 0, "B"); self.act("sync", 0)
        self.edit(one, "of B", self.envs[0]); self.open(0).soft_delete_note(one)
        for _ in range(3):
            self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
            self.assertEqual(self.live(0), ["one"])
            self.assertEqual([(n.title, n.body) for n in self.open(0).list_notes(deleted=True)], [("Page (other copy)", "of B")])
            self.act("join", 0, "B"); self.act("sync", 0)
        self.assertEqual((self.sent("A"), self.sent("B")), (["one"], []))

    def test_deleted_under_another_account_as_the_account_had_it(self):
        """No copy of a text the account has, or had until another device wrote a newer one."""
        self.act("join", 0, "A"); self.act("join", 1, "A")
        one, two = self.page(0, "one"), self.page(0, "two")
        self.act("sync", 0); self.act("sync", 1)
        self.act("join", 0, "B"); self.act("sync", 0)
        self.open(0).soft_delete_note(one); self.open(0).soft_delete_note(two)
        self.edit(two, "two, newer", self.envs[1]); self.act("sync", 1)
        self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
        self.assertEqual((self.live(0), self.open(0).list_notes(deleted=True)), (["one", "two, newer"], ()))

    def test_an_unsent_text_on_a_page_only_moved_under_another_account(self):
        for gone in (False, True):
            with self.subTest(deleted=gone):
                self.begin(0, 1, "AB")
                self.act("join", 0, "A"); one = self.page(0, "one"); self.act("sync", 0)
                self.edit(one, "more of A", self.envs[0])
                self.act("join", 0, "B"); self.act("sync", 0)
                self.open(0).soft_delete_note(one) if gone else self.open(0).set_note_favorite(one, True)
                self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
                self.assertIn("more of A", self.live(0) + [n.body for n in self.open(0).list_notes(deleted=True)])
                self.assertIn("one", self.live(0))

    def test_unsent_text_of_a_deleted_page_that_comes_back_after_another_account(self):
        """Text device 0 never sent is in Recently Deleted with its page; the page is restored on device 1. ``here``:
        who deleted it. Between: nothing, or account B signed in on device 0 for a moment."""
        for here in (True, False):
            for other in (False, True):
                with self.subTest(deleted_here=here, other_account_between=other):
                    self.begin(0, 2, "AB")
                    self.act("join", 0, "A"); self.act("join", 1, "A")
                    one, _two = self.page(0, "one"), self.page(0, "two"); self.act("sync", 0); self.act("sync", 1)
                    self.edit(one, "a long text", self.envs[0])
                    self.open(0 if here else 1).soft_delete_note(one)
                    for d in (1, 0, 1):
                        self.act("sync", d)
                    self.assertEqual((self.live(0), self.live(1)), (["two"], ["two"]))
                    self.assertIn("a long text", [n.body for n in self.open(0).list_notes(deleted=True)])
                    if other:
                        self.act("join", 0, "B"); self.act("sync", 0)
                    self.open(1).restore_note(one); self.act("sync", 1)
                    if other:
                        self.act("join", 0, "A")
                    self.act("sync", 0); self.act("sync", 0)
                    self.assertIn("one", self.live(0))
                    self.assertIn("a long text", self.live(0) + [n.body for n in self.open(0).list_notes(deleted=True)])

    def link(self, note, word, d=0):
        store = self.open(d); mine = store.get_note(note)
        store.update_note(note, title=mine.title, body=mine.body, runs=(
            {"start": 0, "end": 2, "style": "link", "href": "https://x.example/" + word},))

    def links(self, d=0):
        return {run["href"].rpartition("/")[2] for deleted in (False, True) for n in self.open(d).list_notes(deleted=deleted) for run in n.runs}

    def test_unsent_formatting_on_a_page_touched_under_another_account(self):
        """A's own link, not sent yet when B signs in, on a page then only moved, or deleted."""
        for gone in (False, True):
            with self.subTest(deleted=gone):
                self.begin(0, 1, "AB")
                self.act("join", 0, "A"); one = self.page(0, "one"); self.act("sync", 0); self.link(one, "mine")
                self.act("join", 0, "B"); self.act("sync", 0)
                self.open(0).soft_delete_note(one) if gone else self.open(0).set_note_favorite(one, True)
                self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
                self.assertEqual(self.links(), {"mine"})

    def test_the_list_of_folders_is_reset_after_the_return(self):
        self.act("join", 0, "A"); self.page(0, "one"); self.open(0).create_folder("Of A"); self.act("sync", 0)
        self.act("join", 0, "B"); self.act("sync", 0)
        self.page_in(self.open(0).create_folder("Only for B").id, "of B")
        self.act("join", 0, "A"); self.act("sync", 0); self.act("sync", 0)
        self.assertNotIn("Only for B", str(self.hub.accounts["A"].layout))
        self.hub.accounts["A"].layout.clear(); self.hub.accounts["A"].layout_revision += 1
        self.act("sync", 0); self.act("sync", 0)
        self.assertNotIn("Only for B", str(self.hub.accounts["A"].layout))


class Histories(unittest.TestCase):
    def test_histories(self):
        for seed in range(FIRST_SEED, FIRST_SEED + HISTORIES):
            devices, accounts = ((1, "AB"), (2, "AB"), (3, "ABC"), (1, "A"))[seed % 4]
            with self.subTest(seed=seed, devices=devices, accounts=accounts):
                bad, acts = run(seed, devices, accounts, refuses=seed % 3 != 0)
                self.assertFalse(bad, "\n".join(acts))


def main(first, count, devices, accounts):
    kinds, shown = {}, int(os.environ.get("SHOW", "1"))
    for seed in range(first, first + count):
        try:
            bad, acts = run(seed, devices, accounts, refuses=seed % 3 != 0)
        except Exception as error:  # noqa: BLE001
            bad, acts = [("error " + type(error).__name__, str(error), traceback.format_exc().splitlines()[-6:])], []
        for kind in {b[0] for b in bad}:
            kinds.setdefault(kind, []).append((len(acts), seed))
            if len(kinds[kind]) <= shown:
                print(seed, bad, *acts, sep="\n  ")
    print({k: (len(v), min(v)) for k, v in kinds.items()}, "of", count)


if __name__ == "__main__":
    if len(sys.argv) == 5:
        main(*(int(value) for value in sys.argv[1:4]), sys.argv[4])
    else:
        unittest.main()
