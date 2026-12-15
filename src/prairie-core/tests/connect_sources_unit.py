# SPDX-License-Identifier: Apache-2.0

"""What an earlier sign-in's address book, calendar and task list hold reaches its account (connect_sources.py). Made-up data."""
import contextlib
import importlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import connect_library_return_unit as ret
from prairie_apps import connect_contacts, connect_library as library, connect_sources as sources, connect_sync as sync

KINDS = {"CARD": "luma-connect-contacts-00000000old", "VEVENT": "luma-connect-00000000old", "VTODO": "luma-connect-00000000old-tasks"}
HOME = {"CARD": "system-address-book", "VEVENT": "system-calendar", "VTODO": "system-task-list"}


class Killed(BaseException):
    pass


class LeftOver(ret.DavReturn):
    locals().update({name: None for name in dir(ret.DavReturn) if name.startswith("test_")})

    def pass_(self):
        self.sync(fails=True)

    def said(self, kind, where=None):
        items = self.evo.server["A", kind] if where is None else where
        return sorted(text for text, _stamp in items.values())

    def left(self, items, unsent=(), account="A"):
        for kind, uid in KINDS.items():
            self.evo.leave_behind(kind, uid, account, items, unsent)

    def account(self, items, name="A"):
        for kind in KINDS:
            self.evo.server[name, kind].update({item: (text, "20261213070000") for item, text in items.items()})

    def test_the_same_account(self):
        self.account({"same": "Same", "newer": "Newer there", "both": "Changed there", "other-id": "Twin"})
        self.left({"same": "Same", "newer": "Older", "both": "Changed here", "new": "New here", "twin": "Twin", "gone": "Deleted there"},
                  unsent=("both", "new", "twin"))
        self.join("A"); self.pass_(); self.pass_()
        for kind, old in KINDS.items():
            self.assertEqual(self.said(kind), ["Changed here", "Changed there", "New here", "Newer there", "Same", "Twin"])
            self.assertEqual(self.evo.server["A", kind]["new"][0], "New here", "under its own id")
            self.assertEqual(self.said(kind, self.evo.personal[kind]), ["Deleted there"])
            self.assertNotIn(old, self.evo.sources)
            self.assertNotIn(self.evo.default[kind], (None, old, HOME[kind]))
        directory = sync.connect_data_directory(self.env)
        self.assertEqual({path.stem for path in directory.glob("*-backups/luma-*")}, set(KINDS.values()))

    def test_a_change_evolution_gave_up_on(self):
        self.account({"one": "One", "old": "Newer there"}); self.left({"one": "One", "old": "Older"})
        for kind, old in KINDS.items():
            self.evo.sources[old]["one"] = ("One, changed", "20261213080000")
            self.evo.server["A", kind]["old"] = ("Newer there", "20261213080000")
        self.join("A"); self.pass_(); self.pass_()
        for kind in KINDS:
            self.assertEqual(self.said(kind), ["Newer there", "One", "One, changed"])

    def test_a_place_the_person_chose_stays(self):
        self.join("A"); self.pass_()
        self.evo.sources["own"] = {}; self.evo.default["VEVENT"] = "own"; self.evo.default["CARD"] = HOME["CARD"]
        self.pass_()
        self.assertEqual((self.evo.default["VEVENT"], self.evo.default["CARD"]), ("own", HOME["CARD"]))

    def test_another_accounts_is_not_touched(self):
        self.left({"b": "Of B", "new": "New of B"}, unsent=("new",), account="B")
        self.join("A"); self.pass_(); self.pass_()
        for kind, old in KINDS.items():
            self.assertEqual((self.said(kind), self.said(kind, self.evo.sources[old])), ([], ["New of B", "Of B"]))
            self.assertNotEqual(self.evo.default[kind], old)

    def test_while_the_library_is_anothers(self):
        self.evo.put("CARD", "a", "Of A"); self.join("A"); self.pass_(); self.leave()
        self.left({"a": "Of A", "new": "New here"}, unsent=("new",))
        self.join("B"); self.pass_()
        self.assertEqual(self.evo.default, HOME, "a held library's new items stay in Personal")
        self.assertEqual({kind: self.said(kind, self.evo.sources[old]) for kind, old in KINDS.items()}, dict.fromkeys(KINDS, ["New here", "Of A"]))
        self.leave(); self.join("A"); self.pass_(); self.pass_()
        self.assertEqual(self.evo.all("B"), {kind: {} for kind in KINDS})
        for kind, old in KINDS.items():     # made here before or under B: nobody can tell
            self.assertNotIn("New here", self.said(kind))
            self.assertIn("New here", self.said(kind, self.evo.personal[kind]))
            self.assertNotIn(old, self.evo.sources)

    def test_a_hub_that_is_away_and_an_address_book_service_that_is(self):
        self.join("A"); self.pass_()
        self.left({"new": "New here"}, unsent=("new",))
        for field, owner in (("offline", self.hub), ("drop", self.evo)):
            before = getattr(owner, field); setattr(owner, field, not before)
            self.pass_()
            self.assertEqual({old: self.said(None, self.evo.sources[old]) for old in KINDS.values()}, dict.fromkeys(KINDS.values(), ["New here"]))
            setattr(owner, field, before)
        self.pass_()
        for kind, old in KINDS.items():
            self.assertEqual((self.said(kind), old in self.evo.sources), (["New here"], False))

    def test_signing_out_takes_the_address_book_along(self):
        self.join("A"); self.pass_(); self.evo.server["A", "CARD"]["one"] = ("One", "20261213070000")
        self.leave()
        self.assertEqual((self.evo.sources, self.said("CARD", self.evo.personal["CARD"])), ({}, ["One"]))
        self.evo.put("CARD", "new", "Signed out"); self.join("A"); self.pass_()
        self.assertEqual((self.said("CARD"), self.evo.personal["CARD"]), (["One", "Signed out"], {}))

    def here(self, kind):
        """What a person sees of one kind, in every place there is."""
        of = {"CARD": "contacts", "VEVENT": "calendar", "VTODO": "tasks"}[kind]
        return sorted(text for uid in self.evo.store(of).uids for text, _stamp in self.evo.where(uid, kind).values())

    def test_a_sign_out_the_hub_refuses(self):
        """The person stays signed in: everything goes back to where it was, with what was made meanwhile."""
        self.account({"one": "One", "two": "Two"}); self.join("A"); self.pass_()
        refused = sync.HubResponseError(503, "away")
        for _ in range(2):
            with mock.patch.object(ret.services, "stop_units"), mock.patch.object(
                    ret.base.TwoAccounts, "post_json", side_effect=refused), self.assertRaises(sync.ConnectError):
                sync.sign_out(environment=self.env, http=self.hub, out=io.StringIO())
            self.assertIsNotNone(sync.load_identity(self.env))
        for kind in KINDS:
            self.evo.put(kind, "new", "Made meanwhile")
        self.pass_(); self.pass_()
        for kind in KINDS:
            self.assertEqual((self.here(kind), self.said(kind)), (["Made meanwhile", "One", "Two"],) * 2)
            self.assertEqual(self.evo.personal[kind], {})

    def test_sent_after_a_refused_sign_out(self):
        """What Evolution still had to send of the old address book went out with the new one: here once."""
        self.account({"one": "One"}); self.join("A"); self.pass_()
        for uid in self.evo.sources:
            self.evo.sources[uid] = {"one": ("One, changed", "20261213070000")}
            self.evo.owners[uid], self.evo.unsent[uid] = "A", {"one"}
        with mock.patch.object(ret.services, "stop_units"), mock.patch.object(
                ret.base.TwoAccounts, "post_json", side_effect=sync.HubResponseError(503, "away")), self.assertRaises(sync.ConnectError):
            sync.sign_out(environment=self.env, http=self.hub, out=io.StringIO())
        self.account({"one": "One, changed"})
        with mock.patch.object(connect_contacts, "_stamped", side_effect=AssertionError("sent again")):
            self.pass_(); self.pass_()
        for kind in KINDS:
            self.assertEqual((self.here(kind), self.said(kind)), (["One, changed"], ["One, changed"]))

    def test_a_sign_out_while_the_hub_is_away_moves_nothing(self):
        self.account({"one": "One"}); self.join("A"); self.pass_(); self.hub.offline = True
        with self.assertRaises(sync.ConnectError):
            self.leave()
        self.assertEqual((len(self.evo.sources), self.evo.personal), (3, {kind: {} for kind in KINDS}))

    def test_a_sign_out_cut_off_anywhere(self):
        """Then a pass, or the sign-out again and a sign-in: everything is there once, and back where it was."""
        steps = [(connect_contacts, "_client"), (connect_contacts, "_all_cards"), (connect_contacts, "server_cards"), (sync, "_save_state"),
                 (library, "_save"), (library, "after_sign_out"), ("prairie_apps.calendar_backend", "import_ics"),
                 ("prairie_apps.calendar_backend", "remove_calendar"), ("prairie_apps.calendar_backend", "export_ics"), (ret.base.TwoAccounts, "post_json")]
        steps = [(importlib.import_module(owner) if isinstance(owner, str) else owner, name) for owner, name in steps]
        for again in (False, True):
            at = 0
            while True:
                at += 1
                self.setUp(); self.account({"one": "One", "two": "Two"}); self.join("A"); self.pass_()
                count = [0]

                def cut(run):
                    def step(*args, **how):
                        for after in (False, True):
                            count[0] += 1
                            if count[0] == at:
                                raise Killed
                            done = done if after else run(*args, **how)
                        return done
                    return step
                killed = False
                with contextlib.ExitStack() as stack:
                    for owner, name in steps:
                        stack.enter_context(mock.patch.object(owner, name, cut(getattr(owner, name))))
                    try:
                        self.leave()
                    except Killed:
                        killed = True
                if again and sync.load_identity(self.env) is not None:
                    self.leave()
                if sync.load_identity(self.env) is None:
                    self.join("A")
                self.pass_(); self.pass_()
                for kind in KINDS:
                    with self.subTest(at=at, kind=kind, again=again):
                        self.assertEqual((self.here(kind), self.said(kind), self.evo.personal[kind]), (["One", "Two"], ["One", "Two"], {}))
                self.doCleanups()
                if not killed:
                    break
            self.assertGreater(at, 30)

    def test_what_was_changed_just_before_the_sign_out(self):
        """Evolution hadn't sent it yet, or was refused and says nothing. Changed in the account after that as well: both stay."""
        for there, said in ((False, True), (True, True), (False, False)):
            self.setUp(); self.account({"one": "One", "two": "Two"}); self.join("A"); self.pass_()
            for uid in [uid for uid in self.evo.sources]:
                self.evo.sources[uid] = {**self.evo.sources[uid], "one": ("One, changed", "20261213070000" if said else "20261213080000"), "new": ("New", "20261213080000")}
                self.evo.owners[uid], self.evo.unsent[uid] = "A", {"one", "new"} if said else set()
            self.leave()
            if there:
                for kind in KINDS:
                    self.evo.server["A", kind]["one"] = ("One, there", "20261213090000")
            self.join("A"); self.pass_(); self.pass_()
            for kind in KINDS:
                with self.subTest(kind=kind, there=there, said=said):
                    want = ["New", "One, changed", *["One, there"] * there, "Two"]
                    self.assertEqual((self.said(kind), self.evo.personal[kind]), (want, {}))
            self.doCleanups()

    def test_a_calendar_that_was_just_made_is_waited_for(self):
        """Evolution lets nothing be written into it before the server answered."""
        writable = []

        class Client:
            def is_readonly(self):
                writable.append(len(writable) >= 1)
                return not writable[-1]

        def take(uid, text, tasks=False):
            if not uid.startswith("system"):
                self.assertTrue(writable and writable[-1]); writable.clear()
            return self.evo.take(uid, text, tasks=tasks)
        for kind in KINDS:
            self.evo.put(kind, "one", "One")
        with mock.patch("prairie_apps.calendar_backend._client", lambda *_a, **_k: (Client(),)), \
                mock.patch("prairie_apps.calendar_backend.import_ics", take), mock.patch("time.sleep"):
            self.join("A"); self.pass_()
        for kind in KINDS:
            self.assertEqual(self.said(kind), ["One"])

    def test_changed_on_both_sides_while_signed_out(self):
        for later in ("here", "there"):
            self.setUp(); self.account({"one": "One", "two": "Two"}); self.join("A"); self.pass_(); self.leave()
            for kind in KINDS:
                self.evo.put(kind, "one", "One here", 5)
                self.evo.server["A", kind]["one"] = ("One there", "20261213090900" if later == "there" else "20261213090100")
                self.evo.put(kind, "two", "Two here", 5)
            self.join("A"); self.pass_(); self.pass_()
            for kind in KINDS:
                with self.subTest(kind=kind, later=later):
                    self.assertEqual((self.said(kind), self.evo.personal[kind]), (["One here", "One there", "Two here"], {}))
                    self.assertEqual(self.evo.server["A", kind]["one"][0], "One there", "the account's keeps its id")
            self.doCleanups()

    def test_sent_as_the_sign_out_ran_and_another_account_between(self):
        self.account({"one": "One"}); self.join("A"); self.pass_()
        for uid in self.evo.sources:
            self.evo.sources[uid] = {"one": ("One, changed", "20261213070000"), "new": ("New", "20261213070000")}
            self.evo.owners[uid], self.evo.unsent[uid] = "A", {"one", "new"}
        self.leave()
        self.account({"one": "One, changed", "new": "New"})
        self.join("B"); self.pass_(); self.leave(); self.join("A"); self.pass_(); self.pass_()
        for kind in KINDS:
            self.assertEqual(self.here(kind), ["New", "One, changed"])

    def test_another_account_never_gets_the_copies(self):
        self.account({"one": "One", "two": "Two"}); self.join("A"); self.pass_(); self.leave()
        for kind in KINDS:
            self.evo.put(kind, "one", "One, edited signed out", 5)
        for _ in range(2):
            self.join("B"); self.pass_()
            identity = sync.load_identity(self.env)
            from prairie_apps import connect_adopt
            asked = connect_adopt.question(self.env, identity)
            self.assertFalse(connect_adopt.answer("adopt", **asked, services=["contacts", "calendar"], environment=self.env, http=self.hub))
            for kind in KINDS:
                self.evo.put(kind, "two", "Two, edited under B", 6); self.evo.put(kind, "b", "Of B", 6)
            self.pass_(); self.leave()
        self.assertEqual(self.evo.all("B"), {kind: {} for kind in KINDS})
        self.join("A"); self.pass_(); self.pass_()
        for kind in KINDS:
            self.assertEqual(self.said(kind), ["One", "Two"])
            self.assertEqual(self.said(kind, self.evo.personal[kind]), ["Of B", "One, edited signed out", "Two, edited under B"])

    def test_a_sign_out_the_address_book_service_refuses(self):
        self.join("A"); self.pass_()
        with mock.patch.object(connect_contacts, "disconnect_contacts", side_effect=RuntimeError("no")):
            self.leave()
        self.assertIsNone(sync.load_identity(self.env))
        self.assertEqual(len(self.evo.sources), 1)

    def test_cut_off_anywhere(self):
        """Also after the account's copy was edited or deleted elsewhere before the next pass."""
        at = 0
        while True:
            at += 1
            self.setUp(); self.account({"both": "Changed there"})
            self.left({"both": "Changed here", "new": "New here", "gone": "Deleted there"}, unsent=("both", "new"))
            self.join("A"); count, real = [0], self.evo.store

            def store(*args):
                found = real(*args)
                for name in ("add", "remove", "choose", "read"):
                    def step(*a, run=getattr(found, name)):
                        count[0] += 1
                        if count[0] == at:
                            raise Killed
                        done = run(*a); count[0] += 1
                        if count[0] == at:
                            raise Killed
                        return done
                    setattr(found, name, step)
                return found
            killed = False
            with mock.patch.object(sources, "store", store):
                try:
                    self.pass_()
                except Killed:
                    killed = True
            if edited := at % 2 and all("new" in self.evo.server["A", kind] for kind in KINDS):
                for kind in KINDS:
                    self.evo.server["A", kind]["new"] = ("Edited there", "20261213100000")
            self.pass_(); self.pass_()
            for kind, old in KINDS.items():
                with self.subTest(at=at, kind=kind):
                    self.assertEqual(self.said(kind), ["Changed here", "Changed there", "Edited there" if edited else "New here"])
                    self.assertEqual(self.said(kind, self.evo.personal[kind]), ["Deleted there"])
                    self.assertNotIn(old, self.evo.sources)
            self.doCleanups()
            if not killed:
                break
        self.assertGreater(at, 30)


class Text(unittest.TestCase):
    def test_a_picture_goes_with_the_card(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a b.JPEG"; path.write_bytes(b"\xff\xd8picture")
            card = "BEGIN:VCARD\r\nFN:One\r\nPHOTO;VALUE=uri:" + path.as_uri() + "\r\nEND:VCARD"
            plain = "BEGIN:VCARD\r\nFN:One\r\nPHOTO;TYPE=JPEG;ENCODING=b:/9hwaWN0dXJl\r\nEND:VCARD"
            folded = card[:40] + "\r\n " + card[40:]
            for text in (card, folded):
                self.assertEqual(library.contents(connect_contacts._with_pictures(text)), library.contents(plain))
            path.unlink()
            self.assertIn("file:", connect_contacts._with_pictures(card))

    def test_a_nickname_as_the_account_writes_it(self):
        """Evolution sends it without the backslash."""
        card = "BEGIN:VCARD\r\nFN:One\r\nNICKNAME:{}\r\nCATEGORIES:{}\r\nEND:VCARD".format
        self.assertEqual(library.contents(card("A\\, b", "x")), library.contents(card("A, b", "x")))
        self.assertNotEqual(library.contents(card("A", "x\\,y")), library.contents(card("A", "x,y")))

    def test_changed_now(self):
        """A card or event that goes over the account's has a later time than it, and is the same otherwise."""
        from prairie_apps import connect_calendar
        card = "BEGIN:VCARD\r\nREV:20251213T000000Z\r\nFN:One\r\nEND:VCARD"
        self.assertGreater(connect_contacts._rev(connect_contacts._stamped(card)), "20261200000000")
        self.assertEqual(library.contents(connect_contacts._stamped(card)), library.contents(card))
        event = "BEGIN:VEVENT\r\nUID:{}\r\nLAST-MODIFIED:20251213T000000Z\r\nBEGIN:VALARM\r\nACTION:AUDIO\r\nEND:VALARM\r\nEND:VEVENT\r\n"
        text = "BEGIN:VCALENDAR\r\n" + event.format("a") + event.format("b") + "END:VCALENDAR\r\n"
        now = connect_calendar.stamped(text, "VEVENT", {"a"})
        versions = connect_calendar.component_versions(now)
        self.assertGreater(versions["a"], "20261200000000"); self.assertEqual(versions["b"], "20251213000000")
        self.assertEqual(library.contents(now), library.contents(text))

    def test_a_card_goes_over_the_one_there_with_its_tag(self):
        card = "BEGIN:VCARD\r\nFN:{}\r\nX-EVOLUTION-WEBDAV-ETAG:{}\r\nEND:VCARD".format
        self.assertEqual(connect_contacts._tagged(card("New", "1"), card("Old", "2")), card("New", "2"))
        self.assertEqual(connect_contacts._tagged(card("New", "1"), ""), card("New", "1"))

    def test_what_an_item_says_whatever_its_uid(self):
        event = "BEGIN:VEVENT\r\nUID:{0}\r\nSUMMARY:S\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:{0}\r\nRECURRENCE-ID:1\r\nSUMMARY:{1}\r\nEND:VEVENT\r\n"
        say = lambda *a: sources.says("calendar", event.format(*a))
        self.assertEqual(say("a", "T"), say("b", "T"))
        self.assertNotEqual(say("a", "T"), say("a", "U"))


if __name__ == "__main__":
    unittest.main()
