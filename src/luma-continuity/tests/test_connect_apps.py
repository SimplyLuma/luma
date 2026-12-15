# SPDX-License-Identifier: Apache-2.0
"""What Luma Connect says about each app's data (connect_apps.py), against the service's made-up scene."""
import sys
import time
import types
import unittest
from pathlib import Path

from luma_continuity import connect_apps as W

NOW = int(time.mktime((2026, 12, 13, 21, 0, 0, 0, 0, -1)))
SYNC = Path(__file__).resolve().parents[2] / "luma-connect-sync" / "luma_connect_sync"


def scene(name="full"):
    """appdata_fake's rows, without the service's imports."""
    account = types.ModuleType("_scene.account")
    account.SyncStateError = Exception
    package = types.ModuleType("_scene")
    package.__path__ = [str(SYNC)]
    sys.modules.update({"_scene": package, "_scene.account": account})
    from importlib import import_module
    return import_module("_scene.appdata_fake").scene(name, NOW), import_module("_scene.app_notices")


class Words(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.full, cls.notices = scene()
        cls.rows = {r["name"]: r for r in cls.full["apps"]}

    def test_every_state_says_why_and_since_when(self):
        said = {name: W.line(row, NOW) for name, row in self.rows.items()}
        self.assertEqual(said["OpenLator"], ("Synced 4 min ago", ""))
        self.assertEqual(said["Voice Memos"], ("Off on this device", ""))
        self.assertEqual(said["Editor"], ("Comes from another source than on Zenbook, so it isn’t synced", ""))
        self.assertEqual(said["Journal"], ("Waits until Journal is updated here", "wait"))
        self.assertEqual(said["Models"], ("No room in your account: 2.9 GB needed, 1.1 GB free", "bad"))
        self.assertEqual(said["Maps"], ("No room on this device: 2.9 GB needed, 1.1 GB free", "bad"))
        self.assertEqual(W.line(self.rows["Maps"], NOW, "this TV"), ("No room on this TV: 2.9 GB needed, 1.1 GB free", "bad"))
        self.assertEqual(W.line(self.rows["Voice Memos"], NOW, "this TV")[0], "Off on this TV")
        self.assertEqual(said["Recipes"], ("Couldn’t sync, trying again", "wait"))
        self.assertEqual(said["Films"], ("1 large file is only on Zenbook", ""))
        self.assertEqual(said["Scans"][0], "A folder of this app can’t be read")
        row = {"app": "org.example.Notes", "name": "Notes", "status": "problem", "detail": {}}
        self.assertEqual(W.line({**row, "reason": "missing-folder"}, NOW), ("This app’s folder is missing here, nothing was changed", "bad"))
        self.assertEqual(W.line({**row, "reason": "clock"}, NOW), ("This device’s clock is wrong", "bad"))
        self.assertEqual(W.line({**row, "reason": "clock"}, NOW, "this TV"), ("This TV’s clock is wrong", "bad"))

    def test_own_page_says_when_it_last_synced_once(self):
        said = {r["name"]: W.under(r, NOW) for r in self.full["apps"]}
        self.assertEqual(said["Scans"], "data/scans/2026 · Last synced yesterday")
        self.assertEqual(said["Journal"], "Last synced 9 December")
        self.assertEqual((said["Tide"], said["Editor"]), ("", ""))

    def test_a_reason_is_short_and_repeats_nothing(self):
        for row in self.full["apps"]:
            words, _tone = W.line(row, NOW)
            self.assertLessEqual(len(words), 80, words)         # one line on a desktop, two on a phone
            self.assertNotIn("last synced", words)

    def test_a_device_with_an_older_version(self):
        row = {"status": "held", "reason": "older-device", "detail": {"device": "Dell", "devices": ["Dell"]}}
        self.assertEqual(W.line(row, NOW)[0], "Changes from here reach Dell after its update")

    def test_a_file_that_is_waited_for(self):
        row = {"status": "held", "reason": "large-files", "detail": {"device": "Dell", "count": 2, "wanted": [{"path": "data/disc.iso", "device": "Dell"}]}}
        self.assertEqual(W.line(row, NOW)[0], "Waiting for disc.iso from Dell")
        row["detail"]["wanted"].append({"path": "data/film", "device": ""})
        self.assertEqual((W.line(row, NOW)[0], W.wanted(row)[1]["line"]), ("Waiting for 2 files from Dell", "Waiting for film"))
        self.assertEqual(W.wanted({"status": "synced", "reason": "", "detail": {}}), [])
        self.assertIn("film is taken out of", W.give_up_body(W.wanted(row)[1]))

    def test_a_missing_detail_makes_it_shorter(self):
        for name, row in self.rows.items():
            words, _tone = W.line({**row, "detail": {}}, NOW)
            self.assertTrue(words and "None" not in words and ": " not in words, (name, words))
        self.assertEqual(W.line({"status": "waiting", "reason": "something new"}, NOW), ("Waiting", "wait"))
        self.assertEqual(W.line({"status": "synced", "since": NOW + 500}, NOW), ("Synced now", ""))

    def test_the_service_and_connect_say_the_same_notice(self):
        for row in self.rows.values():
            mine, theirs = W.notice(row, NOW), self.notices.words(row, NOW)
            self.assertEqual((mine["title"], mine["body"]) if mine else None, theirs)
        for days in (0, 1, 400):
            row = {"name": "Recipes", "notice": {"kind": "replaced", "id": "v", "device": "Dell", "time": NOW - days * 86400}}
            self.assertEqual(W.notice(row, NOW)["body"], self.notices.words(row, NOW)[1])

    def test_versions_and_devices(self):
        rows = self.full["versions"]["com.openlator.OpenLator"]
        self.assertEqual(W.version(rows[0], "Surface", NOW), {"id": "v-games-1", "title": "Surface", "line": "10 December, 21:00 · 393 MB", "me": True})
        self.assertEqual(W.version(rows[1], "", NOW, hours24=False)["line"], "25 November, 9:00 PM · 34 MB · Kept until 23 February")
        self.assertEqual(W.delete_body(rows[0], NOW), "The version from Surface, 10 December, is deleted on every device. This can’t be undone.")
        dell = {**self.full["devices"][0], "last_seen": time.mktime((2026, 9, 3, 12, 0, 0, 0, 0, -1))}
        self.assertIn("This is the only copy of 1 large file. This can", W.delete_body({**rows[0], "only": 1}, NOW))
        self.assertIn("the only copy of 2 large files.", W.delete_body({**rows[0], "only": 2}, NOW))
        self.assertIn("Settings only", W.version({**rows[0], "part": "settings"}, now=NOW)["line"])
        self.assertIn("No files", W.version({**rows[0], "part": "emptied"}, now=NOW)["line"])
        here = {**rows[0], "here": True}
        self.assertIn("On this device only", W.version(here, now=NOW)["line"])
        self.assertIn("Kept automatically", W.version({**rows[0], "automatic": True}, now=NOW)["line"])
        self.assertNotIn("Kept automatically", W.version(rows[0], now=NOW)["line"])
        self.assertEqual(W.delete_body(here, NOW), "The version from Surface, 10 December, is deleted. This can’t be undone.")
        self.assertIn("Maps will be empty on every device", W.empty_body("Maps"))
        self.assertNotIn("Settings only", W.version(rows[0], now=NOW)["line"])
        self.assertEqual(W.only_on(dell, NOW), "Only on Dell, last seen 3 September")
        self.assertEqual(W.names({"apps": [{"app": str(i), "name": str(i)} for i in range(6)]}), "0, 1, 2 and 3 more")

    def test_the_order_never_follows_the_state(self):
        before = [r["app"] for r in W.ordered(self.full["apps"])]
        after = [r["app"] for r in W.ordered([{**r, "status": "problem", "since": None} for r in reversed(self.full["apps"])])]
        self.assertEqual(before, after)

    def test_the_overview_has_one_line_for_them(self):
        found = W.issue(self.full["apps"], NOW)
        self.assertEqual((found["title"], found["detail"], found["do"]), ("3 apps aren’t syncing", "Maps, Models and Scans", ("go", "apps")))
        self.assertEqual(W.issue([self.rows["Scans"]], NOW)["title"], "Scans isn’t syncing")
        self.assertIsNone(W.issue(scene("synced")[0]["apps"], NOW))

    def test_refusals(self):
        self.assertEqual(W.problem("org.projectluma.ConnectSync1.Error.AppRunning", "", "OpenLator"), "Close OpenLator first.")
        self.assertEqual(W.problem(None, "Timeout", "OpenLator"), "That didn’t work. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
