# SPDX-License-Identifier: Apache-2.0
"""The apps zone is a union nobody deletes from; each device's presence list retires apps no device has any more."""
from __future__ import annotations

import unittest
import unittest.mock
from types import SimpleNamespace

from luma_connect_sync import apps
from luma_connect_sync.sync import PRESENCE, Sync

FLATHUB = "https://dl.flathub.org/repo"


def record(app: str, device: str) -> dict:
    return {"kind": "flatpak", "id": app, "branch": "stable", "remote": "flathub", "url": FLATHUB, "hold": False,
            "class": "computer", "from": device}


class Zone:
    """The apps zone as the engine shows it: name -> (version, value, writer)."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[int, object, str]] = {}

    def put(self, name: str, value, writer: str) -> None:
        version = self.rows.get(name, (0, None, ""))[0] + 1
        self.rows[name] = (version, value, writer)


class Local:
    def __init__(self) -> None:
        self.kv: dict = {}

    def get(self, key, default=None):
        return self.kv.get(key, default)

    def put(self, key, value) -> None:
        self.kv[key] = value


class Device:
    def __init__(self, device: str, zone: Zone, members: set[str] | None, installed: set[str]) -> None:
        self.zone, self.members, self.installed, self.local = zone, members, installed, Local()
        self.hub, self.device_class, self.saves = SimpleNamespace(device=device), "computer", []

        def save(_label, name, value):
            self.saves.append(name)
            zone.put(name, value, device)
            return True, value
        self.engine = SimpleNamespace(fetch=lambda _zone: None, save=save, all=lambda _zone: dict(zone.rows))
        self.emit = lambda *a: None
        self.appdata = SimpleNamespace(info=lambda _app: {})
        self._same = Sync._same
        self._install_state = lambda *a, **k: Sync._install_state(self, *a, **k)
        self._publish_presence = lambda *a: Sync._publish_presence(self, *a)
        self._apps_in_use = lambda records: Sync._apps_in_use(self, records)
        self._member_devices = lambda: None if self.members is None else set(self.members)
        self._kv_prefix = lambda prefix: {k: v for k, v in self.local.kv.items() if k.startswith(prefix)}
        self.settings = lambda: {"apps_follow": "on"}
        for method in ("_send_targets", "_targets", "_offer_used", "_kept_removed", "_android_instead", "_take_used"):
            setattr(self, method, getattr(Sync, method).__get__(self))

    def cycle(self) -> list[str]:
        done: list[str] = []
        mine = {name: record(name.split(":", 1)[1], self.hub.device) for name in self.installed}

        def install(value):
            done.append(value["id"])
            self.installed.add(f"flatpak:{value['id']}")
        with unittest.mock.patch.object(apps, "local_records", lambda *_a: dict(mine)), \
                unittest.mock.patch.object(apps, "installed_names", lambda: set(self.installed)), \
                unittest.mock.patch.object(apps, "listable_kinds", lambda: {"flatpak", "store"}), \
                unittest.mock.patch.object(apps, "image_apps", lambda: set()), \
                unittest.mock.patch.object(apps, "check", lambda _value: None), \
                unittest.mock.patch.object(apps, "install", install), \
                unittest.mock.patch("luma_connect_sync.apps_used.local_records", lambda *_a: {}), \
                unittest.mock.patch("luma_connect_sync.apps_used.present", lambda: set()):
            Sync.sync_apps(self)
        return done

    def state(self, app: str) -> dict:
        return self.local.get(f"install:flatpak:{app}", {})


class PresenceTests(unittest.TestCase):
    def test_a_device_lists_its_own_apps_once(self) -> None:
        zone = Zone()
        dell = Device("dell", zone, {"dell"}, {"flatpak:org.videolan.VLC"})
        dell.cycle()
        self.assertEqual(zone.rows[PRESENCE + "dell"][1], {"apps": ["flatpak:org.videolan.VLC"], "app_data": 3})
        dell.saves.clear()
        dell.cycle()
        self.assertEqual(dell.saves, [], "an unchanged list isn't written again")

    def test_a_newcomer_installs_only_apps_a_current_device_has(self) -> None:
        zone = Zone()
        dell = Device("dell", zone, {"dell", "surface", "new"}, {"flatpak:org.videolan.VLC", "flatpak:org.gimp.GIMP"})
        dell.cycle()
        dell.installed.discard("flatpak:org.gimp.GIMP")       # removed on the only device that had it
        dell.cycle()
        new = Device("new", zone, {"dell", "surface", "new"}, set())
        self.assertEqual(new.cycle(), ["org.videolan.VLC"])
        self.assertEqual(new.state("org.gimp.GIMP")["state"], "offered")
        self.assertTrue(new.state("org.gimp.GIMP")["previous"])

    def test_a_removed_device_no_longer_keeps_its_apps_alive(self) -> None:
        zone = Zone()
        old = Device("thinkpad", zone, {"thinkpad"}, {"flatpak:com.example.Old"})
        old.cycle()
        new = Device("new", zone, {"new"}, set())            # the ThinkPad left the account
        self.assertEqual(new.cycle(), [])
        self.assertEqual(new.state("com.example.Old")["state"], "offered")

    def test_an_app_comes_back_when_a_device_has_it_again(self) -> None:
        zone = Zone()
        members = {"dell", "new"}
        dell = Device("dell", zone, members, {"flatpak:org.gimp.GIMP"})
        dell.cycle()
        dell.installed.clear()
        dell.installed.add("flatpak:org.videolan.VLC")       # not every app at once: a real removal
        dell.cycle()
        new = Device("new", zone, members, set())
        self.assertEqual(new.cycle(), ["org.videolan.VLC"])
        dell.installed.add("flatpak:org.gimp.GIMP")
        dell.cycle()
        self.assertEqual(new.cycle(), ["org.gimp.GIMP"])

    def test_whether_a_device_has_an_older_luma(self) -> None:
        zone = Zone()
        dell, tab = Device("dell", zone, {"dell", "tab"}, set()), Device("tab", zone, {"dell", "tab"}, set())
        dell.cycle()
        dell.account, dell.appdata.now = SimpleNamespace(state=lambda fresh: {}), lambda: 0
        self.assertTrue(Sync._older_luma(dell), "nothing is known of the other one")
        zone.put(PRESENCE + "tab", {"apps": []}, "tab")
        self.assertTrue(Sync._older_luma(dell))
        tab.cycle()
        self.assertFalse(Sync._older_luma(dell))

        dell.members.add("lost")
        rows = {"dell": {}, "tab": {}, "lost": {"last_seen_at": 911 * 86400_000}}
        dell.appdata = SimpleNamespace(now=lambda: 1000 * 86400)
        dell.account = SimpleNamespace(state=lambda fresh: {"devices": [{"device": name, "state": "member", **row} for name, row in rows.items()]})
        self.assertTrue(Sync._older_luma(dell))
        rows["lost"]["last_seen_at"] = 909 * 86400_000
        self.assertFalse(Sync._older_luma(dell), "not seen for 90 days: it doesn't keep the old place for ever")
        rows["lost"] = {}
        self.assertTrue(Sync._older_luma(dell), "when it was last seen isn't known")

    def test_an_older_device_without_presence_still_counts_by_its_records(self) -> None:
        zone = Zone()
        zone.put("flatpak:org.videolan.VLC", record("org.videolan.VLC", "older"), "older")
        new = Device("new", zone, {"older", "new"}, set())
        self.assertEqual(new.cycle(), ["org.videolan.VLC"])

    def test_a_list_written_by_another_device_is_ignored(self) -> None:
        zone = Zone()
        zone.put("flatpak:com.example.Bad", record("com.example.Bad", "gone"), "gone")
        zone.put(PRESENCE + "dell", {"apps": ["flatpak:com.example.Bad"]}, "intruder")
        new = Device("new", zone, {"dell", "new"}, set())
        self.assertEqual(new.cycle(), [])

    def test_unknown_members_retire_nothing(self) -> None:
        zone = Zone()
        zone.put("flatpak:org.videolan.VLC", record("org.videolan.VLC", "gone"), "gone")
        new = Device("new", zone, None, set())
        self.assertEqual(new.cycle(), ["org.videolan.VLC"])

    def test_everything_gone_at_once_keeps_the_old_list(self) -> None:
        zone = Zone()
        dell = Device("dell", zone, {"dell"}, {"flatpak:a.b.One", "flatpak:a.b.Two"})
        dell.cycle()
        dell.installed.clear()                                 # an installation that couldn't be read
        dell.cycle()
        self.assertEqual(zone.rows[PRESENCE + "dell"][1]["apps"], ["flatpak:a.b.One", "flatpak:a.b.Two"])

    def test_presence_records_are_not_apps(self) -> None:
        zone = Zone()
        Device("dell", zone, {"dell", "new"}, {"flatpak:org.videolan.VLC"}).cycle()
        new = Device("new", zone, {"dell", "new"}, set())
        new.cycle()
        self.assertFalse(any(key.startswith("install:" + PRESENCE) for key in new.local.kv))


class UpdateAskTests(unittest.TestCase):
    """Newer data waits for the app to update; Sync asks Depot to look, now and then, never for a held app."""

    def fake(self, held: set[str]):
        info: dict[str, dict] = {}
        device = SimpleNamespace(local=Local(), emitted=[], asked=[])
        device.emit = lambda *a: device.emitted.append(a)
        device.appdata = SimpleNamespace(info=lambda app: info.get(app, {}),
                                         set_info=lambda app, **values: info.setdefault(app, {}).update(values))
        self.patches = [unittest.mock.patch.object(apps, "masked", lambda: set(held)),
                        unittest.mock.patch.object(apps, "request_updates", lambda: device.asked.append(1) or True)]
        for patch in self.patches:
            patch.start()
        self.addCleanup(lambda: [patch.stop() for patch in self.patches])
        return device

    def test_asks_once_in_a_while(self) -> None:
        device = self.fake(set())
        with unittest.mock.patch("luma_connect_sync.sync.time.time", lambda: 1_000_000):
            Sync._ask_for_update(device, "org.videolan.VLC", "flatpak")
            Sync._ask_for_update(device, "org.videolan.VLC", "flatpak")
        self.assertEqual(len(device.asked), 1)
        with unittest.mock.patch("luma_connect_sync.sync.time.time", lambda: 1_000_000 + 7 * 3600):
            Sync._ask_for_update(device, "org.videolan.VLC", "flatpak")
        self.assertEqual(len(device.asked), 2)

    def test_a_held_app_is_left_and_says_so(self) -> None:
        device = self.fake({"org.videolan.VLC"})
        Sync._ask_for_update(device, "org.videolan.VLC", "flatpak")
        self.assertEqual(device.asked, [])
        self.assertTrue(device.appdata.info("org.videolan.VLC")["held"])

    def test_store_apps_are_not_asked_about(self) -> None:
        device = self.fake(set())
        Sync._ask_for_update(device, "store-app", "store")
        self.assertEqual(device.asked, [])

    def test_restore_row_says_why_it_waits(self) -> None:
        installs = {"install:flatpak:org.videolan.VLC": {"state": "ready", "id": "org.videolan.VLC", "name": "VLC",
                                                         "kind": "flatpak", "reason": "", "record": {"from": "dell"}}}
        for held, words in ((False, "Waiting for an update"), (True, "Held at this version")):
            fake = SimpleNamespace(_kv_prefix=lambda _prefix: installs,
                                   appdata=SimpleNamespace(info=lambda _app: {"state": "waiting_update", "held": held}))
            row = Sync.restore(fake)[0]
            self.assertEqual((row["state"], row["reason"]), ("waiting", words))


if __name__ == "__main__":
    unittest.main()
