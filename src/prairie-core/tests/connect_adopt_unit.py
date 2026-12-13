# SPDX-License-Identifier: Apache-2.0

"""Taking a library of no known account into the one signed in now: nothing is lost on either side."""

import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import connect_library_cutoff_unit as cut
import connect_library_return_unit as ret
import connect_library_unit as base
from prairie_apps import connect_adopt as adopt, connect_library as library, connect_sync as sync
from prairie_apps.connect_collections import COLLECTIONS

Died = cut.Died
WEATHER = next(c for c in COLLECTIONS if c.name == "weather-places")


def place(name, latitude=1.0):
    return {"uid": name, "name": name, "latitude": latitude, "longitude": 2.0, "timezone": "UTC"}


class Adopt(cut.Dav):
    locals().update({name: None for name in dir(cut.Dav) if name.startswith("test_")})
    ON = ("notes", "weather-places", "contacts", "calendar")

    def texts(self, component, url, *_a):
        card = component == "CARD"
        show = (lambda u, t, s: json.dumps([t, s])) if card else (
            lambda u, t, s: f"BEGIN:{component}\r\nUID:{u}\r\nSUMMARY:{t}\r\nLAST-MODIFIED:{s}\r\nEND:{component}\r\n")
        return {u: show(u, t, s) for u, (t, s) in self.evo.server[url.split("|")[0], component].items()}

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(adopt, "server_texts", self.texts); patch.start(); self.addCleanup(patch.stop)

    def sync(self, env=None, fails=True):
        return super().sync(env, fails)

    def put_places(self, env, *places):
        path = WEATHER.path(env); path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(places))

    def signed_out_at_the_update(self):
        """As the released version leaves a device: signed out, which took the sync state and left the lock file."""
        directory = sync.connect_data_directory(self.env)
        (directory / "libraries.json").unlink(missing_ok=True)
        (directory / ".sync.lock").touch()
        sync._save_state({}, self.env)

    def ask(self):
        row = {s["id"]: s for s in sync.status(environment=self.env, http=self.hub)["services"]}
        asked = sync.status(environment=self.env, http=self.hub)["library_question"]
        return asked, {name for name, value in row.items() if value.get("held_reason") == library.OWNER_UNKNOWN}

    def say(self, choice="adopt", **changed):
        asked, services = self.ask()
        return adopt.answer(choice, **{**asked, "services": services, **changed}, environment=self.env, http=self.hub)

    def prepare(self):
        """Pages, places, cards, events and tasks: the same, different, only here, only there, deleted here."""
        self.ids = {name: self.write(name, f"{name} text") for name in ("same", "differs", "icon", "here", "trash", "oldtrash")}
        there = self.store(self.other)
        for name, page in self.ids.items():
            if name == "here":
                continue
            note = self.store().get_note(page)
            there.put_synced_note(page, title=name, body="other text" if name in ("differs", "oldtrash") else note.body, runs=(),
                                  folder_id=None, folder_name="", favorite=False, created_at=note.created_at, modified_at=note.modified_at)
        self.write("there", "there text", self.other)
        self.store().set_mark("note", self.ids["icon"], {"kind": "emoji", "value": "🌊"})
        for name in ("trash", "oldtrash"):
            self.store().soft_delete_note(self.ids[name])
        self.put_places(self.other, place("Same"), place("Differs", 9.0), place("There"))
        from prairie_apps import connect_services as services
        services.save_enabled(sync.connect_data_directory(self.other), {s: s in ("notes", "weather-places") for s in services.SERVICE_IDS}, self.other)
        self.join("A", self.other); self.sync(self.other)
        for kind in self.evo.personal:
            server = self.evo.server["A", kind]
            server.update(same=("same", "20261213090000"), differs=("theirs", "20261213100000"), old=("theirs", "20261213080000"), there=("there", "20261213090000"))
            self.evo.personal[kind].update(same=("same", "20261213090000"), differs=("mine", "20261213090000"), old=("mine", "20261213110000"), here=("here", "20261213090000"))
        self.put_places(self.env, place("Here"), place("Differs", 5.0), place("Same"))
        self.signed_out_at_the_update()
        self.join("A")
        self.sync(fails=True)

    def check(self):
        pages = [(n["title"], n["body"]) for n in self.hub.accounts["A"].notes.values() if not n.get("deleted")]
        self.assertEqual(sorted(pages), sorted([
            ("same", "same text"), ("differs", "other text"), ("differs (other copy)", "differs text"), ("icon", "icon text"),
            ("icon (other copy)", "icon text"), ("here", "here text"), ("there", "there text"), ("trash", "trash text"), ("oldtrash", "other text")]))
        store = self.store()
        self.assertEqual(len(store.list_notes()), len(pages))
        self.assertEqual([(n.title, n.body) for n in store.list_notes(deleted=True)], [("oldtrash (other copy)", "oldtrash text")])
        copy = next(n for n in store.list_notes() if n.title == "icon (other copy)")
        self.assertEqual(store.get_mark("note", copy.id), {"kind": "emoji", "value": "🌊"})
        for kind in self.evo.personal:
            self.assertEqual(sorted(t for t, _s in self.evo.server["A", kind].values()),
                             ["here", "mine", "mine", "same", "theirs", "theirs", "there"], kind)
            self.assertEqual(self.evo.personal[kind], {})
        places = self.hub.accounts["A"].places
        self.assertEqual({k: v["latitude"] for k, v in places.items()}, {"Same": 1.0, "Differs": 9.0, "There": 1.0, "Here": 1.0})
        kept = list((sync.connect_data_directory(self.env) / "kept").glob("weather-places-*.json"))
        self.assertIn("5.0", "".join(path.read_text() for path in kept))
        self.assertEqual([self.held(name) for name in self.ON], [""] * len(self.ON))

    def test_merge(self):
        self.prepare()
        before = self.hub.holds("A")
        self.assertEqual(self.ask()[1], set(self.ON))
        self.assertTrue(self.say())
        self.assertEqual(self.hub.holds("A"), before, "the answer alone sends nothing")
        self.assertEqual(library.held_row("notes", self.env), {"held": ""})
        self.assertNotEqual(self.held(), "", "live editing waits for the merge")
        self.sync(); self.check()
        self.sync(); self.check()

    def test_the_ordinary_pass_loses(self):
        self.prepare(); self.assertTrue(self.say())
        with mock.patch.object(adopt, "adopting", lambda *_a: False), mock.patch("prairie_apps.connect_collections.adopting", lambda *_a: False), \
                mock.patch.object(adopt, "notes_sync", lambda _l: __import__("prairie_apps.connect_notes", fromlist=["x"]).NotesDeltaSync):
            self.sync(); self.sync()
        pages = {n["title"]: n for n in self.hub.accounts["A"].notes.values() if not n.get("deleted")}
        self.assertNotIn("trash", pages)
        self.assertNotIn("icon (other copy)", pages)
        for kind in self.evo.personal:
            texts = [t for t, _s in self.evo.server["A", kind].values()]
            self.assertEqual((texts.count("mine"), texts.count("theirs")), (1, 1), kind)
        self.assertEqual(self.hub.accounts["A"].places["Differs"]["latitude"], 5.0)

    def test_only_what_was_shown(self):
        self.prepare()
        before, (asked, services) = self.hub.holds("A"), self.ask()
        record = lambda: library._load(self.env)["libraries"]
        was = record()
        for wrong in ({"account": "x"}, {"device": "x"}, {"services": services - {"notes"}}, {"services": services | {"photos"}}, {"services": []}):
            for choice in ("adopt", "keep"):
                self.assertFalse(self.say(choice, **wrong), wrong)
        self.assertEqual((self.hub.holds("A"), record()), (before, was))
        self.join("B"); self.sync(fails=True)
        self.assertFalse(adopt.answer("adopt", **asked, services=services, environment=self.env, http=self.hub))

    def test_never_another_accounts(self):
        self.join("A"); self.write("One", "one of A"); self.sync(); self.leave(); self.join("B"); self.sync()
        self.assertEqual(self.ask()[1], set())
        asked = self.ask()[0]
        self.assertFalse(adopt.answer("adopt", **asked, services=["notes"], environment=self.env, http=self.hub))
        self.hub.offline = True
        self.assertFalse(adopt.answer("adopt", **asked, services=["notes"], environment=self.env, http=self.hub))
        self.hub.offline = False; self.sync()
        self.assertEqual(self.hub.accounts["B"].notes, {})

    def test_keep_then_sync_after_all(self):
        self.prepare(); before = self.hub.holds("A")
        self.assertTrue(self.say("keep")); self.sync(); self.sync()
        self.assertEqual(self.hub.holds("A"), before)
        row = library.held_row("notes", self.env)
        self.assertEqual((row["held_reason"], row["answer"]), (library.OWNER_UNKNOWN, "keep"))
        self.assertTrue(self.say()); self.assertTrue(adopt.answer("adopt", **self.ask()[0], services=self.ON, environment=self.env, http=self.hub))
        self.sync(); self.check()

    def test_withheld_stays(self):
        self.prepare(); scope = f"{base.HUB}|00000099-0000-4000-8000-000000000000"     # of no account known here
        state = sync._load_state(self.env)
        note = self.store().get_note(self.ids["here"])
        state[f"{scope}|notes-delta"] = {"store": str(sync.notes_store_path(self.env)), "withheld": {note.id: note.modified_at}}
        state[f"{scope}|dav-withheld"] = {"contacts": {"here": [library.contents(json.dumps(["here", "20261213090000"])), False]}}
        sync._save_state(state, self.env)
        self.assertTrue(self.say()); self.sync(); self.sync()
        self.assertNotIn(note.id, self.hub.accounts["A"].notes)
        self.assertNotIn("here", self.evo.server["A", "CARD"])
        self.assertIn("here", self.evo.personal["CARD"])

    def test_cut_off_anywhere(self):
        """Ended before or after each write, on disk, in the calendar service and at the Hub."""
        at = 0
        while True:
            at += 1
            self.doCleanups(); self.setUp(); self.prepare(); left = [at]
            def counted(real):
                def write(*args, **kw):
                    left[0] -= 1
                    if left[0] == 0:
                        raise Died
                    done = real(*args, **kw)
                    left[0] -= 1
                    if left[0] == 0:
                        raise Died
                    return done
                return write
            import os
            from prairie_apps import calendar_backend
            from prairie_apps.notes_backend import NotesStore
            client = ret.Evolution.client
            def book(evo, *args):
                found = client(evo, *args)
                for name in ("add_contacts_sync", "modify_contacts_sync", "remove_contacts_sync"):
                    setattr(found, name, counted(getattr(found, name)))
                return found
            patches = [mock.patch("os.replace", counted(os.replace)), mock.patch("prairie_apps.connect_contacts._client", lambda *a: book(self.evo, *a)),
                       mock.patch.object(base.TwoAccounts, "post_json", counted(base.TwoAccounts.post_json)),
                       *(mock.patch.object(NotesStore, name, counted(getattr(NotesStore, name)))
                         for name in ("put_synced_note", "soft_delete_note", "drop_page_state", "set_mark")),
                       *(mock.patch.object(calendar_backend, name, counted(getattr(calendar_backend, name)))
                         for name in ("import_ics", "create_calendar", "delete_event", "delete_task"))]
            with ret.contextlib_stack(patches):
                for step in (self.say, self.sync):
                    while True:
                        try:
                            step()
                        except Died:
                            self.assertFalse(step == self.sync and not self.held() and not self.hub.accounts["A"].notes)
                            continue
                        break
            self.sync()
            with self.subTest(at=at):
                self.check()
            if left[0] > 0:
                break
        print(f"cut off at {at - 1} points", file=sys.stderr)
        self.assertGreater(at, 60)


if __name__ == "__main__":
    unittest.main()
