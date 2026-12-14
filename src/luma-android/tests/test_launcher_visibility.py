# SPDX-License-Identifier: Apache-2.0
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_android.engine import WaydroidEngine

# What Waydroid 1.6 writes for an app from the Android image.
SYSTEM_APP = """[Desktop Entry]
Type=Application
Name=Calculator
Exec=waydroid app launch com.android.calculator2
Categories=X-WayDroid-App;
Actions=app-settings;
NoDisplay=true

[Desktop Action app-settings]
Name=App Settings
Exec=waydroid app intent android.settings.APPLICATION_DETAILS_SETTINGS package:com.android.calculator2
"""
PACKAGE = "com.android.calculator2"


class LauncherVisibility(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = mock.patch.dict(os.environ, {"XDG_DATA_HOME": temporary.name})
        environment.start()
        self.addCleanup(environment.stop)
        applications = Path(temporary.name) / "applications"
        applications.mkdir()
        self.launcher = applications / f"waydroid.{PACKAGE}.desktop"
        self.launcher.write_text(SYSTEM_APP)
        self.engine = WaydroidEngine()
        installed = mock.patch.object(
            self.engine, "_installed_packages_if_available", return_value={PACKAGE})
        installed.start()
        self.addCleanup(installed.stop)

    def main_entry(self):
        return self.launcher.read_text().split("\n[Desktop Action", 1)[0].splitlines()

    def test_image_apps_are_shown_in_the_app_grid(self):
        self.engine.synchronize_launchers()
        self.assertIn("NoDisplay=false", self.main_entry())
        self.assertNotIn("NoDisplay=true", self.main_entry())
        self.assertFalse(self.engine.launcher_hidden(PACKAGE))

    def test_a_hidden_app_stays_hidden_after_synchronizing(self):
        self.engine.synchronize_launchers()
        self.engine.set_launcher_hidden(PACKAGE, True)
        self.engine.synchronize_launchers()
        entry = self.main_entry()
        self.assertIn("NoDisplay=true", entry)
        self.assertIn("X-Luma-Hidden=true", entry)
        self.assertEqual(sum(line.startswith("NoDisplay=") for line in entry), 1)
        self.assertTrue(self.engine.launcher_hidden(PACKAGE))

    def test_showing_it_again_clears_the_choice(self):
        self.engine.set_launcher_hidden(PACKAGE, True)
        self.engine.set_launcher_hidden(PACKAGE, False)
        self.engine.synchronize_launchers()
        entry = self.main_entry()
        self.assertIn("NoDisplay=false", entry)
        self.assertFalse(any(line.startswith("X-Luma-Hidden") for line in entry))

    def test_the_action_section_is_left_alone(self):
        self.engine.set_launcher_hidden(PACKAGE, True)
        action = self.launcher.read_text().split("\n[Desktop Action app-settings]", 1)[1]
        self.assertNotIn("NoDisplay", action)
        self.assertIn("Name=App Settings", action)

    def test_an_installed_app_without_the_key_gets_it(self):
        self.launcher.write_text(SYSTEM_APP.replace("NoDisplay=true\n", ""))
        self.engine.synchronize_launchers()
        self.assertIn("NoDisplay=false", self.main_entry())

    def test_package_names_are_validated(self):
        from luma_android.errors import LumaAndroidError
        with self.assertRaises(LumaAndroidError):
            self.engine.set_launcher_hidden("../../evil", True)


if __name__ == "__main__":
    unittest.main()
