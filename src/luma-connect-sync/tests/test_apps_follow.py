# SPDX-License-Identifier: Apache-2.0
"""Apps follow you: one app id on every CPU, a quiet "not yet" that keeps looking, removals that stay removed,
and app data that isn't held back by the other CPU's build of the same release."""
from __future__ import annotations

import subprocess
import unittest
import unittest.mock
from types import SimpleNamespace

from luma_connect_sync import apps
from luma_connect_sync.sync import NOT_YET_RECHECK, Sync

FLATHUB = "https://dl.flathub.org/repo"


def record(app: str, **extra) -> dict:
    return {"kind": "flatpak", "id": app, "branch": "stable", "remote": "flathub", "url": FLATHUB + "/",
            "hold": False, "class": "computer", "from": "dell", **extra}


class Local:
    def __init__(self) -> None:
        self.kv: dict = {}
        self.history: list = []

    def get(self, key, default=None):
        return self.kv.get(key, default)

    def put(self, key, value) -> None:
        self.kv[key] = value
        self.history.append((key, value.get("state") if isinstance(value, dict) else None))


class Device:
    """The parts of Sync that sync_apps touches, with a zone of other devices' records."""

    def __init__(self, zone: dict, installed: set[str]) -> None:
        self.zone, self.installed, self.local, self.signals = zone, installed, Local(), []
        self.engine = SimpleNamespace(fetch=lambda _zone: None, save=lambda _zone, name, value: (self.zone.__setitem__(name, value), True)[1:] + (None,),
                                      all=lambda _zone: {name: (1, value, "w") for name, value in self.zone.items()})
        self.hub, self.device_class = SimpleNamespace(device="surface"), "computer"
        self._same = Sync._same
        self._install_state = lambda *a, **k: Sync._install_state(self, *a, **k)
        self.emit = lambda *a: self.signals.append(a)
        self.appdata = SimpleNamespace(info=lambda _app: {})
        self.follow, self.used, self.present_ids = "on", {}, set()
        self.settings = lambda: {"apps_follow": self.follow}
        self._kv_prefix = lambda prefix: {k: v for k, v in self.local.kv.items() if k.startswith(prefix)}
        for method in ("_send_targets", "_targets", "_offer_used", "_kept_removed", "_android_instead", "_take_used",
                       "take_offer", "set_app_targets", "offers"):
            setattr(self, method, getattr(Sync, method).__get__(self))
        self._publish_presence = lambda *a: Sync._publish_presence(self, *a)
        self._apps_in_use = lambda records: Sync._apps_in_use(self, records)
        self._member_devices = lambda: None

    def cycle(self, available: set[str], arch: str = "aarch64", now: float = 1_000_000.0,
              listable: frozenset = frozenset({"flatpak", "store"})) -> list[str]:
        """One sync_apps pass on a device whose remote has builds of ``available``; returns what it installed."""
        done: list[str] = []

        def run(arguments, timeout=60, check=True):
            if arguments[:2] == ["flatpak", "remote-info"]:
                ref = arguments[-1]
                if ref.split("/")[1] not in available or ref.split("/")[2] != arch:
                    raise subprocess.CalledProcessError(1, arguments)
            if "install" in arguments:
                done.append(arguments[-1].split("/")[1])
                self.installed.add(f"flatpak:{arguments[-1].split('/')[1]}")
            return SimpleNamespace(stdout="", returncode=0)

        patches = [unittest.mock.patch.object(apps, "_run", run),
                   unittest.mock.patch.object(apps, "native_arch", lambda: arch),
                   unittest.mock.patch.object(apps, "remotes", lambda: [{"name": "flathub", "url": FLATHUB, "installation": "user", "disabled": False}]),
                   unittest.mock.patch.object(apps, "local_records", lambda *_a: {}),
                   unittest.mock.patch.object(apps, "installed_names", lambda: set(self.installed)),
                   unittest.mock.patch.object(apps, "listable_kinds", lambda: set(listable)),
                   unittest.mock.patch.object(apps, "image_apps", lambda: set()),
                   unittest.mock.patch("luma_connect_sync.apps_used.local_records", lambda *_a: dict(self.used)),
                   unittest.mock.patch("luma_connect_sync.apps_used.present",
                                       lambda: {n.split(":", 1)[1].casefold() for n in self.installed} | set(self.present_ids)),
                   unittest.mock.patch("luma_connect_sync.sync.time.time", lambda: now),
                   unittest.mock.patch("luma_connect_sync.apps.scoped", lambda arguments, _app: arguments)]
        for patch in patches:
            patch.start()
        try:
            Sync.sync_apps(self)
        finally:
            for patch in reversed(patches):
                patch.stop()
        return done

    def state(self, app: str) -> dict:
        return self.local.get(f"install:flatpak:{app}", {})

    def restore(self) -> dict:
        self._kv_prefix = lambda prefix: {k: v for k, v in self.local.kv.items() if k.startswith(prefix)}
        return {row["app"]: row for row in Sync.restore(self)}


class ArchTests(unittest.TestCase):
    def test_native_build_installs_and_missing_one_is_not_yet(self) -> None:
        surface = Device({"flatpak:org.videolan.VLC": record("org.videolan.VLC"),
                          "flatpak:com.valvesoftware.Steam": record("com.valvesoftware.Steam")}, set())
        self.assertEqual(surface.cycle(available={"org.videolan.VLC"}), ["org.videolan.VLC"])
        self.assertEqual(surface.state("org.videolan.VLC")["state"], "ready")
        steam = surface.state("com.valvesoftware.Steam")
        self.assertEqual((steam["state"], steam["reason"], steam["watch"]), ("unavailable", "No ARM version yet", True))
        row = surface.restore()["com.valvesoftware.Steam"]
        self.assertEqual((row["state"], row["watching"], row["reason"]), ("unavailable", True, "No ARM version yet"))
        self.assertNotIn(("install:flatpak:com.valvesoftware.Steam", "installing"), surface.local.history, "never shown as installing")

    def test_x86_device_names_its_own_cpu(self) -> None:
        dell = Device({"flatpak:org.example.ArmOnly": record("org.example.ArmOnly")}, set())
        dell.cycle(available=set(), arch="x86_64")
        self.assertEqual(dell.state("org.example.ArmOnly")["reason"], "No x86 version yet")

    def test_not_yet_is_looked_at_again_and_installs_when_a_build_appears(self) -> None:
        surface = Device({"flatpak:com.spotify.Client": record("com.spotify.Client")}, set())
        surface.cycle(available=set(), now=1_000_000)
        self.assertEqual(surface.cycle(available={"com.spotify.Client"}, now=1_000_000 + 60), [], "not every cycle")
        self.assertEqual(surface.cycle(available={"com.spotify.Client"}, now=1_000_000 + NOT_YET_RECHECK), ["com.spotify.Client"])
        self.assertEqual(surface.state("com.spotify.Client")["state"], "ready")

    def test_still_none_moves_the_next_look_on(self) -> None:
        surface = Device({"flatpak:com.spotify.Client": record("com.spotify.Client")}, set())
        surface.cycle(available=set(), now=1_000_000)
        surface.cycle(available=set(), now=1_000_000 + NOT_YET_RECHECK)
        self.assertEqual(surface.state("com.spotify.Client")["at"], 1_000_000 + NOT_YET_RECHECK)

    def test_an_old_x86_only_entry_is_looked_at_again(self) -> None:
        """Entries written before the watch (the Surface's 'x86 only' rows) are rechecked too."""
        surface = Device({"flatpak:org.projectluma.Write": record("org.projectluma.Write")}, set())
        surface.local.put("install:flatpak:org.projectluma.Write", {"state": "unavailable", "record": record("org.projectluma.Write"),
                                                                    "reason": "Not available for this device · x86 only", "at": 0})
        surface.cycle(available=set())
        self.assertEqual(surface.state("org.projectluma.Write")["reason"], "No ARM version yet", "migrated to the watched reason")

    def test_a_source_that_isnt_set_up_is_not_watched(self) -> None:
        surface = Device({"flatpak:org.example.Elsewhere": record("org.example.Elsewhere", url="https://repo.example/")}, set())
        surface.cycle(available={"org.example.Elsewhere"})
        state = surface.state("org.example.Elsewhere")
        self.assertEqual((state["state"], state["watch"]), ("unavailable", False))


class RemovalTests(unittest.TestCase):
    def test_removed_here_is_not_put_back(self) -> None:
        dell = Device({"flatpak:org.videolan.VLC": record("org.videolan.VLC")}, {"flatpak:org.videolan.VLC"})
        dell.cycle(available={"org.videolan.VLC"}, arch="x86_64")
        dell.installed.clear()                                      # the person removes VLC on this device
        self.assertEqual(dell.cycle(available={"org.videolan.VLC"}, arch="x86_64"), [])
        self.assertEqual(dell.state("org.videolan.VLC")["state"], "removed")
        self.assertEqual(dell.cycle(available={"org.videolan.VLC"}, arch="x86_64"), [], "stays removed")
        self.assertNotIn("org.videolan.VLC", dell.restore())

    def test_installing_it_again_by_hand_brings_it_back(self) -> None:
        dell = Device({"flatpak:org.videolan.VLC": record("org.videolan.VLC")}, {"flatpak:org.videolan.VLC"})
        dell.cycle(available={"org.videolan.VLC"}, arch="x86_64")
        dell.installed.clear()
        dell.cycle(available={"org.videolan.VLC"}, arch="x86_64")
        dell.installed.add("flatpak:org.videolan.VLC")
        dell.cycle(available={"org.videolan.VLC"}, arch="x86_64")
        self.assertEqual(dell.state("org.videolan.VLC")["state"], "ready")

    def test_an_unreadable_list_is_not_a_removal(self) -> None:
        dell = Device({"flatpak:org.videolan.VLC": record("org.videolan.VLC")}, {"flatpak:org.videolan.VLC"})
        dell.cycle(available={"org.videolan.VLC"}, arch="x86_64")
        dell.installed.clear()
        self.assertEqual(dell.cycle(available={"org.videolan.VLC"}, arch="x86_64", listable=frozenset()), [])
        self.assertEqual(dell.state("org.videolan.VLC")["state"], "ready")


class SameReleaseTests(unittest.TestCase):
    """Measured on the Surface and the Dell: the same release, built for each CPU seconds to minutes apart."""

    def test_same_version_other_cpu_is_not_newer(self) -> None:
        # Stremio 1.3.0: x86 commit 13:15:16, ARM commit 13:15:09.
        self.assertFalse(apps.newer_build({"version": "1.3.0", "version_date": 1763471716}, "1.3.0", 1763471709))

    def test_a_newer_release_is_newer(self) -> None:
        self.assertTrue(apps.newer_build({"version": "1.4.0", "version_date": 1763471716 + 86400}, "1.3.0", 1763471709))

    def test_a_head_without_a_version_gets_the_same_release_window(self) -> None:
        # Camera 0.1.5 from Luma's repository: x86 06:52:36, ARM 07:40:27 (and the other way round).
        self.assertFalse(apps.newer_build({"version_date": 1764053547}, "0.1.5", 1764053547 - 48 * 60))
        self.assertTrue(apps.newer_build({"version_date": 1764053547 + 2 * 86400}, "0.1.5", 1764053547))

    def test_no_dates_never_holds_back(self) -> None:
        self.assertFalse(apps.newer_build({"version": "2"}, "1", 0))

    def test_flatpak_info_gives_version_and_date(self) -> None:
        out = "        ID: org.videolan.VLC\n   Version: 3.0.24\n      Date: 2026-11-17 21:01:00 +0000\n"
        with unittest.mock.patch.object(apps, "_run", lambda *a, **k: SimpleNamespace(stdout=out)):
            version, date = apps.flatpak_build("org.videolan.VLC")
        self.assertEqual((version, date), ("3.0.24", 1794949260), "UTC as written, whatever this device's timezone")

    def test_the_date_does_not_depend_on_the_timezone(self) -> None:
        import os
        import time
        out = "   Version: 1.3.0\n      Date: 2026-11-18 13:15:09 +0000\n"
        seen = set()
        for zone in ("UTC", "America/New_York", "Europe/Berlin"):
            with unittest.mock.patch.dict(os.environ, {"TZ": zone}):
                time.tzset()
                with unittest.mock.patch.object(apps, "_run", lambda *a, **k: SimpleNamespace(stdout=out)):
                    seen.add(apps.flatpak_build("com.stremio.Stremio")[1])
        time.tzset()
        self.assertEqual(seen, {1795007709})


if __name__ == "__main__":
    unittest.main()
