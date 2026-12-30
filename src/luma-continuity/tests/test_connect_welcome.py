# SPDX-License-Identifier: Apache-2.0
import os
import tempfile
import unittest
from unittest import mock

from luma_continuity import connect_welcome as W

NEW = {"signed_in": True, "account": {"id": "a"}, "start_question": {"services": ["notes"]},
       "services": [{"id": "notes", "enabled": False}, {"id": "photos", "enabled": False}]}
OLD = {**NEW, "start_question": None, "services": [{"id": "notes", "enabled": True}, {"id": "photos", "enabled": True}]}
KEY = {"recovery": {"saved_at": None, "due": None, "owed": False}}
OFF, ON = {"this_device": "d1", "member": False, "state": "off", **KEY}, {"this_device": "d1", "member": True, "state": "up_to_date", **KEY}


class WelcomeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, {"XDG_STATE_HOME": folder.name})
        patch.start()
        self.addCleanup(patch.stop)

    def test_opens_once_and_only_when_something_is_open(self):
        self.assertTrue(W.due(NEW, OFF))
        self.assertTrue(W.due(OLD, OFF), "an old account whose Sync is off")
        self.assertFalse(W.due(OLD, ON), "everything is on")
        for cloud, state in ((None, OFF), ({"signed_in": False}, OFF), (NEW, None), (NEW, {**OFF, "join": "waiting"}),
                             (NEW, {**OFF, "attention": {"reason": "revoked"}})):
            self.assertFalse(W.due(cloud, state), (cloud, state))
        W.remember("d1")
        self.assertFalse(W.due(OLD, OFF), "Not Now is for good")
        self.assertTrue(W.due(OLD, {**OFF, "this_device": "d2"}), "another sign-in is asked")

    def test_rows_start_at_the_sensible_answer(self):
        def shown(cloud, hop):
            return {row["id"]: row["on"] for row in W.rows(cloud, OFF, hop=hop, noun="computer")}
        self.assertEqual(shown(NEW, False), {"sync": True, "photos": False, "hop": True})
        self.assertEqual(shown(OLD, False)["photos"], True, "what an old account has on isn't turned off behind its back")
        self.assertEqual(shown(NEW, None), {"sync": True, "photos": False}, "a phone or a TV lets nobody in")

    def test_turn_on_does_only_what_was_chosen(self):
        self.assertEqual(W.work(NEW, {"sync": True, "photos": False, "hop": True}, hop=False), [("turn_on",), ("start", True), ("hop",)])
        self.assertEqual(W.work(NEW, {"sync": False, "photos": True, "hop": False}, hop=False),
                         [("turn_on",), ("start", False), ("photos", True)])
        self.assertEqual(W.work(OLD, {"sync": True, "photos": True, "hop": True}, hop=True), [("turn_on",)])
        # Not Now was answered before, and now Turn On: what is off comes on, not only the encrypted half
        later = {**NEW, "start_question": None}
        self.assertEqual(W.work(later, {"sync": True}, hop=None), [("turn_on",), ("start", True)])
        self.assertEqual(W.work(later, {"sync": False}, hop=None), [("turn_on",)])

    def test_not_now_takes_nothing_back(self):
        self.assertEqual(W.declined(NEW, False), [("start", False)])
        self.assertEqual(W.declined(NEW, True), [])         # the password for Hop was cancelled: everything else is on already
        self.assertEqual(W.declined(OLD, False), [])

    def test_a_system_without_connect_sync_still_asks_a_new_account(self):
        self.assertTrue(W.due(NEW, None, absent=True))
        self.assertFalse(W.due(OLD, None, absent=True))
        self.assertFalse(W.due(NEW, None))           # not known yet
        self.assertNotIn(("turn_on",), W.work(NEW, {"sync": True}, hop=None, sync=False))

    def test_an_older_system_turns_sync_on_in_settings(self):
        """The app comes from Depot and can be newer than the system: its service has no TurnOn."""
        before = {**OFF, "recovery": {"saved_at": None, "due": None}}
        self.assertTrue(W.older(before)); self.assertFalse(W.older(OFF)); self.assertFalse(W.older(None))
        self.assertFalse(W.due(OLD, before), "nothing here could answer it")
        self.assertTrue(W.due(NEW, before), "a new account's services are asked about all the same")

    def test_a_pressed_turn_on_opens_where_something_is_off(self):
        self.assertTrue(W.left_off(OLD, OFF)); self.assertTrue(W.left_off(NEW, ON)); self.assertFalse(W.left_off(OLD, ON))

    def test_the_other_computer_has_the_same_name(self):
        view = {"state": "waiting", "approvers": [{"name": "Nora’s Luma"}]}
        self.assertTrue(W.join_page(view, "Nora’s Luma")["line"].startswith("Your other Nora’s Luma is asking"))
        self.assertTrue(W.join_page(view, "Travel")["line"].startswith("Nora’s Luma is asking"))

    def test_photos_say_what_is_true_of_them(self):
        def photos(**more): return next(r for r in W.rows({**NEW, **more}, OFF, hop=None, noun="computer") if r["id"] == "photos")
        self.assertFalse(photos()["on"])
        there = {"id": "other", "services": [{"id": "photos", "enabled": True, "last_success_at": 1}]}
        row = photos(device={"id": "here"}, devices=[there])
        self.assertTrue(row["on"]); self.assertIn("Luma could see", row["line"])
        self.assertFalse(photos(device={"id": "other"}, devices=[there])["on"]); self.assertFalse(photos(devices=[{**there, "revoked": True}])["on"])
        row = photos(start_question={"services": ["notes"], "photos_locked": True})
        self.assertTrue(row["on"]); self.assertIn("only you can open", row["line"])
        # asked again after a Not Now, and an account whose photos are locked already: what the Hub says now counts
        off = [{"id": "photos", "enabled": False, "locks": True}]
        self.assertIn("only you can open", photos(start_question=None, services=off, device={"id": "here"}, devices=[there])["line"])
        off = [{"id": "photos", "enabled": False, "locks": False}]
        self.assertIn("Luma could see", photos(services=off, device={"id": "here"}, devices=[there],
                                               start_question={"services": ["notes"], "photos_locked": True})["line"])

    def test_hop_isnt_promised_where_the_saved_passwords_stay_locked(self):
        row, = [r for r in W.rows({}, {}, hop=False, noun="computer", locked=True) if r["id"] == "hop"]
        self.assertEqual((row["on"], row["can"]), (False, False)); self.assertIn("without your password", row["line"])
        row, = [r for r in W.rows({}, {}, hop=False, noun="computer") if r["id"] == "hop"]
        self.assertEqual((row["on"], row["can"]), (True, True))
        self.assertNotIn(("hop",), W.work({}, {"sync": True, "hop": False}, hop=False))

    def test_a_second_device_compares_the_code_here(self):
        two = {"approvers": [{"name": "Phone"}, {"name": "Dell"}]}
        waiting = W.join_page({"state": "waiting", **two})
        self.assertEqual((waiting["code"], waiting["key"][0]), ("", "hide"))
        self.assertIn("Phone and Dell", waiting["line"])
        self.assertEqual(W.join_page({"state": "code", "code": "482913", **two})["code"], "482 913")
        asked = W.join_page({"state": "code", "code": "482913", "approved": True, **two})
        self.assertEqual((asked["quiet"][0], asked["key"][0]), ("different", "same"))
        for state in ("denied", "expired", "tampered"):
            self.assertEqual(W.join_page({"state": state})["key"][0], "again")

    def test_the_compare_page_takes_no_click_meant_for_the_page_before(self):
        """It takes the place of "Hide" by itself, while somebody may be clicking or pressing Return there."""
        from unittest.mock import MagicMock
        page = object.__new__(W.Welcome)
        page.Gtk, page.dialog, page.body, page.foot, page.host, page.problem = (MagicMock() for _ in range(6))
        page.view, page.phone, page.tv, page.closed, later, made = None, False, False, False, [], []

        def button(words, _kind, _on_click, _icon=""):
            made.append(MagicMock(words=words))
            return made[-1]
        code = MagicMock()
        page._clear, page._fit, page._button, page._after = MagicMock(), MagicMock(), button, lambda ms, do: later.append((ms, do))
        page._label = lambda words, *classes, **_k: code if "cw-code" in classes else MagicMock()
        page._joined({"state": "code", "code": "482913", "approvers": [{"name": "Phone"}]})
        hide = made[-1]
        page.dialog.set_default_widget.assert_called_with(hide)
        page._joined({"state": "code", "code": "482913", "approved": True, "approvers": [{"name": "Phone"}]})
        different, same = made[-2:]
        page.dialog.set_default_widget.assert_called_with(None)
        page.dialog.set_focus.assert_called_with(code)
        for one in (different, same):
            one.set_sensitive.assert_called_once_with(False)
        (wait, do), = later
        self.assertGreaterEqual(wait, 1000)
        do()
        for one in (different, same):
            one.set_sensitive.assert_called_with(True)
        # The key's page takes the place of "Turn On": a double click must not say "I Have It".
        page.words, page.again_shown, page.left_out, page.heading = ["w"] * 24, False, [], MagicMock()
        page._show_key()
        page.dialog.set_default_widget.assert_called_with(None)
        page.dialog.set_focus.assert_called_with(page.heading)
        made[-1].set_sensitive.assert_called_once_with(False)

    def test_a_refusal_is_said_in_the_persons_language(self):
        E = "org.projectluma.ConnectSync1.Error."
        self.assertIn("offline", W.refusal(E + "Offline", "x", True))
        self.assertEqual(W.refusal(E + "Busy", "Another device changed the keys. ", False), "Another device changed the keys.")
        self.assertEqual(W.refusal(E + "Busy", "Another device changed the keys.", True), "That didn’t finish. Try again.")

    def test_the_key_is_owed_until_it_is_kept(self):
        self.assertTrue(W.key_owed({**ON, "recovery": {"saved_at": None, "owed": True}}))
        self.assertFalse(W.key_owed({**ON, "recovery": {"saved_at": 5, "owed": False}}))
        self.assertFalse(W.key_owed(OFF))

    def test_the_saved_key_has_every_word_with_its_number(self):
        text = W.key_text([f"w{n}" for n in range(1, 25)], "Maya")
        self.assertIn(" 1. w1\n", text)
        self.assertIn("24. w24\n", text)
        self.assertIn("for Maya", text)


if __name__ == "__main__":
    unittest.main()
