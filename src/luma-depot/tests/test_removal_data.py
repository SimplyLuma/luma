# SPDX-License-Identifier: Apache-2.0
"""The new data-removal option cannot delete before a complete backup."""

from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from luma_depot.removal_data import backup_private_data, private_data_path, remove_backed_up_data


class RemovalDataTest(unittest.TestCase):
    def remove(self, keep_data, *, close=None, workflow=None, cleanup=None):
        """Depot's Remove with everything around it recorded: the calls in order, and the result."""
        from luma_depot import native
        from luma_depot.providers import ProviderError, Result

        provider = native.NativeInstallation()
        entry = SimpleNamespace(source_id="org.example.App", name="Example")
        ref = Mock()
        ref.get_name.return_value = "org.example.App"
        ref.get_appdata_version.return_value = "1.0"
        ref.get_origin.return_value = "flathub"
        ref.format_ref.return_value = "app/org.example.App/x86_64/beta"
        installation = Mock()
        installation.get_is_user.return_value = False
        results, order = [], []

        def run_synchronously(work, callback, _cancellable=None):
            try:
                callback(Result(value=work()))
            except ProviderError as error:
                callback(Result(error=error))

        def step(name, effect=None):
            def called(*args, **_kwargs):
                order.append((name, args[0]["flatpak_id"]) if name in ("close", "remove") else name)
                if name == "remove":  # this branch, when another is installed too
                    self.assertEqual(args[0]["flatpak_ref"], "app/org.example.App/x86_64/beta")
                if effect is not None:
                    raise effect
                return Path("/tmp/depot-test-backup") if name == "backup" else None
            return called

        with (patch.object(provider, "_channel_entry", return_value=None),
              patch.object(provider, "_entry", return_value=entry),
              patch.object(provider, "_event") as event,
              patch.object(native, "installed_flatpak_refs", return_value={entry.source_id: (installation, ref)}),
              patch.object(native, "run_async", side_effect=run_synchronously),
              patch("luma_installer.desktop.write_record"),
              patch("luma_installer.depot_errors.journal"),
              patch("luma_installer.running_app.close", side_effect=step("close", close)),
              patch("luma_installer.workflow.remove", side_effect=step("remove", workflow)),
              patch("luma_depot.removal_data.backup_private_data", side_effect=step("backup")),
              patch("luma_depot.removal_data.remove_backed_up_data", side_effect=step("cleanup", cleanup))):
            provider.remove(entry.source_id, keep_data=keep_data, callback=results.append)
        return order, results[0], event

    def test_provider_reports_partial_success_after_flatpak_removal(self):
        order, result, event = self.remove(False, cleanup=OSError("private data is busy"))
        self.assertEqual(order, [("close", "org.example.App"), "backup", ("remove", "org.example.App"), "cleanup"])
        self.assertTrue(result.ok)
        self.assertEqual(result.value["backup"], "/tmp/depot-test-backup")
        self.assertIn("private data is busy", result.value["data_removal_error"])
        self.assertEqual(event.call_args.args[1:], ("remove", "1.0"))

    def test_an_app_that_stays_open_is_kept_and_depot_says_what_valet_says(self):
        from luma_installer.errors import BackendError, InstallerError
        order, result, event = self.remove(True, close=InstallerError("Example is still open, so it wasn’t uninstalled."))
        self.assertEqual(order, [("close", "org.example.App")])
        self.assertEqual(result.error.hint, "Example is still open, so it wasn’t uninstalled.")
        event.assert_not_called()
        _order, result, event = self.remove(True, workflow=BackendError("error: No space left on device"))
        self.assertEqual(result.error.hint, "Example couldn’t be uninstalled because this computer is out of space. "
                                            "Free some space and try again.")
        event.assert_not_called()

    def remove_local(self, desktop_id, record, *, remove=None, close=None, records=()):
        """Uninstall of an app Depot didn't install: what Valet was asked to do, and Depot's answer."""
        from luma_depot import native
        from luma_depot.providers import ProviderError, Result
        provider, results = native.NativeInstallation(), []

        def run_synchronously(work, callback, _cancellable=None):
            try:
                callback(Result(value=work()))
            except ProviderError as error:
                callback(Result(error=error))
        with (patch.object(provider, "_channel_entry", return_value=None),
              patch.object(provider, "_entry", return_value=None),
              patch.object(native, "installed_flatpak_refs", return_value={}),
              patch.object(native, "run_async", side_effect=run_synchronously),
              patch.object(native, "inventory", return_value=(
                  SimpleNamespace(desktop_id=desktop_id, name="Example", app_info=None),)),
              patch("luma_installer.workflow.resolve_record", side_effect=record if isinstance(record, Exception) else None,
                    return_value=record),
              patch("luma_installer.depot_errors.journal"),
              patch("luma_installer.desktop.iter_records", return_value=records),
              patch("luma_installer.running_app.close", side_effect=close),
              patch("luma_installer.workflow.remove", side_effect=remove) as removed):
            provider.remove(desktop_id, keep_data=True, callback=results.append)
        return removed, results[0]

    def test_every_other_kind_of_app_is_removed_as_valet_does(self):
        for desktop_id, record in (
                ("waydroid.org.example.App.desktop", {"format": "android", "package": "org.example.App"}),
                ("org.projectluma.Installed.example.desktop", {"format": "deb"}),
                ("org.projectluma.Installed.example2.desktop", {"format": "rpm"}),
                ("example-windows.desktop", {"format": "windows", "relay_id": "example"}),
                ("org.example.Foreign.desktop", {"format": "flatpak", "flatpak_id": "org.example.Foreign"})):
            record = {"application_id": "example", **record}
            with self.subTest(kind=record["format"]):
                removed, result = self.remove_local(desktop_id, record)
                self.assertTrue(result.ok, result.error)
                removed.assert_called_once_with(record, keep_data=True)

    def test_a_browser_is_its_own_launcher_not_its_first_web_app(self):
        from luma_depot import native
        flatpak = SimpleNamespace(get_string=lambda key: "com.example.Browser" if key == "X-Flatpak" else None)
        rows = tuple(SimpleNamespace(desktop_id=desktop_id, name=name, app_info=flatpak) for desktop_id, name in (
            ("com.example.Browser.flextop.abc.desktop", "Docs"), ("com.example.Browser.desktop", "Example Browser")))
        with (patch.object(native, "inventory", return_value=rows),
              patch.object(native, "identity_for_installed", return_value="catalog:browser")):
            record = native.NativeInstallation()._record
            self.assertEqual(record("catalog:browser").name, "Example Browser")
            self.assertEqual(record("com.example.Browser.flextop.abc.desktop").name, "Docs")

    def test_a_package_that_goes_at_the_restart_says_so(self):
        record = {"application_id": "layered-rpm-example", "format": "rpm", "external_layered": True}
        _removed, result = self.remove_local(
            "example.desktop", record, records=({**record, "state": "removal-pending-restart"},))
        self.assertEqual(result.value, {"restart": True})

    def test_an_app_that_stays_says_why(self):
        from luma_installer.errors import InstallerError
        android = {"application_id": "android-org.example.App", "format": "android", "package": "org.example.App"}
        for what, words in (
                ({"remove": RuntimeError("Android is still finishing startup")},
                 "Example couldn’t be uninstalled: Android is still finishing startup."),
                ({"remove": RuntimeError("")}, "Example couldn’t be uninstalled."),
                ({"remove": InstallerError("Example is part of Luma and can’t be uninstalled.")},
                 "Example is part of Luma and can’t be uninstalled."),
                ({"close": InstallerError("Example is still open, so it wasn’t uninstalled.")},
                 "Example is still open, so it wasn’t uninstalled.")):
            with self.subTest(words=words):
                _removed, result = self.remove_local("waydroid.org.example.App.desktop", android, **what)
                self.assertFalse(result.ok)
                self.assertEqual(result.error.hint, words)
        _removed, result = self.remove_local("example.desktop", InstallerError("Flatpak could not locate this app."))
        self.assertEqual(result.error.hint, "Flatpak could not locate this app.")

    def test_backup_precedes_opt_in_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            data = home / ".var/app/org.example.App"
            data.mkdir(parents=True)
            (data / "notes.txt").write_text("keep this", encoding="utf-8")

            backup = backup_private_data("org.example.App", home)
            self.assertEqual((backup / "notes.txt").read_text(encoding="utf-8"), "keep this")
            self.assertTrue(data.exists())
            remove_backed_up_data("org.example.App", home, backup)
            self.assertFalse(data.exists())
            self.assertEqual((backup / "notes.txt").read_text(encoding="utf-8"), "keep this")

    def test_missing_backup_never_removes_data(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            data = home / ".var/app/org.example.App"
            data.mkdir(parents=True)
            with self.assertRaises(ValueError):
                remove_backed_up_data("org.example.App", home, home / "missing")
            self.assertTrue(data.exists())

    def test_rejects_link_and_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / ".var/app"
            root.mkdir(parents=True)
            (root / "org.example.Link").symlink_to(home)
            with self.assertRaises(ValueError):
                private_data_path("org.example.Link", home)
            with self.assertRaises(ValueError):
                private_data_path("../outside", home)
            root.rename(home / ".var/old-app")
            root.symlink_to(home / ".var/old-app")
            with self.assertRaises(ValueError):
                private_data_path("org.example.App", home)

    def test_rejects_backup_directory_link(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / ".var/app/org.example.App"
            source.mkdir(parents=True)
            (source / "notes.txt").write_text("keep this", encoding="utf-8")
            backup_root = home / ".local/share/luma/depot/backups"
            backup_root.parent.mkdir(parents=True)
            backup_root.symlink_to(home / "outside")
            with self.assertRaises(ValueError):
                backup_private_data("org.example.App", home)
            self.assertTrue(source.exists())


if __name__ == "__main__":
    unittest.main()
