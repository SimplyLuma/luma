# SPDX-License-Identifier: Apache-2.0
"""App data has the same rule on every kind of device, the device's declared class wins, and a card needs the app opened on both."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

from test_sync import Base

from luma_connect_sync import sync
from luma_connect_sync.sync import Sync


class ClassTests(unittest.TestCase):
    def classify(self, files: dict[str, str]) -> str:
        with tempfile.TemporaryDirectory() as root:
            paths = {}
            for name in ("etc-class", "experience", "machine-info", "dmi", "dt"):
                paths[name] = Path(root, name)
                if name in files:
                    paths[name].write_text(files[name])
            with unittest.mock.patch.multiple(sync, DECLARED=(paths["etc-class"], paths["experience"]),
                                              MACHINE_INFO=paths["machine-info"], DMI_CHASSIS=paths["dmi"],
                                              DEVICE_TREE_CHASSIS=paths["dt"]), \
                    unittest.mock.patch.dict(os.environ, {"LUMA_DEVICE_CLASS": ""}):
                return sync.device_class()

    def test_a_pi_declared_a_tv_is_a_tv(self) -> None:
        self.assertEqual(self.classify({"etc-class": "tv\n"}), "tv")
        self.assertEqual(self.classify({"experience": "tv"}), "tv")
        self.assertEqual(self.classify({}), "computer", "a Pi with nothing declared is a computer")

    def test_declared_beats_the_hardware(self) -> None:
        self.assertEqual(self.classify({"etc-class": "phone", "dmi": "10"}), "handheld")
        self.assertEqual(self.classify({"etc-class": "desktop", "dt": "handset\0"}), "computer")
        self.assertEqual(self.classify({"etc-class": "something-else", "dmi": "30"}), "handheld")


class AppDataScopeTests(unittest.TestCase):
    def fake(self, device_class: str, stored: dict | None = None):
        local = SimpleNamespace(kv={"settings": stored or {}, "conflicts": [{"app": "org.gnome.Nautilus", "name": "Filer",
                                                                            "from": "surface", "at": time.time()}]})
        local.get = lambda key, default=None: local.kv.get(key, default)
        device = SimpleNamespace(local=local, device_class=device_class)
        device.settings = lambda: Sync.settings(device)
        return device

    def test_app_data_is_on_unless_the_person_turned_it_off(self) -> None:
        for klass in ("tv", "handheld", "computer"):
            self.assertTrue(Sync.settings(self.fake(klass))["categories"]["app_data"], klass)
            device = self.fake(klass, {"categories": {"app_data": False}})
            self.assertFalse(Sync.settings(device)["categories"]["app_data"], klass)
            self.assertEqual(Sync.recent_conflicts(device), [], "a card recorded before is not shown")
        self.assertEqual(len(Sync.recent_conflicts(self.fake("computer"))), 1)


class OpenedTests(Base):
    def test_never_synced_is_not_opened(self) -> None:
        a = self.device("Pi TV")
        self.assertFalse(a.appdata.opened_since_sync("org.gnome.Nautilus"))
        a.appdata.mark_opened("org.gnome.Nautilus")
        self.assertTrue(a.appdata.opened_since_sync("org.gnome.Nautilus"))
        a.appdata.set_info("org.gnome.Nautilus", last_synced=int(time.time()) + 5)
        self.assertFalse(a.appdata.opened_since_sync("org.gnome.Nautilus"))


if __name__ == "__main__":
    unittest.main()
