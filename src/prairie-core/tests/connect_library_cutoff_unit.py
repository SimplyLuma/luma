# SPDX-License-Identifier: Apache-2.0
"""There and back between two accounts: everything that is sent is compared, and a pass, a sign-in or a sign-out
cut off anywhere goes on as if it hadn't been. Made-up data."""
import json
import io
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

import connect_library_unit as base
import connect_library_return_unit as ret
from connect_library_unit import LibraryCase, library, services, sync
from prairie_apps.notes_backend import NotesStore


class Died(BaseException):
    pass


class UsualCase(LibraryCase):
    def test_a_sync_run_by_hand_before_the_first_sign_in(self):
        """push() takes .sync.lock, then finds nobody signed in: "the first sync ever" it isn't."""
        self.write("One", "one")
        with self.assertRaises(sync.ConnectError):
            sync.push(environment=self.env, http=self.hub, out=io.StringIO())
        self.join("A"); self.sync()
        self.assertEqual(self.held(), "")


class ThereAndBack(LibraryCase):
    def meta(self):
        return {n["title"]: n.get("meta") for n in self.hub.accounts["A"].notes.values()}

    def under_b(self, change):
        self.a_with_two(); self.sync()
        a = self.meta()
        self.switch("B"); self.sync(); change(self.store()); self.sync()
        self.switch("A"); self.sync(); self.sync()
        self.assertEqual(self.meta(), a)

    def test_icon_changed_under_b(self):
        self.under_b(lambda store: store.set_mark("note", self.one, {"kind": "emoji", "value": "X"}))

    def test_pages_put_in_another_order_under_b(self):
        self.under_b(lambda store: store.reorder_note(self.two, self.one))

    def test_a_page_added_at_the_top_under_b(self):
        self.under_b(lambda store: store.reorder_note(store.create_note(title="New").id, self.one))

    def test_a_page_only_arranged_under_b_is_not_copied(self):
        self.under_b(lambda store: (store.reorder_note(self.two, self.one),
                                    store.set_mark("note", self.two, {"kind": "emoji", "value": "X"})))
        self.assertEqual(self.bodies(), ["one of A", "two of A"])
        kept = list((sync.connect_data_directory(self.env) / "kept").glob("notes-arrangement-*"))
        self.assertIn("emoji", kept[0].read_text())

    def test_typed_under_b_and_again_before_the_pages_were_compared(self):
        """One version holds both; none of it is taken as the account's, and none is lost."""
        self.a_with_two(); a = self.hub.holds("A")
        self.switch("B"); self.sync(); self.edit(self.one, "typed by B"); self.switch("A")
        with mock.patch("prairie_apps.connect_notes.NotesDeltaSync._set_aside", side_effect=sync.ConnectError("cut")):
            self.sync(fails=True)
        self.edit(self.one, "typed by B and A"); self.sync(); self.sync()
        self.assertEqual(self.hub.holds("A"), a)
        self.assertIn("typed by B and A", self.bodies())

    def test_cities_put_in_another_order_under_b(self):
        from prairie_apps.connect_collections import COLLECTIONS
        path = next(c for c in COLLECTIONS if c.name == "weather-places").path(self.env)
        path.parent.mkdir(parents=True)
        cities = [{"uid": n, "name": n, "latitude": 1.0, "longitude": 2.0, "timezone": "UTC"} for n in ("Alpha", "Beta")]
        path.write_text(json.dumps(cities)); self.join("A"); self.sync()
        self.switch("B"); self.sync(); path.write_text(json.dumps(cities[::-1])); self.switch("A")
        posts, real = [], base.TwoAccounts.post_json
        with mock.patch.object(base.TwoAccounts, "post_json", lambda hub, url, payload, *, token="": (
                posts.append(url), real(hub, url, payload, token=token))[1]):
            self.sync(); self.sync()
        self.assertEqual([url for url in posts if "/collections/weather-places" in url], [])
        self.assertEqual([city["uid"] for city in json.loads(path.read_text())], ["Alpha", "Beta"])

    def _changed_before_the_mark(self):
        self.edit(self.one, "typed by B"); self.store().soft_delete_note(self.two); self.write("New", "by B")
        self.sync(); self.switch("A"); self.sync(); self.sync()

    def test_the_process_died_between_the_sign_in_and_the_mark(self):
        self.a_with_two(); a = self.hub.holds("A")
        self.leave()
        with mock.patch.object(library, "record_sign_in", side_effect=OSError("died here")):
            self.join("B")
        self._changed_before_the_mark()
        self.assertEqual(self.hub.holds("A"), a)

    def test_b_signed_in_with_the_version_from_before(self):
        """Rolled back to today's release, signed in to B there, updated again."""
        self.a_with_two(); a = self.hub.holds("A")
        sync.state_file(self.env).unlink(); sync.device_file(self.env).unlink()
        with mock.patch.object(library, "record_sign_in"):
            self.join("B")
        self._changed_before_the_mark()
        self.assertEqual(self.hub.holds("A"), a)


class Empty(LibraryCase):
    """A library of no known account with nothing in it: the account's, as a first sync."""

    def test_nothing_old_is_applied_and_everything_arrives(self):
        from prairie_apps.connect_collections import COLLECTIONS
        from prairie_apps.notes_layout_sync import NotesLayoutSync
        places = next(c for c in COLLECTIONS if c.name == "weather-places").path(self.env)
        city = {"uid": "Alpha", "name": "Alpha", "latitude": 1.0, "longitude": 2.0, "timezone": "UTC"}
        there = next(c for c in COLLECTIONS if c.name == "weather-places").path(self.other)
        there.parent.mkdir(parents=True); there.write_text(json.dumps([city]))
        self.join("B", self.other); page = self.write("Of B", "of B", self.other); self.sync(self.other)
        b = self.hub.holds("B"); self.assertEqual((len(b[0]), len(b[1])), (1, 1))
        etag = self.hub.accounts["B"].notes[page]["etag"]
        # State of a sign-in this account doesn't list, which had that very page and city, and then lost them.
        old = f"{base.HUB}|99999999-0000-4000-8000-000000000000"
        store = self.store()
        with store.connection:
            store.connection.execute("INSERT INTO metadata(key,value) VALUES('cloud-layout',?)", (json.dumps(
                {"root": {"kind": "root", "id": "root", "order": [f"note:{page}"]}}),))
            store.connection.execute("INSERT INTO kept_versions VALUES(?,'')", (f"{page}|{etag}",))
        sync._save_state({f"{old}|notes-delta": {"store": str(sync.notes_store_path(self.env)), "bootstrapped": True,
                                                 "notes": {page: {"etag": etag, "sent": "x"}}, "withheld": {page: "x"}},
                          f"{old}|collection|weather-places": {"revision": 1, "items": [["Alpha", city]], "path": str(places)}}, self.env)
        places.parent.mkdir(parents=True); places.write_text("[]")
        self.join("B"); self.sync(); self.sync()
        self.assertEqual((self.held(), self.held("weather-places")), ("", ""))
        self.assertEqual(self.hub.holds("B"), b)
        self.assertEqual((self.bodies(), len(json.loads(places.read_text()))), (["of B"], 1))
        self.assertIsNone(store.connection.execute("SELECT 1 FROM kept_versions").fetchone())
        self.assertFalse(any(key.startswith(old) for key in json.loads(sync.state_file(self.env).read_text())))

    def test_a_card_as_the_server_gives_it_back(self):
        """Seen with Evolution and Radicale: the parameter Evolution adds to a phone number loses its quotes there."""
        card = 'BEGIN:VCARD\r\nFN:One\r\nTEL;TYPE=CELL;X-EVOLUTION-E164=30555,"+49":+49 30 555\r\nREV:1\r\nEND:VCARD'
        same = lambda *change: library.contents(card) == library.contents(card.replace(*change))
        self.assertTrue(same('"+49"', "+49")); self.assertTrue(same(';X-EVOLUTION-E164=30555,"+49"', ""))
        self.assertTrue(same("TYPE=CELL", 'TYPE="CELL"'))
        for change in (("30 555\r", "30 556\r"), ("CELL", "HOME"), ("FN:One", 'FN:"One"')):
            self.assertFalse(same(*change), change)

    def test_what_is_not_certainly_empty_is_held(self):
        def held(prepare):
            self.setUp()
            sync._save_state({f"{base.HUB}|99999999-0000-4000-8000-000000000000|notes": {}}, self.env)
            prepare(); self.join("A"); self.sync(fails=True)
            return library._load(self.env)["held"].get("notes")
        path = lambda: sync.notes_store_path(self.env)
        def in_the_trash():
            store = self.store(); store.soft_delete_note(store.create_note(title="x").id)
        def unreadable():
            path().parent.mkdir(parents=True); path().write_bytes(b"not a database" * 99)
        def bare():
            path().parent.mkdir(parents=True); path().touch()
        def backup():
            path().parent.mkdir(parents=True); path().with_name(path().name + ".before-v70").touch()
        def link():
            path().parent.mkdir(parents=True); path().symlink_to("/nowhere/notes.sqlite3")
        def other_install():
            from prairie_apps.app_installs import NOTES, flatpak_data_home
            there = flatpak_data_home(NOTES, self.env) / path().relative_to(self.env["XDG_DATA_HOME"])
            there.parent.mkdir(parents=True); there.touch()
        for prepare in (backup, link, other_install, unreadable, bare, lambda: self.store().create_folder("x")):
            self.assertEqual(held(prepare), "owner-unknown")
        self.assertIsNone(held(self.store))
        self.assertIsNone(held(lambda: None), "never made")
        self.assertIsNone(held(in_the_trash), "deleted pages are never sent")


class Live(LibraryCase):
    def test_no_live_page_until_what_was_typed_under_b_is_set_aside(self):
        """Back on A the pass lifts the hold before the pages are compared. If that step fails (or just hasn't
        finished), page One still holds B's typing and opens live: it goes into A's document."""
        self.a_with_two(); self.switch("B"); self.sync(); self.edit(self.one, "typed by B"); self.switch("A")
        real = base.Account.get_json
        def get(account, url, **kw):
            if url.endswith("/api/hub/sync/notes"):
                raise sync.HubResponseError(502, "Bad Gateway")
            return real(account, url, **kw)
        with mock.patch.object(base.Account, "get_json", get):
            self.sync(fails=True)
        self.assertIn("typed by B", self.bodies())
        seen = [bool(self.held())]
        try:
            from luma_connect_sync import coedit_service
        except ImportError:
            pass
        else:
            from luma_connect_sync.hub import Registration
            me = sync.load_identity(self.env)
            now = Registration(me.device_id, me.token, me.hub, me.name)
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": self.env["XDG_DATA_HOME"]}), \
                    mock.patch.object(coedit_service, "load_registration", return_value=now):
                try:
                    coedit_service.check_library("org.projectluma.Notes", self.one, now, joining=True)
                    seen.append(False)
                except PermissionError:
                    seen.append(True)
        self.assertEqual(seen, [True] * len(seen), "[Notes' own check, luma-coeditd] refuse")


class Dav(ret.DavReturn):
    test_there_and_back = test_and_signing_in_to_the_same_account_once_more = test_replaced_without_signing_out = None

    def put_all(self, uid, text, minute=0):
        for kind in self.evo.personal:
            self.evo.put(kind, uid, text, minute)

    def start(self):
        self.put_all("one", "one of A"); self.put_all("two", "two of A"); self.join("A"); self.sync(fails=True); self.sync(fails=True)

    def test_same_person_signing_in_again_after_the_device_was_removed_on_the_hub(self):
        """Luma Connect signs in with --force. What another device deleted meanwhile is only in this one's cache."""
        self.start()
        self.evo.sources = {uid: dict(items) for uid, items in self.evo.sources.items()}   # refused: the cache stays
        for kind in self.evo.personal:
            del self.evo.server["A", kind]["two"]
        a = self.evo.all("A")
        self.join("A"); self.sync(fails=True); self.sync(fails=True)
        self.assertEqual(self.evo.all("A"), a)

    def test_the_record_lost_while_b_is_signed_in(self):
        self.start(); time.sleep(1.1); self.leave(); time.sleep(1.1); self.join("B"); self.sync(fails=True)
        (sync.connect_data_directory(self.env) / "libraries.json").unlink()
        self.sync(fails=True)
        self.assertEqual(self.evo.all("B"), {"VEVENT": {}, "VTODO": {}, "CARD": {}})

    def test_a_withheld_item_the_owner_edits_later(self):
        """As a page does, it should go up once its owner has changed it, or the person be told that it doesn't."""
        self.start(); self.switch("B"); self.sync(fails=True); self.put_all("one", "changed by B", 5); self.sync(fails=True)
        self.switch("A"); self.sync(fails=True)
        self.leave(); self.put_all("one", "A's own edit, signed out", 9); self.join("A"); self.sync(fails=True)
        self.assertEqual({k: v["one"][0] for k, v in self.evo.all("A").items()}, dict.fromkeys(self.evo.personal, "A's own edit, signed out"))

    def test_cut_off_between_copying_contacts_and_removing_the_address_book(self):
        """EDS refuses a card whose UID is there already: the copy fails on every later pass and A's book stays."""
        self.start()
        self.join("B")
        for uid, value in self.evo.server["A", "CARD"].items():
            self.evo.personal["CARD"][uid] = value      # the pass before copied them and was cut off there
        real = ret.Evolution.client
        def strict(evo, registry, uid, book):
            client = real(evo, registry, uid, book); add = client.add_contacts_sync
            def refuse(new, *rest):
                if any(card.uid in client.cards for card in new):
                    raise RuntimeError("Contact ID already exists")
                return add(new, *rest)
            client.add_contacts_sync = refuse
            return client
        with mock.patch("prairie_apps.connect_contacts._client", lambda *a: strict(self.evo, *a)):
            self.sync(fails=True); self.sync(fails=True)
        self.assertEqual([uid for uid in self.evo.sources if "contacts" in uid], [])

    def without(self, uid):
        for kind in self.evo.personal:
            del self.evo.server["A", kind][uid]

    def test_signed_out_and_in_again_by_the_one_person(self):
        """Deleted elsewhere meanwhile: not sent again. Never sent before the sign-out: it goes up as it always did."""
        self.start()
        for uid, items in self.evo.sources.items():       # the device's copy, which the server's doesn't follow
            self.evo.sources[uid] = dict(items)
            self.evo.sources[uid]["new"] = ("made offline", "20261213090700")
        self.leave()
        for kind in ("VEVENT", "VTODO"):
            del self.evo.server["A", kind]["two"]
        self.join("A"); self.sync(fails=True); self.sync(fails=True)
        for kind in ("VEVENT", "VTODO"):
            self.assertEqual((sorted(self.evo.server["A", kind]), sorted(self.evo.personal[kind])), (["new", "one"], ["two"]))
        self.evo.put("VEVENT", "two", "two of A", 30); self.sync(fails=True)
        self.assertNotIn("two", self.evo.server["A", "VEVENT"], "written again, not changed")
        self.evo.put("VEVENT", "two", "wanted again", 31); self.sync(fails=True)
        self.assertEqual((self.evo.server["A", "VEVENT"]["two"][0], self.evo.personal["VEVENT"]), ("wanted again", {}))

    def test_deleted_elsewhere_while_b_was_signed_in(self):
        self.start(); self.join("B"); self.sync(fails=True); self.without("two"); a = self.evo.all("A")
        self.join("A"); self.sync(fails=True); self.sync(fails=True)
        self.assertEqual(self.evo.all("A"), a)
        self.assertEqual({kind: list(items) for kind, items in self.evo.personal.items()}, dict.fromkeys(a, ["two"]))

    def test_a_withheld_item_edited_while_its_account_is_signed_in(self):
        self.start(); self.switch("B"); self.sync(fails=True); self.put_all("new", "made under B", 5); self.sync(fails=True)
        self.switch("A"); self.sync(fails=True); self.sync(fails=True)
        self.assertNotIn("new", self.evo.server["A", "VEVENT"])
        self.put_all("new", "A's own now", 9); self.put_all("local", "kept in Personal", 9); self.sync(fails=True)
        for kind in self.evo.personal:
            self.assertEqual((self.evo.server["A", kind]["new"][0], list(self.evo.personal[kind])), ("A's own now", ["local"]))

    def test_nothing_written_for_a_service_that_is_held(self):
        self.start(); self.switch("B"); self.sync(fails=True)
        scope = f"{base.HUB}|{sync.load_identity(self.env).device_id}"
        mine = {key[len(scope) + 1:] for key in json.loads(sync.state_file(self.env).read_text()) if key.startswith(scope)}
        self.assertLessEqual(mine, {"account-id", "returning", "revision-held", "pulled-at", "capabilities", "start"})


class CutOff(Dav):
    """The process ends before any one of its writes, on disk, in the address book and calendar service or at the
    Hub; the same command runs again. Both accounts hold what they hold without it."""
    ON = ("notes", "weather-places", "contacts", "calendar")

    def commands(self, forced):
        self.put_all("one", "one of A"); self.put_all("two", "two of A")
        self.one, self.two = self.write("One", "one of A"), self.write("Two", "two of A")
        def under_b():
            store = self.store()
            self.put_all("one", "changed by B", 5); self.put_all("new", "by B", 6)
            for items in self.evo.personal.values():
                items.pop("two", None)
            self.edit(self.one, "typed by B"); store.soft_delete_note(self.two); self.write("New", "by B")
        run = lambda: self.sync(fails=True)
        return [lambda: self.join("A"), run, run, None if forced else self.leave, lambda: self.join("B"), run, run, under_b, run,
                None if forced else self.leave, lambda: self.join("A"), run, run, run]

    def play(self, forced, at):
        self.doCleanups()       # of the run before: its stores would stay open
        self.setUp()
        left = [at]
        def counted(real, after=False):
            def write(*args, **kw):
                left[0] -= 1
                if left[0] == 0 and not after:
                    raise Died
                done = real(*args, **kw)
                if left[0] == 0:
                    raise Died
                return done
            return write
        changes = ["put_synced_note", "keep_other_copy", "drop_page_state", "set_mark"]
        client = ret.Evolution.client
        def book(evo, *args):
            found = client(evo, *args)
            for name in ("add_contacts_sync", "modify_contacts_sync", "remove_contacts_sync"):
                setattr(found, name, counted(getattr(found, name)))
            return found
        patches = [mock.patch("os.replace", counted(os.replace)), mock.patch("prairie_apps.connect_contacts._client", lambda *a: book(self.evo, *a)),
                   mock.patch.object(base.TwoAccounts, "post_json", counted(base.TwoAccounts.post_json, after=True)),
                   *(mock.patch.object(NotesStore, name, counted(getattr(NotesStore, name))) for name in changes)]
        from prairie_apps import calendar_backend
        patches += [mock.patch.object(calendar_backend, name, counted(getattr(calendar_backend, name)))
                    for name in ("import_ics", "create_calendar", "remove_calendar", "delete_event", "delete_task")]
        for command in self.commands(forced):
            if command is None:
                continue
            while True:
                try:
                    if command.__name__ == "under_b":
                        command()
                    else:
                        with ret.contextlib_stack(patches):
                            command()
                except Died:
                    continue
                except sync.ConnectError as error:
                    self.assertIn("not signed in", str(error))      # the sign-out had got that far
                break
        notes = self.hub.holds("A")[0]
        return left[0], (sorted(notes.values()), self.evo.all("A")), (self.hub.holds("B"), self.evo.all("B"))

    def test_before_every_write(self):
        for forced in (False, True):
            left, a, b = self.play(forced, 10 ** 6)
            writes = 10 ** 6 - left
            self.assertEqual([n[1] for n in a[0]], ["one of A", "two of A"])
            self.assertEqual({kind: sorted(v[0] for v in items.values()) for kind, items in a[1].items()},
                             dict.fromkeys(a[1], ["one of A", "two of A"]))
            self.assertEqual(b, (({}, {}), dict.fromkeys(a[1], {})))
            self.assertGreater(writes, 60)
            for at in range(1, writes + 1):
                with self.subTest(forced=forced, at=at):
                    _left, now_a, now_b = self.play(forced, at)
                    self.assertEqual((now_a, now_b), (a, b))
                    here = " ".join(self.bodies())
                    self.assertTrue("typed by B" in here and "by B" in here, here)
                    for kind, items in self.evo.personal.items():
                        self.assertEqual(sorted(v[0] for v in items.values()), ["by B", "changed by B"], kind)


if __name__ == "__main__":
    unittest.main()
