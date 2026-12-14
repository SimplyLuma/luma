# SPDX-License-Identifier: Apache-2.0
"""Luma Connect's Overview words come from the service's answers only (connect_overview.py)."""
import unittest

from luma_continuity import connect_overview as V

NOW = 1795812300
ME, OTHER = "16f695c2", "fa7dd224"
STATE = {"state": "attention", "member": True, "last_sync": NOW - 120, "recovery": {"saved_at": None},
         "attention": {"reason": "conflict", "detail": "VLC media player changed on two devices", "app": "org.videolan.VLC",
                       "from": OTHER}}
DEVICES = [
    {"device": OTHER, "name": "laptop-two", "class": "computer", "form": None, "model": None, "cpu": None, "arch": None,
     "os": None, "this_device": False, "last_seen": NOW - 48 * 60, "online": None, "categories": {}},
    {"device": ME, "name": "laptop-one", "class": "computer", "form": "laptop", "model": "XPS 14 DA14260",
     "cpu": "Intel(R) Core(TM) Ultra X7 358H", "arch": "x86_64", "os": {"name": "Luma", "version": "Prairie, Beta 1.1"},
     "this_device": True, "last_seen": NOW - 60, "online": True, "categories": {}},
]
NOTES = {"id": "notes", "group": "things", "group_name": "Your things", "name": "Notes", "engine": "prairie", "enabled": True,
         "state": "ok", "last_success_at": NOW - 120, "item_count": 32, "waiting_count": None, "problem": None,
         "devices": {ME: "ok", OTHER: None}}
WALLPAPER = {"id": "wallpaper", "group": "setup", "group_name": "This device’s setup", "name": "Wallpaper", "engine": "connect-sync",
             "enabled": True, "state": "ok", "last_success_at": NOW - 120, "item_count": None, "waiting_count": None,
             "problem": None, "devices": {ME: "ok", OTHER: "own"}}


class OverviewWords(unittest.TestCase):
    def test_cards_use_reported_facts_only(self):
        other, me = (V.card(d, NOW) for d in DEVICES)
        self.assertEqual((other["name"], other["kind"], other["cpu"], other["model"]), ("laptop-two", "Computer", None, None))
        self.assertEqual(other["seen"], "Seen 48 min ago")
        self.assertEqual((me["kind"], me["model"], me["seen"]), ("Computer · x86-64", "XPS 14 DA14260", "This device"))

    def test_issues_and_hero(self):
        older = [one["title"] for one in V.issues({**STATE, "older_devices": ["Dell", "Zenbook"]}, [], DEVICES) if "older version" in one["title"]]
        self.assertEqual(older, ["Dell has an older version of Luma", "Zenbook has an older version of Luma"])
        found = V.issues(STATE, [NOTES, WALLPAPER], DEVICES)
        self.assertEqual([i["title"] for i in found], ["VLC media player changed on two devices", "Recovery key not saved"])
        self.assertIn("laptop-two and laptop-one", found[0]["detail"])
        hero = V.hero(STATE, {"items": []}, len(found), NOW)
        self.assertEqual((hero["title"], hero["line"]), ("2 things need a look", "Everything else is up to date · synced 2 min ago"))
        self.assertEqual(V.hero({"state": "up_to_date", "last_sync": NOW - 120}, {}, 0, NOW)["title"], "Up to date")

    def test_category_lines(self):
        self.assertEqual(V.category_line(NOTES, DEVICES, NOW), ("Synced 2 min ago · 32 notes", ""))
        self.assertEqual(V.category_line(WALLPAPER, DEVICES, NOW)[0], "Synced 2 min ago · laptop-two keeps its own")
        self.assertEqual(V.marks(WALLPAPER, DEVICES), ["own", "ok"])
        self.assertEqual(V.category_line({**NOTES, "item_count": None, "last_success_at": None, "state": "soon"}, DEVICES, NOW)[0],
                         "Not syncing yet")
        self.assertEqual(V.keep_own_label(DEVICES[1]), "Keep this computer’s own")

    def test_dock_switch(self):
        dock = {"id": "dock", "name": "Dock", "engine": "connect-sync", "state": "ok", "label": "Use the same dock as your other computers",
                "devices": {ME: "ok", OTHER: "ok", "pi": "na"}}
        devices = DEVICES + [{"device": "pi", "name": "living-room", "class": "tv", "this_device": False}]
        self.assertEqual(V.dock_switch(dock, devices),
                         ("Use the same dock as your other computers", "Same apps, position and look as laptop-two"))
        self.assertEqual(V.dock_switch({**dock, "state": "own"}, devices)[1], "This computer keeps its own dock")
        self.assertEqual(V.dock_question({"group": "phone"}), "Your other phones have a different dock")

    def test_storage(self):
        line = V.storage_line({"used": 1618461597, "quota": 10737418240, "kinds": [{"kind": "app_data", "bytes": 545259520}]})
        self.assertEqual((line["used"], line["quota"], line["kinds"][0][:2]), ("1.5 GB", "10 GB", ("App data", "520 MB")))

    def test_tv_device_line(self):
        other, me = DEVICES
        self.assertEqual(V.tv_device_line(me, "this TV", NOW), "Computer · Intel(R) Core(TM) Ultra X7 358H · x86-64 · this TV")
        self.assertEqual(V.tv_device_line(other, "this TV", NOW), "Computer · seen 48 min ago")
        tv = {**other, "form": "tv", "cpu": "Raspberry Pi 5", "arch": "aarch64", "this_device": True}
        self.assertEqual(V.tv_device_line(tv, "this TV", NOW), "TV · Raspberry Pi 5 · ARM · this TV")


if __name__ == "__main__":
    unittest.main()
