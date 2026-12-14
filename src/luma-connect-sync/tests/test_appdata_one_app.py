# SPDX-License-Identifier: Apache-2.0
"""One app that can't be synced doesn't stop the others."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_appdata_gone  # noqa: E402
from luma_connect_sync import appdata, sync as syncmod  # noqa: E402

NOTE, OTHER = test_appdata_gone.NOTE, test_appdata_gone.OTHER
APP, OTHER_APP = "org.example.Kiln", "org.example.Zither"


class Tests(test_appdata_gone.GoneTests):
    def cycle(self, device) -> None:
        rows = {app: device.target(app) for app in (APP, OTHER_APP)}
        device.engine.refresh_zones()
        nothing = lambda *_a, **_k: None  # noqa: E731
        sync = SimpleNamespace(appdata=device.appdata, local=device.local, hub=device.hub, engine=device.engine, account=device.account, owners=None,
                               watcher=SimpleNamespace(quiet=lambda _app: True, is_running=lambda _app: False), emit=nothing, _count_held=nothing)
        with mock.patch.object(appdata, "targets", lambda _d="": rows):
            syncmod.Sync.sync_appdata(sync)

    def other(self, device, text: str | None = None) -> str:
        path = device.target(OTHER_APP).folder / "data/doc"
        if text is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return path.read_text() if path.exists() else ""

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_an_unreadable_file(self) -> None:
        self.put(self.a, "data/locked", "x")
        os.chmod(self.folder / "data/locked", 0)
        self.other(self.a, "goes out")
        self.cycle(self.a)
        self.cycle(self.b)
        self.assertEqual(self.other(self.b), "goes out")
        self.assertEqual(set(self.a.local.get("app_data_failed")), {APP})      # said by get_state; the next cycle isn't idle
        os.chmod(self.folder / "data/locked", 0o600)
        self.cycle(self.a)
        self.assertEqual(self.a.local.get("app_data_failed"), {})
        self.cycle(self.b)
        self.assertEqual(self.files(self.b)["data/locked"], "x")

    def bad(self, change, **head) -> None:
        target = self.a.target(APP)
        manifest = self.a.appdata.base_manifest(target)
        change(manifest["files"])
        zone = self.a.engine.zone(target.zone)["zone"]
        stored = self.a.appdata.store_manifest(zone, manifest, None)
        self.a.engine.save(target.zone, "head", {"snapshot": stored["_snapshot"], "manifest": stored["_blobs"], "device": "a",
                                                 "owner": target.owner, "device_name": "Desktop", "created": 1, **head})

    def test_a_state_that_makes_no_sense(self) -> None:
        before = self.files(self.b)
        for number, (change, head) in enumerate(((lambda f: f[NOTE].pop("mt"), {}), (lambda f: f[NOTE].pop("m"), {}),
                                                 (lambda f: f.update({"data/\ud800": f[NOTE]}), {}), (lambda f: f.update({"x" * 300: f[NOTE]}), {}),
                                                 (lambda f: None, {"manifest": [["0" * 64, 1]]}))):
            with self.subTest(number):
                self.bad(change, **head)
                self.other(self.a, f"text {number}")
                self.a.appdata.sync_app(self.a.target(OTHER_APP), quiet=True)
                self.cycle(self.b)
                self.assertEqual(self.other(self.b), f"text {number}")
                self.assertEqual(self.files(self.b), before)


for inherited in [name for name in dir(test_appdata_gone.GoneTests) if name.startswith("test_")]:
    setattr(Tests, inherited, None)       # they run in their own file


try:
    from test_device_data import APP as EDITOR, DeviceDataTests  # noqa: E402
except (ImportError, AttributeError):         # not on Linux
    DeviceDataTests = None


@unittest.skipIf(DeviceDataTests is None, "needs Linux")
class WholeCycleTests(DeviceDataTests or unittest.TestCase):
    def test_the_rest_syncs_and_it_is_said(self) -> None:
        self.first_account()
        self.edit("edit", "newer of A")
        with mock.patch.object(appdata.AppData, "sync_app", side_effect=PermissionError("locked")):
            self.cycles(1)
            state = self.sync.state()
            self.assertFalse(self.sync.idle(self.sync.local.get("cycle_seq")))      # tried again by the next cycle
        self.assertIn("newer of A", json.dumps(self.held_by(self.account)))
        self.assertEqual((state["state"], state["attention"]),
                         ("attention", {"reason": "app_data", "detail": "Editor couldn’t sync. Luma tries again by itself."}))
        self.sync.local.put("app_data_failed", {EDITOR: "Editor", "b": "Maps", "c": "Write"})
        self.sync.set_setting(category="app_data", on=False)
        self.cycles(3)
        self.assertTrue(self.sync.idle(self.sync.local.get("cycle_seq")), "no whole cycle every time")
        self.assertEqual(self.sync.state()["state"], "up_to_date")
        self.sync.set_setting(category="app_data", on=True)
        self.assertIn("Editor and 2 more apps", self.sync.state()["attention"]["detail"])
        self.cycles(1)
        self.assertEqual(self.sync.state()["state"], "up_to_date")


for inherited in [name for name in dir(DeviceDataTests) if name.startswith("test_")]:
    setattr(WholeCycleTests, inherited, None)


if __name__ == "__main__":
    unittest.main()
