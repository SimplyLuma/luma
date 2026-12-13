# SPDX-License-Identifier: Apache-2.0
"""App data follows computers only, the device's declared class wins, and a card needs the app opened on both."""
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
from luma_connect_sync import appdata  # noqa: E402
from luma_connect_sync.engine import LocalState  # noqa: E402
from luma_connect_sync.sync import Sync, SyncStateError


class ClassTests(unittest.TestCase):
    def classify(self, files: dict[str, str]) -> str:
        with tempfile.TemporaryDirectory() as root:
            paths = {}
            for name in ("etc-class", "experience", "machine-info", "dmi", "dt"):
                paths[name] = Path(root, name)
                if name in files:
                    paths[name].write_text(files[name])
            with unittest.mock.patch.multiple(sync, DECLARED=paths["etc-class"], BOOTED_AS=paths["experience"],
                                              MACHINE_INFO=paths["machine-info"], DMI_CHASSIS=paths["dmi"],
                                              DEVICE_TREE_CHASSIS=paths["dt"]), \
                    unittest.mock.patch.dict(os.environ, {"LUMA_DEVICE_CLASS": ""}):
                return sync.device_class()

    def test_a_pi_declared_a_tv_is_a_tv(self) -> None:
        self.assertEqual(self.classify({"etc-class": "tv\n"}), "tv")
        self.assertEqual(self.classify({"experience": "tv"}), "tv")
        self.assertEqual(self.classify({}), "computer", "a Pi with nothing declared is a computer")

    def test_the_mode_of_the_moment_changes_nothing(self) -> None:
        for mode in ("tablet", "mobile", "handheld", "desktop"):
            self.assertEqual(self.classify({"experience": mode, "dmi": "32"}), "computer", "a detachable PC")
            self.assertEqual(self.classify({"experience": mode, "dt": "handset\0"}), "handheld")
            self.assertEqual(self.classify({"experience": mode, "etc-class": "tv"}), "tv")

    def test_tablets_and_phones(self) -> None:
        for files, kind in (({"dmi": "30"}, "tablet"), ({"etc-class": "handheld", "dt": "tablet\0"}, "tablet"), ({"etc-class": "tablet"}, "tablet"),
                            ({"etc-class": "handheld", "dt": "handset\0"}, "phone"), ({"etc-class": "handheld"}, "phone"), ({"dmi": "31"}, "computer")):
            with self.subTest(files), unittest.mock.patch.object(sync, "device_class", sync.device_kind):
                self.assertEqual(self.classify(files), kind)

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

    def test_app_data_is_off_on_a_tv_and_a_handheld_whatever_was_stored(self) -> None:
        for klass in ("tv", "handheld"):
            device = self.fake(klass, {"categories": {"app_data": True}})
            self.assertFalse(Sync.settings(device)["categories"]["app_data"], klass)
            self.assertEqual(Sync.recent_conflicts(device), [], "a card recorded before is not shown")
        self.assertTrue(Sync.settings(self.fake("computer"))["categories"]["app_data"])
        self.assertEqual(len(Sync.recent_conflicts(self.fake("computer"))), 1)


class OpenedTests(Base):
    def test_never_synced_is_not_opened(self) -> None:
        a = self.device("Pi TV")
        self.assertFalse(a.appdata.opened_since_sync("org.gnome.Nautilus"))
        a.appdata.mark_opened("org.gnome.Nautilus")
        self.assertTrue(a.appdata.opened_since_sync("org.gnome.Nautilus"))
        a.appdata.set_info("org.gnome.Nautilus", last_synced=int(time.time()) + 5)
        self.assertFalse(a.appdata.opened_since_sync("org.gnome.Nautilus"))


class ShownTests(unittest.TestCase):
    """What ListApps and GetState say about what doesn't sync here: never "synced"."""
    AT = int(time.mktime((2026, 11, 28, 12, 0, 0, 0, 0, -1)))

    def device(self, device_class: str, kind: str, stored: dict | None = None, info: dict | None = None, sources: dict | None = None, owner="flatpak:x"):
        kv = {"settings": stored or {}, "app:org.example.Kiln": {"state": "synced", "last_synced": self.AT, **(info or {})}}
        made = Sync.__new__(Sync)
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        made.local = LocalState(Path(root.name, "state.sqlite"))
        for key, value in kv.items():
            made.local.put(key, value)
        made.device_class, made.device_kind = device_class, kind
        made._size = lambda _app, _target: 1
        made.hub = SimpleNamespace(device="tablet")
        made.account = SimpleNamespace(known_state=lambda: {"devices": [{"device": "z", "name": "Zenbook", "state": "member"}]})
        made.engine = SimpleNamespace(all=lambda _zone: {"presence:z": (1, {"apps": [], "sources": sources or {}}, "z")})
        made.appdata = SimpleNamespace(info=lambda app: kv[f"app:{app}"], enabled=lambda app: kv[f"app:{app}"].get("enabled", True))
        target = appdata.Target("org.example.Kiln", "flatpak", Path("/nowhere"), "Kiln", owner)
        with unittest.mock.patch.object(appdata, "targets", lambda _device: {"org.example.Kiln": target}):
            return made, made.app_list()[0]

    def test_tablets_and_computers_sync_app_data(self) -> None:
        for args in (("handheld", "tablet"), ("computer", "computer")):
            made, row = self.device(*args)
            self.assertTrue(made.settings()["categories"]["app_data"])
            self.assertEqual((row["state"], row["note"], "app_data" in made.off_here()), ("synced", "", False))

    def test_off_says_so(self) -> None:
        for args, stored, state, why, note in (
                (("handheld", "phone"), {"categories": {"app_data": True}}, "off", "phone", "Off on this device: app data doesn’t sync on phones yet · Last synced 28 Nov"),
                (("tv", "tv"), {"categories": {"app_data": True}}, "off", "tv", "Off on this device: it stays off a TV · Last synced 28 Nov"),
                (("computer", "computer"), {"categories": {"app_data": False}}, "off", "here", "Off on this device · Last synced 28 Nov"),
                (("computer", "computer"), {"enabled": False}, "off", "sync", "Sync is off on this device · Last synced 28 Nov")):
            with self.subTest(why):
                made, row = self.device(*args, stored)
                self.assertEqual((row["state"], row["off_here"], row["note"], row["last_synced"]), (state, why, note, self.AT))
                self.assertEqual(made.off_here()["app_data"]["note"], note)
        self.assertEqual(self.device("tv", "tv")[0].off_here()["passwords"]["why"], "tv")
        _made, row = self.device("computer", "computer", info={"enabled": False})
        self.assertEqual((row["state"], row["note"]), ("off", "Off for this app · Last synced 28 Nov"))

    def test_a_phone_refuses_the_switch(self) -> None:
        made, _row = self.device("handheld", "phone")
        with self.assertRaises(SyncStateError):
            made.set_setting(category="app_data", on=True)

    def test_another_source_says_why(self) -> None:
        words = "This copy comes from another source than the one on Zenbook, so they don’t share data."
        for owner, theirs in (("local:tablet", "flatpak:y"), ("flatpak:x", "flatpak:y"), ("flatpak:x", "local")):
            _made, row = self.device("computer", "computer", sources={"org.example.Kiln": theirs}, owner=owner)
            self.assertEqual((row["note"], row["other_source"]), (words, ["Zenbook"]))
        _made, row = self.device("computer", "computer", sources={"org.example.Kiln": "flatpak:x"})
        self.assertEqual((row["note"], row["other_source"]), ("", []))
        _made, row = self.device("computer", "computer", owner="local:tablet")
        self.assertEqual((row["state"], row["note"]), ("local_only", "This copy isn’t from a signed source, so its data stays on this device."))

    def test_large_files_are_named(self) -> None:
        large = {"units": ["roms/a.iso", "roms/b.iso", "roms/c.iso"], "bytes": 3}
        _made, row = self.device("computer", "computer", info={"large": large})
        self.assertEqual((row["state"], row["note"], row["stays_here_count"]), ("synced", "3 large files stay on this device: a.iso, b.iso and 1 more", 3))


if __name__ == "__main__":
    unittest.main()
