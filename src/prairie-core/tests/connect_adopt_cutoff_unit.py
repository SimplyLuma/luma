# SPDX-License-Identifier: Apache-2.0
"""What the random merges (connect_adopt_random_unit.py) found, each on its own. Made-up data."""
import unittest
from unittest import mock

import connect_adopt_unit as au
import connect_library_unit as base
from prairie_apps import connect_adopt as adopt, connect_library as library, connect_sync as sync
from prairie_apps.notes_backend import NotesStore


class Found(au.Adopt):
    locals().update({name: None for name in dir(au.Adopt) if name.startswith("test_")})

    def both(self):
        return [n["body"] for n in self.hub.accounts["A"].notes.values() if not n.get("deleted")] + [n.body for n in self.store().list_notes()]

    def test_signed_out_before_the_notes_were_merged(self):
        self.prepare(); self.assertTrue(self.say())
        real = base.TwoAccounts.get_json
        def get(hub, url, **kw):        # the list of notes fails once, the other services go through
            if url.endswith("/sync/notes"): raise sync.ConnectError("refused")
            return real(hub, url, **kw)
        with mock.patch.object(base.TwoAccounts, "get_json", get): self.sync()
        self.leave(); self.join("A")
        for _ in range(3): self.sync()
        if self.ask()[1]: self.say()
        for _ in range(3): self.sync()
        self.assertIn("other text", self.both()); self.assertIn("differs text", self.both())

    def test_typed_while_the_page_is_taken(self):
        self.prepare(); self.assertTrue(self.say()); real, left = NotesStore.drop_page_state, [1]
        def drop(store, page):
            if page == self.ids["differs"] and left:
                left.clear(); self.edit(page, "differs text, and more")
            return real(store, page)
        with mock.patch.object(NotesStore, "drop_page_state", drop): self.sync()
        for _ in range(3): self.sync()
        for text in ("other text", "differs text, and more"): self.assertIn(text, [b for b in self.both()])
        self.assertIn("differs", [n["title"] for n in self.hub.accounts["A"].notes.values() if n["body"] == "other text"])

    def test_typed_while_the_page_is_taken_and_then_cut_off(self):
        self.prepare(); self.assertTrue(self.say()); real, left = NotesStore.drop_page_state, [1]
        def drop(store, page):
            if page == self.ids["differs"] and left:
                left.clear(); self.edit(page, "differs text, and more")
            return real(store, page)
        def post(hub, url, payload, **kw):
            raise au.Died
        with mock.patch.object(NotesStore, "drop_page_state", drop), mock.patch.object(base.TwoAccounts, "post_json", post):
            with self.assertRaises(au.Died): self.sync()
        for _ in range(3): self.sync()
        for text in ("other text", "differs text, and more"): self.assertIn(text, [b for b in self.both()])

    def test_the_same_places_in_another_order(self):
        self.prepare()
        self.put_places(self.env, au.place("There"), au.place("Same")); self.assertTrue(self.say())
        for _ in range(3): self.sync()
        self.assertEqual(self.held("weather-places"), "")

    def test_places_never_opened_here_still_arrive(self):
        """One person, signed out when the update came, who never opened Weather here (no file)."""
        self.write("One", "one"); self.join("A"); self.put_places(self.other, au.place("There")); self.sync()
        self.join("A", self.other); self.sync(self.other)
        self.leave(); self.signed_out_at_the_update(); self.join("A")
        for _ in range(3): self.sync()
        row = next(s for s in sync.status(environment=self.env, http=self.hub)["services"] if s["id"] == "weather-places")
        self.assertTrue(au.WEATHER.path(self.env).exists() or row.get("local_count") != 0, row)

    def merging(self):
        """A merge into A that was cut off with the notes not done."""
        self.prepare(); self.assertTrue(self.say())
        real = base.TwoAccounts.get_json
        def get(hub, url, **kw):
            if url.endswith("/sync/notes"): raise sync.ConnectError("refused")
            return real(hub, url, **kw)
        with mock.patch.object(base.TwoAccounts, "get_json", get): self.sync()
        self.assertEqual(self.held("notes"), library.sentence("notes", library.CHECKING, self.env))

    def test_another_account_in_the_middle_of_a_merge(self):
        self.merging(); a, here = self.hub.holds("A"), sorted(self.bodies())
        self.switch("B"); b = self.hub.holds("B")
        for _ in range(3): self.sync()
        self.assertEqual((self.hub.holds("A"), self.hub.holds("B"), sorted(self.bodies())), (a, b, here))
        self.assertEqual(library.held_row("notes", self.env)["held_reason"], library.OTHER, "half of it is A's")
        self.assertFalse("notes" in self.ask()[1])
        self.write("B", "written under B"); self.sync()
        self.switch("A"); self.sync()
        self.assertEqual(self.hub.holds("A")[0], a[0], "asked again: something was written under another account")
        self.assertTrue(self.say())
        for _ in range(3): self.sync()
        self.assertEqual(self.held("notes"), "")
        for text in ("other text", "differs text", "written under B"): self.assertIn(text, self.both())
        self.assertEqual(self.hub.holds("B"), b)

    def test_more_services_than_the_question_named(self):
        """Turned on while the question was open: the answer is refused, nothing moves, and the next question names them all."""
        from prairie_apps import connect_services as services
        self.prepare(); folder = sync.connect_data_directory(self.env)
        on = services.enabled_services(folder)
        services.save_enabled(folder, {**on, "contacts": False}, self.env); self.sync()
        asked, few = self.ask(); self.assertNotIn("contacts", few)
        services.save_enabled(folder, on, self.env); self.sync(); a = self.hub.holds("A")
        self.assertFalse(adopt.answer("adopt", **asked, services=few, environment=self.env, http=self.hub)); self.sync()
        self.assertEqual(self.hub.holds("A"), a); self.assertEqual(self.ask()[1], few | {"contacts"})
        # Turned on while the others are being merged: asked for on its own.
        services.save_enabled(folder, {**on, "contacts": False}, self.env); self.sync(); self.assertTrue(self.say())
        services.save_enabled(folder, on, self.env)
        for _ in range(2): self.sync()
        self.assertEqual(self.ask()[1], {"contacts"}); self.assertTrue(self.say())
        for _ in range(2): self.sync()
        self.assertEqual([self.held(name) for name in self.ON], [""] * len(self.ON))

    def test_a_sent_page_edited_before_the_pass_was_saved(self):
        """The account has this device as the page's last writer: still not seen here, the pass that sent it was cut off."""
        self.prepare(); self.assertTrue(self.say())
        for note in self.hub.accounts["A"].notes.values(): note["device"] = sync.load_identity(self.env).device_id
        for _ in range(2): self.sync()
        for text in ("other text", "differs text"): self.assertIn(text, [n["body"] for n in self.hub.accounts["A"].notes.values()])


if __name__ == "__main__":
    unittest.main()
