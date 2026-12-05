import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from luma_installer import format_handlers
from luma_installer.errors import InstallerError


class FormatHandlers(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.available = self.root / "available"
        self.available.mkdir()
        environment = patch.dict(os.environ, {"LUMA_APP_FORMAT_HANDLERS": str(self.root / "active"),
                                              "LUMA_APP_FORMAT_HANDLERS_AVAILABLE": str(self.available)})
        (self.root / "active").mkdir()
        environment.start()
        self.addCleanup(environment.stop)

    def drop_in(self, name, directory=None, **values):
        data = {"kind": "android", "name": "Android", "module": "luma_android.app_format",
                "desktop_prefix": "waydroid.", **values}
        ((directory or self.root / "active") / name).write_text(json.dumps(data))

    def test_no_drop_in_is_inert_and_names_the_mod(self):
        self.assertEqual(format_handlers.handlers(), {})
        self.assertIsNone(format_handlers.owner_of_desktop_id("waydroid.org.example.App.desktop"))
        with self.assertRaisesRegex(InstallerError, "Android on Luma isn't installed. Get it in Depot → Mods"):
            format_handlers.require("android")
        with self.assertRaisesRegex(InstallerError, "No installed Mod opens this kind of app"):
            format_handlers.require("other")

    def test_drop_in_registers_a_kind(self):
        self.drop_in("android.json")
        handler = format_handlers.require("android")
        self.assertEqual((handler.name, handler.mod), ("Android", "Android"))
        self.assertEqual(format_handlers.owner_of_desktop_id("waydroid.org.example.App.desktop").kind, "android")
        self.assertIsNone(format_handlers.owner_of_desktop_id("org.example.App.desktop"))

    def test_malformed_or_misnamed_drop_ins_are_ignored(self):
        self.drop_in("windows.json")  # file name must be the kind
        self.drop_in("bad.json", kind="bad", module="not a module")
        (self.root / "active" / "broken.json").write_text("{")
        self.assertEqual(format_handlers.handlers(), {})

    def test_a_missing_module_says_to_reinstall_the_mod(self):
        self.drop_in("android.json", module="luma_absent_mod.handler")
        with self.assertRaisesRegex(InstallerError, "not installed completely"):
            format_handlers.require("android").module()

    def test_a_turned_off_built_in_mod_names_itself_and_its_kept_launchers(self):
        self.drop_in("android.json", self.available, mod="Android on Luma")
        self.assertEqual(format_handlers.handlers(), {})
        self.assertEqual(list(format_handlers.inactive_handlers()), ["android"])
        with self.assertRaisesRegex(InstallerError, "Android on Luma isn't installed"):
            format_handlers.require("android")
        apps = self.root / "applications"
        apps.mkdir()
        (apps / "waydroid.org.example.Kept.desktop").write_text("[Desktop Entry]\nName=Kept\n")
        (apps / "org.example.Native.desktop").write_text("[Desktop Entry]\nName=Native\n")
        found = format_handlers.kept_launchers(apps)
        self.assertEqual([(h.kind, p.name) for h, p in found], [("android", "waydroid.org.example.Kept.desktop")])
        self.drop_in("android.json")  # merged again: active, nothing kept
        self.assertEqual(format_handlers.inactive_handlers(), {})
        self.assertEqual(format_handlers.kept_launchers(apps), [])


if __name__ == "__main__":
    unittest.main()
