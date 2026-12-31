# SPDX-License-Identifier: Apache-2.0
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_android.engine import WaydroidEngine, packages_the_person_added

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
        self.app_root = Path(temporary.name) / "home/.local/share/waydroid/data/app"
        self.app_root.mkdir(parents=True)
        home = mock.patch("pathlib.Path.home", return_value=Path(temporary.name) / "home")
        home.start()
        self.addCleanup(home.stop)
        self.engine = WaydroidEngine()
        installed = mock.patch.object(
            self.engine, "_installed_packages_if_available", return_value={PACKAGE})
        installed.start()
        self.addCleanup(installed.stop)

    def main_entry(self):
        return self.launcher.read_text().split("\n[Desktop Action", 1)[0].splitlines()

    def add_app(self, package):
        """An app the person installed: Android's record and Waydroid's launcher."""
        (self.app_root / "~~r4nd0m==" / f"{package}-x1y2==").mkdir(parents=True)
        self.launcher = self.launcher.parent / f"waydroid.{package}.desktop"
        self.launcher.write_text(
            SYSTEM_APP.replace(PACKAGE, package).replace("NoDisplay=true\n", ""))
        self.engine._installed_packages_if_available.return_value = {PACKAGE, package}

    def test_image_apps_stay_out_of_the_app_grid(self):
        self.engine.synchronize_launchers()
        self.assertIn("NoDisplay=true", self.main_entry())
        self.assertNotIn("NoDisplay=false", self.main_entry())
        self.assertTrue(self.engine.launcher_hidden(PACKAGE))

    def test_an_image_app_unknown_to_waydroid_is_hidden_too(self):
        self.launcher.write_text(SYSTEM_APP.replace("NoDisplay=true\n", ""))
        self.engine.synchronize_launchers()
        self.assertIn("NoDisplay=true", self.main_entry())

    def test_an_update_hides_image_apps_an_earlier_luma_showed(self):
        # What 1.luma.123 and 1.luma.124 left behind, with Android not running.
        self.engine._installed_packages_if_available.return_value = None
        self.launcher.write_text(SYSTEM_APP.replace(
            "NoDisplay=true", "NoDisplay=false").replace(
            "[Desktop Entry]\n", "[Desktop Entry]\nX-Luma-Android=true\n", 1))
        self.engine.synchronize_launchers()
        entry = self.main_entry()
        self.assertIn("NoDisplay=true", entry)
        self.assertNotIn("NoDisplay=false", entry)
        self.assertTrue(self.launcher.is_file())

    def test_an_app_the_person_installed_is_shown(self):
        for package in ("org.example.App", "com.android.chrome"):
            with self.subTest(package=package):
                self.add_app(package)
                self.engine.synchronize_launchers()
                self.assertIn("NoDisplay=false", self.main_entry())
                self.assertFalse(self.engine.launcher_hidden(package))

    def test_no_record_from_android_never_hides_an_installed_app(self):
        # Android's data can belong to another host user. Root reads anything,
        # so take the record away instead of its permissions.
        self.add_app("org.example.App")
        for error in (PermissionError, FileNotFoundError):
            with self.subTest(error=error.__name__), \
                    mock.patch("luma_android.engine.os.listdir", side_effect=error):
                self.assertIsNone(packages_the_person_added())
                self.engine.synchronize_launchers()
            self.assertIn("NoDisplay=false", self.main_entry())
            image_app = self.launcher.parent / f"waydroid.{PACKAGE}.desktop"
            self.assertIn("NoDisplay=true", image_app.read_text().splitlines())

    def test_an_image_app_shown_by_hand_stays_shown(self):
        self.engine.synchronize_launchers()
        self.engine.set_launcher_hidden(PACKAGE, False)
        self.engine.synchronize_launchers()
        self.assertIn("NoDisplay=false", self.main_entry())
        self.assertFalse(self.engine.launcher_hidden(PACKAGE))
        self.engine.set_launcher_hidden(PACKAGE, True)
        self.engine.synchronize_launchers()
        self.assertIn("NoDisplay=true", self.main_entry())
        self.assertNotIn("X-Luma-Shown=true", self.main_entry())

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

    def test_the_broker_can_write_launchers_in_a_new_account(self):
        # ReadWritePaths= skips a directory that does not exist yet.
        unit = (Path(__file__).parents[1] / "data" / "luma-android.service").read_text().splitlines()
        self.assertIn("ExecStartPre=+/usr/bin/mkdir -p %h/.local/share/applications", unit)

    def test_package_names_are_validated(self):
        from luma_android.errors import LumaAndroidError
        with self.assertRaises(LumaAndroidError):
            self.engine.set_launcher_hidden("../../evil", True)


if __name__ == "__main__":
    unittest.main()
