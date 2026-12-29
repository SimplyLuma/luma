# SPDX-License-Identifier: Apache-2.0
"""The read-only overview (ConnectSync1.Overview): device profiles, one category list, storage, progress."""
from __future__ import annotations

import os
import tempfile
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
from pathlib import Path

from luma_connect_sync import profile
from luma_connect_sync.overview import Overview
from luma_connect_sync.sync import Sync
from test_sync import Base

SOURCE = Path(__file__).resolve().parent.parent


def as_sync(device, device_class: str = "computer") -> Sync:
    """A Sync around a harness device, without the parts the overview doesn't read."""
    sync = Sync.__new__(Sync)
    sync.registration = device.hub.registration
    sync.hub, sync.local, sync.account, sync.engine, sync.appdata = device.hub, device.local, device.account, device.engine, device.appdata
    sync.device_class, sync.events, sync.last, sync.apps_api, sync.apps_cycle, sync._watcher = device_class, [], {}, None, None, None
    return sync


class OverviewTests(Base):
    def members(self):
        a, b = self.device("robins-xps"), self.device("robins-surface")
        pending = a.account.begin_setup()
        a.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
        self.joined(a, b)
        return as_sync(a), as_sync(b)

    def test_profiles_marks_and_one_list(self) -> None:
        a, b = self.members()
        b.set_setting(category="wallpaper", on=False)
        b.local.put("last", {"state": "up_to_date", "last_sync": 1})
        b.local.put("settings_last", {"at": 1})
        with unittest.mock.patch.dict(os.environ, {"LUMA_DEVICE_FORM": "tablet"}):
            self.assertTrue(profile.publish(b))
            self.assertFalse(profile.publish(b), "unchanged: not written again (no echo between devices)")
        prairie = {"devices": [{"id": b.hub.device, "connection": "connected", "services": [
                       {"id": "notes", "enabled": True, "status": "available", "last_success_at": 5, "item_count": 32}]}],
                   "services": [{"id": "notes", "enabled": True, "last_success_at": 7, "item_count": 32},
                                {"id": "messages", "enabled": False, "last_success_at": None, "item_count": None},
                                {"id": "calls", "enabled": False, "last_success_at": None, "item_count": None}]}
        overview = Overview(a, prairie=lambda: prairie)
        devices = {d["name"]: d for d in overview.devices()}
        surface = devices["robins-surface"]
        self.assertEqual((surface["form"], surface["online"]), ("tablet", True))
        self.assertEqual(surface["arch"], os.uname().machine)
        self.assertEqual(surface["categories"]["wallpaper"], "own", "a device that turned it off keeps its own")
        self.assertEqual(surface["categories"]["notes"], "ok")
        self.assertIsNone(devices["robins-xps"]["categories"]["notes"], "a device Prairie doesn't list hasn't said")
        cats = {c["id"]: c for c in overview.categories()}
        self.assertEqual(list(cats)[:2], ["notes", "photos"])
        self.assertEqual((cats["notes"]["item_count"], cats["notes"]["last_success_at"], cats["notes"]["state"]), (32, 7, "ok"))
        self.assertEqual(cats["messages"]["state"], "own")
        self.assertEqual(cats["wifi"]["state"], "new")           # syncs now; nothing has run in this test yet
        self.assertEqual(cats["tasks"]["devices"][b.hub.device], "soon")
        self.assertEqual({c["group"] for c in cats.values()}, {"things", "apps", "setup", "between"})

    def test_forged_profile_is_dropped(self) -> None:
        a, b = self.members()
        a.engine.save(profile.ZONE, b.hub.device, {"model": "Not this one"})
        self.assertNotIn(b.hub.device, profile.read_all(b), "only the device a record names may write it")

    def test_storage_and_progress(self) -> None:
        a, _b = self.members()
        storage = Overview(a, prairie=dict).storage()
        self.assertEqual(set(storage), {"used", "quota", "kinds", "measured", "photos"} if storage["measured"] else {"used", "quota", "kinds", "measured"})
        zones = {a.engine.zone_id("photos-files"): {"bytes": 2_000_000, "owner": ""}, a.engine.zone_id("apps"): {"bytes": 500, "owner": ""}}
        with unittest.mock.patch.object(a.engine, "refresh_zones", return_value=zones):
            storage = Overview(a, prairie=dict).storage()
        self.assertEqual(storage["photos"], 2_000_000)
        self.assertNotIn("app_data", {row["kind"] for row in storage["kinds"]}, "photos have room of their own")
        progress = Overview(a, prairie=dict).progress()
        self.assertEqual(progress["items"], [])

    def test_interface_is_read_only(self) -> None:
        root = ET.parse(SOURCE / "data/org.projectluma.ConnectSync1.Overview.xml").getroot()
        methods = [m.get("name") for m in root.iter("method")]
        self.assertEqual(methods, ["GetDevices", "GetCategories", "GetStorage", "GetProgress"])
        for method in root.iter("method"):
            self.assertEqual([a.get("direction") for a in method.iter("arg")], ["out"])


class Switches(unittest.TestCase):
    def test_a_switch_of_lumas_apps_is_seen_at_once(self) -> None:
        """An app's line (GetHere) goes as soon as its service is on, not when the minute is over."""
        with tempfile.TemporaryDirectory() as home, unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": home}):
            asked = []
            overview = Overview(None, prairie=lambda: asked.append(1) or {"n": len(asked)})
            overview.prairie(), overview.prairie()
            self.assertEqual(len(asked), 1)
            path = Path(home) / "luma/connect/services.json"
            path.parent.mkdir(parents=True)
            path.write_text("{}")
            self.assertEqual(overview.prairie(), {"n": 2})
            self.assertEqual(overview.prairie(), {"n": 2})

    def test_the_line_of_photos_hears_whether_they_would_be_locked(self) -> None:
        from types import SimpleNamespace
        try:
            from luma_connect_sync.service import Service
        except ImportError:
            self.skipTest("needs GLib")
        for row, locks in (({"id": "photos", "enabled": False, "locks": True}, True), ({"id": "photos", "enabled": False}, False)):
            here = SimpleNamespace(sync=SimpleNamespace(state=dict), _json=dict, overview=SimpleNamespace(prairie=lambda: {"services": [row]}))
            self.assertEqual(Service.m_GetHere(here, "", "photos"), {"signed_in": True, "on": False, "sync": False, "joining": False, "locks": locks})


if __name__ == "__main__":
    unittest.main()
