# SPDX-License-Identifier: Apache-2.0
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import first_party
from luma_installer.app_permissions import MemoryStore


class FirstPartyTests(unittest.TestCase):
    def test_listed_and_installed_by_luma(self):
        with mock.patch("luma_installer.flatpak_guard.luma_origin", return_value=True):
            for app in ("org.gnome.Nautilus", "com.rhyme.viola", "io.luma.Monitor", "org.projectluma.Notes"):
                self.assertTrue(first_party.is_first_party(app), app)
            # The luma remote also carries reviewed third-party apps, and a Luma-like name is not enough.
            for app in ("org.example.Chat", "org.projectluma.Unlisted", "", None):
                self.assertFalse(first_party.is_first_party(app), app)
        with mock.patch("luma_installer.flatpak_guard.luma_origin", return_value=False):
            self.assertFalse(first_party.is_first_party("org.gnome.Nautilus"))
            # A native host build found in system locations by its caller.
            self.assertTrue(first_party.is_first_party("org.projectluma.Messages", flatpak=False))
            self.assertFalse(first_party.is_first_party("org.example.Chat", flatpak=False))

    def test_grant_is_idempotent_and_replaces_an_earlier_refusal(self):
        store = MemoryStore()
        store.set("background", "background", "org.gnome.Nautilus", ["no"])
        store.set("devices", "camera", "org.example.Chat", ["no"])
        changed = first_party.grant(["org.gnome.Nautilus", "org.projectluma.Camera", "org.example.Chat"], store)
        self.assertIn(("background", "background", "org.gnome.Nautilus"), changed)
        self.assertNotIn("org.example.Chat", {app for _table, _entry, app in changed})
        for table, entry, value in first_party.GRANTS:
            rows = store.lookup(table, entry)
            self.assertEqual(rows["org.gnome.Nautilus"], list(value))
            self.assertEqual(rows["org.projectluma.Camera"], list(value))
        self.assertEqual(store.lookup("devices", "camera")["org.example.Chat"], ["no"])
        self.assertEqual(first_party.grant(["org.gnome.Nautilus", "org.projectluma.Camera"], store), [])

    def test_location_grant_keeps_the_portals_last_use(self):
        store = MemoryStore()
        store.set("location", "location", "org.projectluma.Weather", ["yes"])
        first_party.grant(["org.projectluma.Weather"], store)
        self.assertEqual(store.lookup("location", "location")["org.projectluma.Weather"], ["EXACT", "0"])
        store.set("location", "location", "org.projectluma.Weather", ["EXACT", "1796000000"])
        self.assertEqual(first_party.grant(["org.projectluma.Weather"], store), [])
        store.set("location", "location", "org.projectluma.Weather", ["NONE", "1796000000"])
        self.assertEqual(first_party.grant(["org.projectluma.Weather"], store),
                         [("location", "location", "org.projectluma.Weather")])

    def test_host_service_layers_granted_by_the_unit_the_system_installed(self):
        with tempfile.TemporaryDirectory() as folder:
            units = Path(folder)
            self.assertEqual(first_party.host_services((units,)), [])
            (units / "prairie-phone-daemon.service").write_text("[Service]\n")
            self.assertEqual(first_party.host_services((units,)), ["prairie-phone-daemon"])
        store = MemoryStore()
        store.set("luma", "display-over-apps", "prairie-phone-daemon", ["-overlay", "asked-overlay@5", "panel"])
        store.set("luma", "display-over-apps", "org.example.Bar", ["-overlay"])
        changed = first_party.grant_layers(["prairie-phone-daemon", "org.example.Bar"], store)
        self.assertEqual(changed, [("luma", "display-over-apps", "prairie-phone-daemon")])
        rows = store.lookup("luma", "display-over-apps")
        self.assertEqual(sorted(rows["prairie-phone-daemon"]), ["asked-overlay@5", "keyboard", "overlay", "panel"])
        self.assertEqual(rows["org.example.Bar"], ["-overlay"])
        self.assertEqual(first_party.grant_layers(["prairie-phone-daemon"], store), [])

    def test_installed_lists_only_lumas_own(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for app in ("org.gnome.Nautilus", "org.projectluma.Notes", "org.example.Chat"):
                (root / "app" / app).mkdir(parents=True)
            with mock.patch("luma_installer.flatpak_guard.luma_origin",
                            side_effect=lambda app, data_home=None, base=None: app != "org.projectluma.Notes"):
                self.assertEqual(first_party.installed(installation=root), ["org.gnome.Nautilus"])

    def test_grant_installed_never_raises(self):
        class Broken:
            def lookup(self, *_args):
                raise OSError("no session bus")
        with (mock.patch.object(first_party, "installed", return_value=["org.gnome.Nautilus"]),
              mock.patch.object(first_party, "host_services", return_value=[])):
            self.assertEqual(first_party.grant_installed(Broken()), [])

    def test_grant_installed_repairs_and_grants(self):
        store = MemoryStore()
        store.set("location", "location", "org.example.Map", ["yes"])
        with (mock.patch.object(first_party, "installed", return_value=["org.projectluma.Weather"]),
              mock.patch.object(first_party, "host_services", return_value=["prairie-phone-daemon"])):
            changed = first_party.grant_installed(store)
        self.assertIn(("location", "location", "org.example.Map"), changed)
        self.assertIn(("location", "location", "org.projectluma.Weather"), changed)
        self.assertIn(("luma", "display-over-apps", "prairie-phone-daemon"), changed)
        self.assertEqual(store.lookup("location", "location")["org.example.Map"], ["EXACT", "0"])


if __name__ == "__main__":
    unittest.main()
