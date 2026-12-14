#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Pages cleared from Recently Deleted, in both syncs: a deletion still owed goes up, a page brought back or written
in elsewhere comes back whole, Delete Now reaches the other devices and nothing else there. All content is made up."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from connect_notes_deletions_unit import Case, Hub
from prairie_apps import notes_clearing
from prairie_apps.connect_sync import ConnectError
from prairie_apps.notes_backend import NotesStore
from prairie_apps.notes_sync_metadata import digest


class ClearingHub(Hub):
    """With ``cleared`` as the Hub answers it (hub: 2026-12-13-notes-30-days)."""
    def __init__(self, *, clears: bool = True, **options) -> None:
        super().__init__(refuses=True, **options)
        self.clears, self.refusals = clears, []

    def get_json(self, url: str, *, token: str = "", timeout=None) -> dict:
        reply = super().get_json(url, token=token, timeout=timeout)
        if url.endswith("/capabilities") and self.clears:
            reply["notes_cleared"] = 1
        if "/sync/notes?since=" in url:
            since = int(url.rsplit("=", 1)[1])
            items = [item for item in reply["items"] if not self.rows[item["id"]].get("cleared")]
            reply["items"] = items + [{"id": row["id"], "deleted": True, "rev": row["rev"], "cleared": True}
                                      for row in self.rows.values() if row.get("cleared", 0) > since]
        return reply

    def post_json(self, url: str, payload: dict, *, token: str = "") -> dict:
        asked = payload.get("cleared")
        assert asked is None or self.clears
        before = {note_id: row["rev"] for note_id, row in self.rows.items() if row.get("cleared")}
        reply = super().post_json(url, {key: value for key, value in payload.items() if key != "cleared"}, token=token)
        for note_id, rev in before.items():
            if self.rows[note_id]["rev"] != rev:
                self.rows[note_id].pop("cleared", None)
        if asked is None:
            return reply
        self.sent[-1] = payload
        done, refused, after = [], [], self.revision + 1
        for entry in asked:
            row = self.rows.get(entry["id"])
            if not isinstance(entry.get("etag"), str) or not entry["etag"]:
                refused.append({"id": entry["id"], "reason": "malformed"})
                continue
            reason = ("unknown" if row is None else "live" if not row["deleted"] else
                      "changed" if row["rev"] != entry["rev"] and not row.get("cleared") else
                      "other_text" if not row.get("cleared") and (row["etag"] != entry["etag"] or row["meta"] is not None
                                                                  and entry.get("meta_etag") not in forms(row["meta"])) else "")
            if reason:
                refused.append({"id": entry["id"], "reason": reason})
                continue
            if not row.get("cleared"):
                row.update(cleared=after, title="", body="", attachments=[], etag="", meta=None)
                self.revision = after
            done.append({"id": entry["id"], "rev": row["rev"]})
        self.refusals += [entry["reason"] for entry in refused]
        return {**reply, "revision": self.revision, "cleared": done, "not_cleared": refused}


def forms(meta) -> tuple[str, str]:
    """The two names the Hub takes for a page's details: the devices' digest, and its own ``meta_etag``, which is another."""
    return digest(meta), digest({"hub": meta})


def clear(store: NotesStore, *ids: str, everywhere: bool = False) -> None:
    stamps = store.deleted_stamps()
    assert set(store.clear_deleted({i: stamps[i] for i in ids}, by_person=everywhere)) == set(ids)


class SystemSync(Case):
    """Two devices with the system's sync."""
    clears = True
    #: Something the page's text and its etag say nothing of.
    strokes = {"start": 0, "end": 0, "style": "ink", "id": "layer", "src": "a" * 64 + ".ink"}

    def setUp(self) -> None:
        patch = mock.patch.object(notes_clearing, "CLEARING", True)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.hub.__class__, self.hub.clears, self.hub.refusals = ClearingHub, self.clears, []
        self.hub.refuses = True
        self.stores = {"a": self.a.store, "b": self.b.store}
        for store in self.stores.values():
            (store.path.parent / "attachments").mkdir(exist_ok=True)
            (store.path.parent / "attachments" / self.strokes.get("src", "none")).write_bytes(b"made-up handwriting")

    def go(self, names: str) -> None:
        for name in names:
            {"a": self.a, "b": self.b}[name].sync()

    def here(self, name: str) -> dict[str, str]:
        return {note.id: note.body for note in self.stores[name].list_notes()}

    def bin(self, name: str) -> dict[str, str]:
        return {note.id: note.body for note in self.stores[name].list_notes(deleted=True)}

    def pages(self, count: int = 3) -> list[str]:
        ids = [self.stores["a"].create_note(title=f"Page {n}", body=f"text {n}").id for n in range(count)]
        self.go("abab")
        self.assertEqual(self.here("b").keys(), set(ids))
        return ids

    def edit(self, name: str, note_id: str, body: str, runs=()) -> None:
        self.stores[name].update_note(note_id, title=self.stores[name].get_note(note_id).title, body=body, runs=runs)

    def quiet(self) -> None:
        """Nothing more is sent, and no page is empty anywhere."""
        self.go("abab")
        sent = len(self.hub.sent)
        self.go("abab")
        self.assertEqual(len(self.hub.sent), sent)
        for name in "ab":
            self.assertTrue(all({**self.here(name), **self.bin(name)}.values()))
        self.assertTrue(all(row["body"] for row in self.hub.rows.values() if not row["deleted"]))

    def wishes(self) -> list[dict]:
        return [entry for payload in self.hub.sent for entry in payload.get("cleared", ())]

    @unittest.skipIf(os.geteuid() == 0, "as root SQLite sets the journal's owner at every open")
    def test_passes_with_nothing_to_do_write_nothing(self) -> None:
        """A day of them, with nothing in Recently Deleted: any write beside the library starts the next pass."""
        self.pages()
        self.go("aa")
        folder, now = self.stores["a"].path.parent, [1000.0]
        files = lambda: {path.name: (path.stat().st_size, path.stat().st_ctime_ns) for path in (folder, *folder.iterdir())
                         if not path.name.endswith("-shm")}
        before = files()
        with mock.patch.object(notes_clearing, "clock_now", lambda: notes_clearing.Clock("boot", now[0], 1.8e9 + now[0])):
            for _ in range(48):
                now[0] += 1800
                self.go("a")
        self.assertEqual(files(), before)

    def test_a_deletion_still_owed_goes_up_without_the_page(self) -> None:
        page, *rest = self.pages()
        self.stores["a"].soft_delete_note(page)
        clear(self.stores["a"], page)
        self.go("ab")
        self.assertEqual((self.hub.live(), set(self.here("b"))), (set(rest), set(rest)))
        self.assertEqual(self.bin("b"), {page: "text 0"}, "its own 30 days there")
        self.quiet()
        self.assertEqual((self.bin("a"), self.wishes()), ({}, []))
        left = self.stores["a"].connection.execute("SELECT key FROM metadata WHERE key=?", ("sync-version:" + page,)).fetchall()
        self.assertEqual(left, [])

    def test_changed_there_after_a_deletion_still_owed(self) -> None:
        written, ticked, other = self.pages()
        for page in (written, ticked):
            self.stores["a"].soft_delete_note(page)
        clear(self.stores["a"], written, ticked, everywhere=True)
        self.edit("b", written, "more text")
        self.edit("b", ticked, "text 1", ({"start": 0, "end": 4, "style": "bold"},))
        self.go("ba")
        self.assertEqual(self.here("a"), {written: "more text", ticked: "text 1", other: "text 2"})
        self.assertEqual([run["style"] for run in self.stores["a"].get_note(ticked).runs], ["bold"])
        self.quiet()
        self.assertEqual((self.here("a"), self.wishes()), (self.here("b"), []))

    def test_brought_back_there_after_the_deletion(self) -> None:
        page, *_ = self.pages()
        self.stores["a"].soft_delete_note(page)
        self.go("ab")
        clear(self.stores["a"], page)
        self.stores["b"].restore_note(page)
        self.go("ba")
        self.assertEqual(self.here("a")[page], "text 0")
        self.assertEqual(self.stores["a"].cleared_pages(), {})
        self.quiet()
        self.stores["a"].soft_delete_note(page)
        clear(self.stores["a"], page)
        self.go("ab")
        self.assertNotIn(page, self.hub.live())
        self.quiet()

    def test_delete_now_reaches_the_other_device_once(self) -> None:
        owed, sent, *_ = self.pages()
        self.stores["a"].soft_delete_note(sent)
        self.go("ab")
        self.stores["a"].soft_delete_note(owed)
        clear(self.stores["a"], owed, sent, everywhere=True)
        self.go("a")
        self.assertEqual({entry["id"] for entry in self.wishes()}, {owed, sent}, "in the pass that sent the deletion")
        self.go("b")
        self.assertEqual((self.bin("b"), len(self.here("b"))), ({}, 1))
        self.quiet()
        self.assertEqual(len(self.wishes()), 2)

    def test_deleted_by_the_one_and_cleared_by_the_other(self) -> None:
        page, *_ = self.pages()
        self.stores["a"].soft_delete_note(page)
        self.go("ab")
        clear(self.stores["b"], page, everywhere=True)
        self.go("ba")
        self.assertEqual((self.bin("a"), self.bin("b")), ({}, {}))
        self.quiet()

    def test_a_page_brought_back_there_is_never_cleared(self) -> None:
        page, *_ = self.pages()
        self.stores["a"].soft_delete_note(page)
        self.go("ab")
        self.stores["b"].restore_note(page)             # not synced yet when Delete Now is passed on
        clear(self.stores["a"], page, everywhere=True)
        self.go("ab")
        self.assertEqual(self.here("b")[page], "text 0")
        self.go("a")
        self.assertEqual(self.here("a")[page], "text 0")
        self.quiet()

    def test_deleted_again_there_keeps_its_own_days(self) -> None:
        page, *_ = self.pages()
        self.stores["a"].soft_delete_note(page)
        self.go("ab")
        self.stores["b"].restore_note(page)
        self.edit("b", page, "another text")
        self.stores["b"].soft_delete_note(page)
        clear(self.stores["a"], page, everywhere=True)
        self.go("ab")
        self.assertEqual(self.bin("b"), {page: "another text"})
        self.quiet()

    def test_what_was_never_sent_from_there_is_kept(self) -> None:
        text, ticks, _ = self.pages()
        self.edit("b", text, "text 0 and more")
        self.edit("b", ticks, "text 1", ({"start": 0, "end": 4, "style": "bold"},))
        for page in (text, ticks):
            self.stores["a"].soft_delete_note(page)
        clear(self.stores["a"], text, ticks, everywhere=True)
        self.go("ab")
        self.assertEqual(self.bin("b"), {text: "text 0 and more", ticks: "text 1"})
        self.quiet()
        self.assertEqual(self.bin("b"), {text: "text 0 and more", ticks: "text 1"})

    def test_text_of_another_device_that_never_came_here_stays_there(self) -> None:
        page, *_ = self.pages()
        self.edit("b", page, "written there")
        self.go("b")
        self.stores["b"].soft_delete_note(page)
        self.go("ba")
        self.assertEqual(self.bin("a"), {page: "text 0"})
        clear(self.stores["a"], page, everywhere=True)
        self.go("ab")
        self.assertEqual(self.hub.refusals, ["other_text"])
        self.assertEqual((self.bin("a"), self.bin("b"), self.hub.rows[page]["body"]),
                         ({}, {page: "written there"}, "written there"))
        self.quiet()
        self.assertEqual(len(self.wishes()), 1, "not asked again")
        self.stores["b"].restore_note(page)
        self.go("ba")
        self.assertEqual(self.here("a")[page], "written there")
        self.quiet()

    def test_a_deleted_folder_and_its_pages(self) -> None:
        """Deleting a folder takes its pages out of it: they are still the pages the account had."""
        store = self.stores["a"]
        folder = store.create_folder("Plans")
        inside = store.create_note(title="Inside", body="in the folder", folder_id=folder.id).id
        above, below = (store.create_note(title=name, body=name).id for name in ("Above", "Below"))
        with store.connection:
            store.connection.execute("INSERT INTO note_hierarchy VALUES(?,?)", (below, above))
        self.go("ababab")
        self.assertEqual((self.stores["b"].get_note(inside).folder_id, self.stores["b"].parent_of(below)), (folder.id, above))
        store.trash_folder(folder.id)
        store.soft_delete_note(below)
        self.go("abab")
        self.assertEqual(set(self.bin("b")), {inside, below})
        for here, there in ("ab", "ba"):
            with self.subTest(cleared_on=here):
                page = inside if here == "a" else below
                clear(self.stores[here], page, everywhere=True)
                self.go("abab")
                self.assertNotIn(page, self.bin(there))
        self.quiet()

    def test_formatting_never_sent_is_kept_where_it_is(self) -> None:
        """Deleted here with formatting the account never had; another device's Delete Now does not take that."""
        sent, met, back = self.pages()
        bold = ({"start": 0, "end": 4, "style": "bold"},)
        self.stores["b"].soft_delete_note(met)
        self.stores["b"].soft_delete_note(back)
        self.go("b")
        self.edit("a", met, "text 1", bold)
        for page in (sent, back):
            self.edit("a", page, self.stores["a"].get_note(page).body, bold)
        self.stores["a"].soft_delete_note(sent)
        self.stores["a"].soft_delete_note(met)
        self.go("ab")
        self.assertEqual((len(self.bin("a")), len(self.bin("b"))), (3, 3))
        clear(self.stores["b"], sent, met, back, everywhere=True)
        self.go("bab")
        self.assertEqual(self.bin("a"), {sent: "text 0", met: "text 1", back: "text 2"})
        self.quiet()

    def test_strokes_of_another_device_that_never_came_here_stay_there(self) -> None:
        followed, owed, _ = self.pages()
        for page in (followed, owed):
            self.edit("b", page, self.stores["b"].get_note(page).body, (self.strokes,))
        self.stores["a"].soft_delete_note(owed)
        clear(self.stores["a"], owed, everywhere=True)      # nobody knows of the deletion yet
        self.go("b")
        self.stores["b"].soft_delete_note(followed)
        self.go("ba")
        self.assertEqual([run["style"] for run in self.stores["a"].get_note(owed).runs], [self.strokes["style"]],
                         "written in there before the deletion got there: the page is back, whole")
        clear(self.stores["a"], followed, everywhere=True)
        self.go("ab")
        self.assertEqual((self.hub.refusals, self.bin("a"), self.bin("b")), (["other_text"], {}, {followed: "text 0"}))
        self.assertEqual([run["style"] for run in self.stores["b"].get_note(followed).runs], [self.strokes["style"]])
        self.quiet()
        self.assertEqual(len(self.wishes()), 1)

    def test_deleted_on_both_where_one_has_strokes_the_other_never_saw(self) -> None:
        page, *_ = self.pages()
        self.edit("b", page, "text 0", (self.strokes,))
        self.go("b")
        self.stores["a"].soft_delete_note(page)             # its deletion goes up: the text is the one deleted here
        self.stores["b"].soft_delete_note(page)
        self.go("ab")
        self.assertEqual(self.hub.live() & {page}, set())
        clear(self.stores["a"], page, everywhere=True)
        self.go("ab")
        self.assertEqual((self.hub.refusals, self.bin("b")), (["other_text"], {page: "text 0"}))
        self.quiet()

    def test_a_page_taken_without_its_details(self) -> None:
        """What the record says of the details then is the host's, not what came here."""
        page, *_ = self.pages()
        key = "sync-version:" if type(self) is SystemSync else "cloud-ack:"
        with self.stores["a"].connection as connection:
            connection.execute("UPDATE metadata SET value=json_set(value,'$.lossy',json('true')) WHERE key=?", (key + page,))
        for record in self.a.state.values():
            if isinstance(record, dict) and page in record.get("notes", ()):
                record["notes"][page]["lossy"] = True
        self.stores["a"].soft_delete_note(page)
        clear(self.stores["a"], page, everywhere=True)
        self.go("ab")
        self.assertEqual((self.hub.refusals, self.bin("b")), (["other_text"], {page: "text 0"}))
        self.assertNotIn("meta_etag", self.wishes()[0])
        self.quiet()

    def test_changes_made_here_and_never_sent_go_along(self) -> None:
        mine, theirs, _ = self.pages()
        for page in (mine, theirs):
            self.edit("a", page, "never sent")
        self.stores["a"].soft_delete_note(mine)
        self.stores["b"].soft_delete_note(theirs)
        self.go("ba")
        self.assertEqual(set(self.bin("a")), {mine, theirs})
        clear(self.stores["a"], mine, theirs, everywhere=True)
        self.go("ab")
        self.assertEqual((self.hub.refusals, self.bin("a"), self.bin("b")), ([], {}, {}))
        self.quiet()

    def test_a_deletion_followed_by_an_earlier_version_of_the_app(self) -> None:
        same, other, _ = self.pages()
        self.edit("b", other, "written there")
        self.go("b")
        for page in (same, other):
            self.stores["b"].soft_delete_note(page)
        self.go("ba")
        for page in (same, other):
            memory = self.stores["a"].account_deletion(page)
            del memory["synced"]
            self.stores["a"].remember_account_deletions({page: memory})
        clear(self.stores["a"], same, other, everywhere=True)
        self.go("ab")
        self.assertEqual((self.hub.refusals, self.bin("b")), (["other_text"], {other: "written there"}))
        self.quiet()

    def test_a_device_that_was_off_for_both(self) -> None:
        page, *_ = self.pages()
        self.stores["a"].soft_delete_note(page)
        self.go("a")
        clear(self.stores["a"], page, everywhere=True)
        self.go("a")
        self.stores["a"].create_note(title="Later", body="later")
        self.go("ab")
        self.assertEqual((self.bin("b"), page in self.here("b")), ({}, False))
        self.quiet()

    def test_the_answer_to_delete_now_is_lost(self) -> None:
        page, *_ = self.pages()
        self.stores["a"].soft_delete_note(page)
        self.go("ab")
        clear(self.stores["a"], page, everywhere=True)
        post = self.hub.post_json

        def lost(url, payload, **kind):
            reply = post(url, payload, **kind)
            if payload.get("cleared"):
                raise ConnectError("the answer was lost")
            return reply
        with mock.patch.object(type(self.hub), "post_json", lambda _hub, *args, **kind: lost(*args, **kind)):
            with self.assertRaises(ConnectError):
                self.go("a")
        self.go("ab")
        self.assertEqual(self.bin("b"), {})
        self.quiet()

    def told(self, *ids) -> bool:
        stamps = self.stores["a"].deleted_stamps()
        with mock.patch.object(notes_clearing, "_offered_now", lambda _store: True):
            return notes_clearing.reaches_every_device(self.stores["a"], {i: stamps[i] for i in ids})

    def test_the_question_goes_by_every_page(self) -> None:
        older, new, *_ = self.pages()
        a = self.stores["a"]
        a.soft_delete_note(older)
        self.go("ab")
        self.assertTrue(self.told(older))
        a.soft_delete_note(new)
        self.assertTrue(self.told(older, new), "the second is not sent yet")
        a.remember_account_deletions({older: {key: value for key, value in a.account_deletion(older).items()
                                              if not key.startswith("synced")}})      # deleted before the update
        self.assertEqual((self.told(new), self.told(older), self.told(older, new)), (True, False, False))
        here = a.create_note(title="Only here", body="never sent")
        a.soft_delete_note(here.id)
        self.assertFalse(self.told(here.id))

    def test_a_refused_request_does_not_stop_the_others(self) -> None:
        from prairie_apps import connect_notes_clearing
        from prairie_apps.connect_sync import HubResponseError
        ids, post, sizes = self.pages(7), type(self.hub).post_json, []
        for page in ids:
            self.stores["a"].soft_delete_note(page)
        self.go("ab")
        clear(self.stores["a"], *ids, everywhere=True)

        def refuses(hub, url, body, **kind):
            if body.get("cleared"):
                sizes.append(len(body["cleared"]))
                if len(sizes) == 1:
                    raise HubResponseError(413, "Too large")
            return post(hub, url, body, **kind)
        with mock.patch.object(connect_notes_clearing, "MOST", 3), mock.patch.object(type(self.hub), "post_json", refuses):
            self.go("a")
            self.assertEqual((sizes, len(self.wishes())), ([3, 3, 1], 4))
            self.go("a")
        self.assertEqual((sizes[3:], len(self.wishes())), ([3], 7))
        self.go("b")
        self.assertEqual(self.bin("b"), {})

    def test_more_than_one_answer_holds(self) -> None:
        from prairie_apps import connect_notes_clearing
        get = type(self.hub).get_json

        def short(hub, url, **kind):
            reply = get(hub, url, **kind)
            return {**reply, "complete": False, "items": []} if "since=" in url and len(reply["items"]) > 5 else reply
        ids = self.pages(9)
        for page in ids[:8]:
            self.stores["a"].soft_delete_note(page)
        self.go("ab")
        clear(self.stores["a"], *ids[:8], everywhere=True)
        with mock.patch.object(connect_notes_clearing, "MOST", 4), mock.patch.object(type(self.hub), "get_json", short):
            self.go("ab")
            self.assertEqual(len(self.bin("b")), 4, "the newest the host names; the others have their 30 days")
        self.stores["a"].soft_delete_note(ids[8])
        self.go("ab")
        clear(self.stores["a"], ids[8], everywhere=True)
        self.go("ab")
        self.assertEqual(len(self.bin("b")), 4, "the next one goes as ever")

    def test_a_host_without_it_hears_nothing(self) -> None:
        self.hub.clears = False
        page, *_ = self.pages()
        self.assertFalse(notes_clearing.reaches_every_device(self.stores["a"], self.stores["a"].deleted_stamps()))
        self.stores["a"].soft_delete_note(page)
        clear(self.stores["a"], page, everywhere=True)
        self.quiet()
        self.assertEqual((self.wishes(), self.bin("b")), ([], {page: "text 0"}))


    def test_the_thirty_days_end_while_notes_is_not_opened(self) -> None:
        if isinstance(self, StandaloneApp):
            self.skipTest("it syncs only while its window is open, which looks by itself")
        page, *_ = self.pages()
        self.stores["a"].soft_delete_note(page)
        clock = notes_clearing.Clock("boot", 60.0, None)
        with mock.patch.object(notes_clearing, "clock_now", lambda: clock):
            for day in range(31):
                clock = notes_clearing.Clock("boot", 60.0 + day * notes_clearing.DAY, None)
                self.go("a")
                self.assertEqual(page in self.bin("a"), day < 30, day)

    def test_the_question_says_so_only_where_it_is_so(self) -> None:
        self.pages(1)
        identity = mock.Mock(hub=self.a.address, device_id="a")
        on, held = {"notes": True}, {"held": ""}
        with mock.patch("prairie_apps.connect_sync.load_identity", lambda: identity), \
                mock.patch("prairie_apps.connect_services.enabled_services", lambda _directory: on), \
                mock.patch("prairie_apps.connect_library.held_row", lambda _service: held):
            says = lambda: notes_clearing.reaches_every_device(self.stores["a"], self.stores["a"].deleted_stamps())
            self.assertTrue(says())
            on["notes"] = False
            self.assertFalse(says(), "Notes is not synced")
            on["notes"], held["held"] = True, "another account"
            self.assertFalse(says())
            held["held"], identity.device_id = "", "another sign-in"
            self.assertFalse(says())
            identity = None
            self.assertFalse(says(), "signed out")


class StandaloneApp(SystemSync):
    """The same, with the standalone app's own sync."""
    strokes = {"start": 0, "end": 4, "style": "bold"}       # ink needs its file there: notes_library_sync_unit

    def setUp(self) -> None:
        super().setUp()
        from notes_library_sync_unit import DeletionTests
        case = DeletionTests()
        case.meta_etag = lambda meta: forms(meta)[1]
        case.setUp()
        self.addCleanup(case.tearDown)
        case.hub, self.stores = self.hub, case.stores
        answer, self.run_sync = case.answer, case.syncs

        def with_clears(path, payload=None):
            reply = answer(path, payload)
            return {**reply, "notes_cleared": 1} if path.endswith("/capabilities") and self.hub.clears else reply
        case.server.close()
        from connect_notes_deletions_unit import HttpHub
        from prairie_apps.notes_account import NotesHubClient, NotesSession
        from prairie_apps.notes_library_sync import NotesLibrarySync
        case.server = HttpHub(with_clears, with_clears)
        for name, number in (("a", 1), ("b", 2)):
            client = NotesHubClient(case.server.address)
            case.syncs[name] = NotesLibrarySync(NotesSession(
                f"00000000-0000-0000-0000-00000000000{number}", "synthetic-notes-token", "a" * 64, "Notes fixture",
                client.origin), client, case.stores[name].path.parent)

    def go(self, names: str) -> None:
        for name in names:
            self.run_sync[name].run()

    def test_the_question_says_so_only_where_it_is_so(self) -> None:
        self.pages(1)
        self.assertTrue(notes_clearing.reaches_every_device(self.stores["a"], self.stores["a"].deleted_stamps()))
        self.hub.clears = False
        self.go("a")
        self.assertFalse(notes_clearing.reaches_every_device(self.stores["a"], self.stores["a"].deleted_stamps()))


if __name__ == "__main__":
    unittest.main()
