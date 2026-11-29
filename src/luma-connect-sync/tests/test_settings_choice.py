# SPDX-License-Identifier: Apache-2.0
"""The one question at join (keep this device's look or take the account's), and Undo / Keep on this device only
for a pass that changed something visible (REVIEW "Inheritance and decline UX", row 10)."""
from __future__ import annotations

import time
import unittest
import unittest.mock

from test_settings_sync import EVERYTHING, SettingsSyncTests, gi

from luma_connect_sync import settings_choice

DARK = ("org.gnome.desktop.interface", "color-scheme")
ACCENT = ("org.gnome.desktop.interface", "accent-color")
HOT = ("org.gnome.desktop.interface", "enable-hot-corners")


@unittest.skipIf(gi is None, "needs PyGObject")
class ChoiceTests(SettingsSyncTests):
    def account_look(self) -> None:
        self.put(self.sa, *DARK, "s", "'prefer-dark'")
        self.put(self.sa, *ACCENT, "s", "'teal'")
        self.sa.run(EVERYTHING)

    def test_keep_this_devices_look_at_join(self) -> None:
        self.account_look()
        self.put(self.sb, *ACCENT, "s", "'orange'")
        self.sb.choices.answer("device")
        counts = self.sb.run(EVERYTHING)
        self.assertEqual(counts["applied"], 0)
        self.assertEqual(self.get(self.sb, *ACCENT), "'orange'", "kept")
        self.assertEqual(self.get(self.sb, *DARK), "'default'", "kept")
        self.sb.choices.seeded()
        self.assertEqual(self.sb.run(EVERYTHING), {"sent": 0, "applied": 0, "skipped": 0}, "nothing sent until a change")
        self.assertEqual(self.get(self.sa, *ACCENT), "'teal'", "the account keeps its own")
        # A later change on a still arrives; a change on b still goes out.
        self.put(self.sa, *DARK, "s", "'prefer-light'")
        self.sa.run(EVERYTHING)
        self.assertEqual(self.sb.run(EVERYTHING)["applied"], 1)
        self.put(self.sb, *ACCENT, "s", "'pink'")
        self.assertEqual(self.sb.run(EVERYTHING)["sent"], 1)
        self.sa.run(EVERYTHING)
        self.assertEqual(self.get(self.sa, *ACCENT), "'pink'")

    def test_the_account_wins_by_default(self) -> None:
        self.account_look()
        self.put(self.sb, *ACCENT, "s", "'orange'")
        self.sb.run(EVERYTHING)
        self.assertEqual(self.get(self.sb, *ACCENT), "'teal'")

    def test_the_question_is_asked_once_and_times_out_to_the_account(self) -> None:
        choices = self.sb.choices
        self.assertTrue(choices.ask_if_new(fresh=True))
        self.assertTrue(choices.waiting())
        self.assertFalse(choices.ask_if_new(fresh=True), "asked once")
        later = time.time() + 601
        with unittest.mock.patch("luma_connect_sync.settings_choice.time.time", lambda: later):
            self.assertFalse(choices.waiting())
        self.assertEqual(choices.join_state()["choice"], "account")
        self.assertEqual(choices.seed(), "account")

    def test_an_established_device_is_never_asked(self) -> None:
        self.assertFalse(self.sb.choices.ask_if_new(fresh=False))
        self.assertFalse(self.sb.choices.waiting())
        self.assertEqual(self.sb.choices.join_state()["state"], "done")

    def test_undo_puts_back_and_sends_nothing(self) -> None:
        self.sa.run(EVERYTHING)
        self.sb.run(EVERYTHING)
        self.put(self.sa, *ACCENT, "s", "'teal'")
        self.sa.run(EVERYTHING)
        self.assertEqual(self.sb.run(EVERYTHING)["applied"], 1)
        shown = self.sb.choices.record_pass(self.sb.changes)
        self.assertEqual(shown["categories"], ["appearance"])
        self.assertEqual(settings_choice.headline(shown, "Dell"), "Appearance updated from Dell")
        self.assertEqual(self.sb.undo(self.sb.choices.take_pass(shown["id"])["changes"]), 1)
        self.assertEqual(self.get(self.sb, *ACCENT), "'blue'")
        self.assertEqual(self.sb.run(EVERYTHING), {"sent": 0, "applied": 0, "skipped": 0})
        self.assertEqual(self.get(self.sa, *ACCENT), "'teal'", "the other device keeps its change")
        # The next change from a still arrives.
        self.put(self.sa, *ACCENT, "s", "'red'")
        self.sa.run(EVERYTHING)
        self.assertEqual(self.sb.run(EVERYTHING)["applied"], 1)

    def test_keep_on_this_device_only(self) -> None:
        self.sa.run(EVERYTHING)
        self.sb.run(EVERYTHING)
        self.put(self.sa, *DARK, "s", "'prefer-dark'")
        self.sa.run(EVERYTHING)
        self.sb.run(EVERYTHING)
        shown = self.sb.choices.record_pass(self.sb.changes)
        self.sb.undo(self.sb.choices.take_pass(shown["id"])["changes"], keep_here=True)
        self.assertEqual(self.sb.choices.device_only(), {"org.gnome.desktop.interface/color-scheme"})
        self.put(self.sa, *DARK, "s", "'prefer-light'")
        self.sa.run(EVERYTHING)
        self.sb.run(EVERYTHING)
        self.assertEqual(self.get(self.sb, *DARK), "'default'", "not taken here")
        self.put(self.sb, *DARK, "s", "'prefer-dark'")
        self.sb.run(EVERYTHING)
        self.sa.run(EVERYTHING)
        self.assertEqual(self.get(self.sa, *DARK), "'prefer-light'", "not sent from here")

    def test_invisible_keys_raise_no_notice(self) -> None:
        self.assertIsNone(self.sb.choices.record_pass([{"category": "settings", "name": "org.gnome.desktop.privacy/old-files-age",
                                                         "was": "30", "now": "7", "from": "a"}]))
        self.assertTrue(settings_choice.visible("settings", "org.gnome.desktop.wm.preferences/button-layout"))
        self.assertTrue(settings_choice.visible("settings", "org.project_luma.shell-state/shelf-edge"))


# Only the tests above; the inherited ones already run in test_settings_sync.
for _name in dir(SettingsSyncTests):
    if _name.startswith("test_") and _name not in ChoiceTests.__dict__:
        setattr(ChoiceTests, _name, None)


if __name__ == "__main__":
    unittest.main()
