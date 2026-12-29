# SPDX-License-Identifier: Apache-2.0
"""The dock between devices: one dock per group (computers, phones, tablets, TVs), apps a device doesn't have kept in
the list, islands on a device's own monitors kept there, and the per-device "Use the same dock" switch."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from test_sync import Base

try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio  # noqa: F401
except (ImportError, ValueError):
    gi = None

from luma_connect_sync import settings_sync  # noqa: E402
from luma_connect_sync.account import SyncStateError  # noqa: E402
from luma_connect_sync.sync import Sync  # noqa: E402

SCHEMAS = """<?xml version="1.0" encoding="UTF-8"?>
<schemalist>
  <schema id="org.gnome.shell" path="/org/gnome/shell/">
    <key name="favorite-apps" type="as"><default>['files.desktop', 'web.desktop']</default></key>
  </schema>
  <schema id="org.project_luma.shell-state" path="/org/project_luma/shell-state/">
    <key name="shelf-edge" type="s"><choices><choice value="bottom"/><choice value="top"/><choice value="left"/>
      <choice value="right"/></choices><default>'bottom'</default></key>
    <key name="shelf-padding" type="i"><range min="4" max="24"/><default>11</default></key>
    <key name="shelf-arrangement" type="aa{sv}"><default>[]</default></key>
    <key name="dock-folders-seen" type="a{sx}"><default>{}</default></key>
  </schema>
  <schema id="org.gnome.desktop.interface" path="/org/gnome/desktop/interface/">
    <key name="accent-color" type="s"><default>'blue'</default></key>
  </schema>
</schemalist>
"""

TABLES = [
    {"category": "dock", "schema": "org.gnome.shell", "keys": ["favorite-apps"]},
    {"category": "dock", "schema": "org.project_luma.shell-state", "keys": ["shelf-edge", "shelf-padding", "shelf-arrangement"]},
    {"category": "appearance", "across": True, "schema": "org.gnome.desktop.interface", "keys": ["accent-color"]},
]
FAVS = ("org.gnome.shell", "favorite-apps")
EDGE = ("org.project_luma.shell-state", "shelf-edge")
ARRANGEMENT = ("org.project_luma.shell-state", "shelf-arrangement")
DOCK = {"dock"}


class Backend(settings_sync.Backend):
    """GSettings in a keyfile, and the apps this device has (everything unless ``missing`` names it)."""

    def __init__(self, schema_dir: Path, keyfile: Path, missing: set[str] | None = None) -> None:
        super().__init__(schema_dir, keyfile)
        self.missing = missing or set()

    def has_app(self, app_id: str) -> bool:
        return app_id not in self.missing


@unittest.skipIf(gi is None or not shutil.which("glib-compile-schemas"), "needs PyGObject and glib-compile-schemas")
class DockSyncTests(Base):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = Path(tempfile.mkdtemp(prefix="lcs-dock-schemas-"))
        (cls.schemas / "test.gschema.xml").write_text(SCHEMAS)
        subprocess.run(["glib-compile-schemas", str(cls.schemas)], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.schemas, ignore_errors=True)

    def setUp(self) -> None:
        super().setUp()
        self.dell, self.surface = self.device("Dell"), self.device("Surface")
        pending = self.dell.account.begin_setup()
        self.dell.account.setup(pending.entropy)
        self.joined(self.dell, self.surface)
        # The Surface is ARM: no Discord, no Claude.
        self.sd = self.system(self.dell, "computer")
        self.ss = self.system(self.surface, "computer", missing={"discord.desktop", "claude.desktop"})

    def system(self, device, device_class: str, missing: set[str] | None = None, group: str = "") -> settings_sync.SystemSettings:
        backend = Backend(self.schemas, device.root / f"gsettings-{device_class}-{group}.ini", missing)
        env = {"LUMA_DOCK_GROUP": group} if group else {}
        with unittest.mock.patch.dict(os.environ, env):
            system = settings_sync.SystemSettings(device.engine, device.local, device.name, device_class, backend=backend,
                                                  home=device.root / "home", tables=TABLES)
        system.by_person = lambda _name: True       # every change here is the person's (the watcher tells on a device)
        return system

    @staticmethod
    def get(system, key) -> str:
        return system.backend.read(*key)[1]

    @staticmethod
    def put(system, key, kind: str, text: str) -> None:
        assert system.backend.write(*key, kind, text), (key, text)

    def favourites(self, system) -> list[str]:
        return system.backend.unpack("as", self.get(system, FAVS))

    def test_groups(self) -> None:
        self.assertEqual(settings_sync.dock_group("computer"), "computer")
        self.assertEqual(settings_sync.dock_group("tv"), "tv")
        with unittest.mock.patch.object(settings_sync, "MACHINE_INFO", Path("/nonexistent")), \
                unittest.mock.patch.object(settings_sync, "DMI_CHASSIS", Path("/nonexistent")), \
                tempfile.NamedTemporaryFile("wb") as tree:
            tree.write(b"handset\0")
            tree.flush()
            with unittest.mock.patch.object(settings_sync, "DEVICE_TREE_CHASSIS", Path(tree.name)):
                self.assertEqual(settings_sync.dock_group("handheld"), "phone")
            tree.seek(0)
            tree.write(b"tablet\0\0")
            tree.flush()
            with unittest.mock.patch.object(settings_sync, "DEVICE_TREE_CHASSIS", Path(tree.name)):
                self.assertEqual(settings_sync.dock_group("handheld"), "tablet")
        entry = settings_sync.Entry("org.gnome.shell", "favorite-apps", "dock", False, settings_sync.CLASSES)
        self.assertEqual(entry.zone("handheld", "tablet"), "settings-dock-tablet")

    def test_the_images_launcher_of_a_removed_app_is_not_the_app(self) -> None:
        backend = settings_sync.Backend(self.schemas, Path(self.schemas) / "has-app")
        with tempfile.TemporaryDirectory() as home, unittest.mock.patch.dict(os.environ, {"HOME": home}):
            program = Path(home) / "exports-bin-notes"
            entry = Path(home) / ".local/share/applications/org.example.Notes.desktop"
            entry.parent.mkdir(parents=True)
            entry.write_text(f"[Desktop Entry]\nType=Application\nName=Notes\nExec=sh\nTryExec={program}\n")
            self.assertFalse(backend.has_app(entry.name))
            program.write_text("#!/bin/sh\n")
            program.chmod(0o755)
            self.assertTrue(backend.has_app(entry.name))

    def test_a_removal_follows_within_the_group_and_nowhere_else(self) -> None:
        phone = self.device("FP6")
        self.joined(self.dell, phone)
        tv = self.device("Pi")
        self.joined(self.dell, tv)
        sp = self.system(phone, "handheld", group="phone")
        st = self.system(tv, "tv")
        self.put(self.sd, FAVS, "as", "['files.desktop', 'vlc.desktop', 'web.desktop']")
        self.put(sp, FAVS, "as", "['phone.desktop', 'messages.desktop']")
        self.put(st, FAVS, "as", "['tide.desktop']")
        for system in (self.sd, self.ss, sp, st):
            system.run(DOCK)
        self.assertEqual(self.favourites(self.ss), ["files.desktop", "vlc.desktop", "web.desktop"])
        # VLC removed on the Surface: gone from the Dell, the phone and the TV keep theirs.
        self.put(self.ss, FAVS, "as", "['files.desktop', 'web.desktop']")
        self.assertEqual(self.ss.run(DOCK)["sent"], 1)
        self.assertEqual(self.sd.run(DOCK)["applied"], 1)
        self.assertEqual(self.favourites(self.sd), ["files.desktop", "web.desktop"])
        self.assertEqual(sp.run(DOCK), {"sent": 0, "applied": 0, "skipped": 0})
        self.assertEqual(st.run(DOCK), {"sent": 0, "applied": 0, "skipped": 0})
        self.assertEqual(self.favourites(sp), ["phone.desktop", "messages.desktop"])
        self.assertEqual(self.favourites(st), ["tide.desktop"])
        # Position too.
        self.put(self.sd, EDGE, "s", "'left'")
        self.sd.run(DOCK)
        self.ss.run(DOCK)
        self.assertEqual(self.get(self.ss, EDGE), "'left'")
        sp.run(DOCK)
        self.assertEqual(self.get(sp, EDGE), "'bottom'")

    def test_apps_a_device_doesnt_have_stay_in_everyones_dock(self) -> None:
        """Seen 27 Nov: VLC unpinned on the ARM Surface also took Discord and Claude off the Dell, because the Shell
        writes back only the apps it has."""
        self.put(self.sd, FAVS, "as", "['files.desktop', 'discord.desktop', 'claude.desktop', 'vlc.desktop', 'web.desktop']")
        self.sd.run(DOCK)
        self.ss.run(DOCK)
        self.assertEqual(self.favourites(self.ss), ["files.desktop", "discord.desktop", "claude.desktop", "vlc.desktop", "web.desktop"],
                         "taken as the group has it; the Shell hides what isn't installed")
        # What the Shell writes when VLC is unpinned on the Surface: its own apps only.
        self.put(self.ss, FAVS, "as", "['files.desktop', 'web.desktop']")
        self.assertEqual(self.ss.run(DOCK)["sent"], 1)
        self.assertEqual(self.favourites(self.ss), ["files.desktop", "discord.desktop", "claude.desktop", "web.desktop"],
                         "kept here too, so they appear once installed")
        self.sd.run(DOCK)
        self.assertEqual(self.favourites(self.sd), ["files.desktop", "discord.desktop", "claude.desktop", "web.desktop"])
        self.assertEqual(self.ss.run(DOCK), {"sent": 0, "applied": 0, "skipped": 0}, "no echo")
        self.assertEqual(self.sd.run(DOCK), {"sent": 0, "applied": 0, "skipped": 0})
        # Removing an app the Surface has still removes it; adding one keeps the others.
        self.put(self.ss, FAVS, "as", "['web.desktop', 'files.desktop', 'notes.desktop']")
        self.ss.run(DOCK)
        self.sd.run(DOCK)
        self.assertEqual(self.favourites(self.sd), ["web.desktop", "files.desktop", "discord.desktop", "claude.desktop", "notes.desktop"])
        # The Dell removes Discord: gone everywhere.
        self.put(self.sd, FAVS, "as", "['web.desktop', 'files.desktop', 'claude.desktop', 'notes.desktop']")
        self.sd.run(DOCK)
        self.ss.run(DOCK)
        self.assertEqual(self.favourites(self.ss), ["web.desktop", "files.desktop", "claude.desktop", "notes.desktop"])

    def test_keep_missing_places(self) -> None:
        installed = lambda app: app not in {"x", "y"}   # noqa: E731
        self.assertEqual(settings_sync.keep_missing_apps(["a", "c"], ["x", "a", "b", "y", "c"], installed), ["x", "a", "y", "c"])
        self.assertEqual(settings_sync.keep_missing_apps(["c", "a"], ["a", "x", "c"], installed), ["c", "a", "x"])
        self.assertEqual(settings_sync.keep_missing_apps([], ["x"], installed), ["x"])

    def test_islands_on_a_devices_own_monitor_stay_there(self) -> None:
        own = ("[{'display': <'DP-1|DEL|U2723|123'>, 'edge': <'left'>, 'anchor': <'center'>, 'position': <0.5>, "
               "'islands': <['dock']>}, {'display': <''>, 'edge': <'bottom'>, 'anchor': <'center'>, 'position': <0.5>, "
               "'islands': <['clock']>}]")
        self.put(self.sd, ARRANGEMENT, "aa{sv}", own)
        self.sd.run(DOCK)
        self.ss.run(DOCK)
        surface = self.ss.backend.unpack("aa{sv}", self.get(self.ss, ARRANGEMENT))
        self.assertEqual([g["display"] for g in surface], [""], "the Dell's monitor isn't the Surface's")
        self.assertEqual(surface[0]["islands"], ["clock"])
        # The Surface moves the shared group to the top: the Dell's own monitor group stays.
        self.put(self.ss, ARRANGEMENT, "aa{sv}", "[{'display': <''>, 'edge': <'top'>, 'anchor': <'center'>, "
                                                 "'position': <0.5>, 'islands': <['clock']>}]")
        self.ss.run(DOCK)
        self.assertEqual(self.sd.run(DOCK)["applied"], 1)
        dell = self.sd.backend.unpack("aa{sv}", self.get(self.sd, ARRANGEMENT))
        self.assertEqual([(g["display"], g["edge"]) for g in dell], [("DP-1|DEL|U2723|123", "left"), ("", "top")])
        self.assertEqual(self.sd.run(DOCK), {"sent": 0, "applied": 0, "skipped": 0})

    def test_what_was_synced_as_settings_carries_over(self) -> None:
        """Before groups the dock keys were "settings" between computers: the first dock pass changes nothing visible."""
        favs = "['files.desktop', 'web.desktop']"
        self.put(self.sd, FAVS, "as", favs)
        self.put(self.ss, FAVS, "as", favs)
        for device in (self.dell, self.surface):
            device.local.put("setting:settings:org.gnome.shell/favorite-apps", {"v": favs, "c": [1, 0, "x"]})
        self.sd.run(DOCK)
        self.assertEqual(self.ss.run(DOCK)["applied"], 0)
        self.assertEqual(self.dell.local.get("setting:dock:org.gnome.shell/favorite-apps")["v"], favs)

    def sync_for(self, device, system) -> Sync:
        sync = Sync.__new__(Sync)
        sync.local, sync.engine, sync.account, sync.hub = device.local, device.engine, device.account, device.hub
        sync.system_settings, sync.device_class, sync.events = system, system.device_class, []
        return sync

    def test_a_device_can_keep_its_own_dock_and_rejoin(self) -> None:
        self.put(self.sd, FAVS, "as", "['files.desktop', 'web.desktop']")
        self.sd.run(DOCK)
        self.ss.run(DOCK)
        surface = self.sync_for(self.surface, self.ss)
        self.assertTrue(surface.settings()["categories"]["dock"], "on by default")
        surface.set_dock(False)
        on_surface = lambda: surface._setting_categories() & DOCK   # noqa: E731
        # Off: the Surface's changes stay here, the Dell's don't arrive.
        self.put(self.ss, FAVS, "as", "['web.desktop']")
        self.ss.run(on_surface())
        self.put(self.sd, EDGE, "s", "'top'")
        self.sd.run(DOCK)
        self.assertEqual(self.ss.run(on_surface()), {"sent": 0, "applied": 0, "skipped": 0})
        self.assertEqual(self.get(self.ss, EDGE), "'bottom'")
        self.sd.run(DOCK)
        self.assertEqual(self.favourites(self.sd), ["files.desktop", "web.desktop"])
        info = surface.dock()
        self.assertEqual((info["group"], info["on"], info["differs"]), ("computer", False, True))
        self.assertEqual(info["label"], "Use the same dock as your other computers")
        # Back on: the docks differ, so it asks.
        with self.assertRaises(SyncStateError) as raised:
            surface.set_dock(True)
        self.assertEqual(raised.exception.code, "dock_choice")
        surface.set_dock(True, keep="device")
        self.ss.run(on_surface())
        self.sd.run(DOCK)
        self.assertEqual(self.favourites(self.sd), ["web.desktop"], "this dock went to the group")
        self.assertEqual(self.get(self.sd, EDGE), "'bottom'")
        # Off and on again, keeping the group's this time.
        surface.set_dock(False)
        self.put(self.ss, EDGE, "s", "'right'")
        surface.set_dock(True, keep="group")
        self.ss.run(on_surface())
        self.assertEqual(self.get(self.ss, EDGE), "'bottom'")
        self.assertEqual(self.sd.run(DOCK), {"sent": 0, "applied": 0, "skipped": 0})

    def test_the_dell_can_keep_its_own_too(self) -> None:
        self.sd.run(DOCK)
        self.ss.run(DOCK)
        dell = self.sync_for(self.dell, self.sd)
        dell.set_dock(False)
        self.put(self.ss, EDGE, "s", "'left'")
        self.ss.run(DOCK)
        self.assertEqual(self.sd.run(dell._setting_categories() & DOCK), {"sent": 0, "applied": 0, "skipped": 0})
        self.assertEqual(self.get(self.sd, EDGE), "'bottom'")
        dell.set_dock(True, keep="group")
        self.sd.run(dell._setting_categories() & DOCK)
        self.assertEqual(self.get(self.sd, EDGE), "'left'")


class DockWordsTests(unittest.TestCase):
    def test_every_settings_category_has_words_for_the_undo_notice(self) -> None:
        """The notice for a pass that changed what you see names its categories (settings_choice.WORDS, sorted by it):
        a category without words there would stop the pass."""
        try:
            from luma_connect_sync import settings_choice
        except ImportError:
            self.skipTest("no undo notice in this tree")
        for category in settings_sync.CATEGORIES:
            self.assertIn(category, settings_choice.WORDS)


if __name__ == "__main__":
    unittest.main()
