# SPDX-License-Identifier: Apache-2.0
"""The notification about things that stop syncing because of whose they are (connect_notice.py)."""
import importlib.util
import itertools
import json
from pathlib import Path
import unittest
from unittest import mock

from connect_library_unit import LibraryCase
from prairie_apps import connect_library as library, connect_notice as notice, connect_services as services, connect_sync as sync

OTHER = ("Notes are paused", "They belong to another Luma account, so they stay on this computer and don’t sync.")
UNKNOWN = ("Notes are paused", "Luma can’t tell which account they belong to.")
VIEW = Path(__file__).parents[2] / "luma-continuity/luma_continuity/connect_view.py"


class NoticeTests(LibraryCase):
    ON = ("notes",)

    def setUp(self):
        super().setUp()
        self.shown, self.taken = [], True
        patch = mock.patch.object(notice, "show", lambda *said: self.shown.append(said) or self.taken)
        patch.start()
        self.addCleanup(patch.stop)

    def to_b(self):
        self.a_with_two()
        self.assertEqual(self.shown, [], "its own account: nothing to say")
        self.switch("B")

    def test_once_per_account_also_after_signing_out_and_in(self):
        self.to_b()
        self.sync(), self.sync()
        self.assertEqual(self.shown, [OTHER])
        self.switch("B")
        self.sync()
        self.switch("A")
        self.sync()
        self.switch("B")
        self.sync()
        self.assertEqual(self.shown, [OTHER])

    def test_a_service_joining_later_says_nothing_more(self):
        self.to_b()
        self.sync()
        services.save_enabled(sync.connect_data_directory(self.env), {
            s: s in ("notes", "weather-places", "photos") for s in services.SERVICE_IDS}, self.env)
        self.sync(fails=True)
        self.assertEqual(self.shown, [OTHER])

    def test_one_nobody_took_is_tried_again(self):
        self.to_b()
        self.taken = False
        self.sync(), self.sync()
        self.assertEqual(len(self.shown), 2)
        self.taken = True
        self.sync(), self.sync()
        self.assertEqual(len(self.shown), 3)

    def test_owner_not_known_is_another_reason(self):
        self.to_b()
        self.sync()
        path = sync.connect_data_directory(self.env) / "libraries.json"
        value = json.loads(path.read_text())
        value["libraries"]["notes"]["account"] = ""
        value["signed_in"]["first"] = False
        path.write_text(json.dumps(value))
        state = sync._load_state(self.env)
        for key in [key for key in state if key.endswith(("|notes", "|notes-delta"))]:
            state.pop(key)
        sync._save_state(state, self.env)
        self.sync(), self.sync()
        self.assertEqual(self.shown, [OTHER, UNKNOWN])

    def test_being_checked_shows_a_row_and_no_notification(self):
        self.to_b()
        with mock.patch.object(library.Libraries, "gate",
                               lambda libraries, enabled: enabled.update(notes=False) or {"notes": "checking"}):
            self.sync()
        self.assertEqual(self.shown, [])

    def test_no_account_known_yet_says_nothing(self):
        self.to_b()
        self.hub.nameless = True
        self.sync(fails=True)
        self.assertEqual(self.shown, [])

    @unittest.skipUnless(VIEW.exists(), "Luma Connect's source is not here")
    def test_it_names_what_the_rows_name(self):
        spec = importlib.util.spec_from_file_location("connect_view_fixture", VIEW)
        view = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(view)
        self.assertEqual({kind: view.KINDS[kind] for kind in notice.KINDS}, notice.KINDS)
        for reason in ("owner-unknown", "other-account"):
            for kinds, count in ((("notes",), 1), (("notes",), 7), (("notes", "calendar", "photos"), 2), (("notes",), 0)):
                rows = [{"id": kind, "held_reason": reason, "local_count": count} for kind in kinds]
                said = notice.words(rows, reason, "tablet")
                shown = view.held_rows(rows, "this tablet")
                self.assertEqual(len(shown), 1 if said else 0)
                if said and reason == "owner-unknown":
                    self.assertEqual((shown[0]["title"], shown[0]["detail"]), said)
                elif said:
                    self.assertIn(shown[0]["title"].split()[1].rstrip(","), said[0].lower())


class WordsTests(unittest.TestCase):
    def said(self, *kinds, reason="other-account", count=3, device="computer"):
        return notice.words([{"id": kind, "held_reason": reason, "local_count": count} for kind in kinds], reason, device)

    def test_the_title_fits_and_the_text_says_why(self):
        other = "They belong to another Luma account, so they stay on this computer and don’t sync"
        self.assertEqual(self.said("notes", "contacts", "calendar"), ("Notes, contacts and calendars are paused", other + "."))
        self.assertEqual(self.said("notes", "contacts", "calendar", "world-clocks", "weather-places"),
                         ("Some things are paused", other + ": notes, contacts, calendars, clocks and weather places."))
        self.assertEqual(self.said("notes", "contacts", "calendar", "photos", reason="owner-unknown"),
                         ("Some things are paused", "Luma can’t tell which account they belong to: notes, contacts, calendars and photos."))
        self.assertEqual(self.said("notes", count=1, device="phone"),
                         ("One note is paused", "It belongs to another Luma account, so it stays on this phone and doesn’t sync."))
        self.assertTrue(all(len(self.said(*kinds)[0]) <= notice.TITLE for n in range(1, len(notice.KINDS) + 1)
                            for kinds in itertools.combinations(notice.KINDS, n)))


class ShowTests(unittest.TestCase):
    def test_nobody_there_to_show_it(self):
        with mock.patch.dict("os.environ", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/bus"}):
            self.assertFalse(notice.show("Fixture", "Fixture"))


if __name__ == "__main__":
    unittest.main()
