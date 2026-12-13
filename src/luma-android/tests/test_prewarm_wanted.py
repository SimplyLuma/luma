from pathlib import Path
from types import SimpleNamespace
import os, tempfile, unittest
from unittest.mock import patch
from luma_android import cli
from luma_android.engine import prewarm_wanted, warm_start_wanted


class PrewarmWanted(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.data = self.root / "waydroid-data"
        self.runtime = self.root / "run"
        self.runtime.mkdir()
        patcher = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.runtime)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temporary.cleanup)

    def test_fresh_system_does_not_start_android(self):
        self.assertFalse(prewarm_wanted(self.data))
        (self.data / "app").mkdir(parents=True)
        self.assertFalse(prewarm_wanted(self.data))

    def test_an_installed_app_keeps_android_warm(self):
        (self.data / "app" / "~~r4nd0m==" / "org.example.App-x1y2==").mkdir(parents=True)
        self.assertTrue(prewarm_wanted(self.data))

    def test_android_started_in_this_sign_in_is_warmed_again(self):
        (self.runtime / "luma-android").mkdir()
        (self.runtime / "luma-android" / "ready").write_text("key")
        self.assertTrue(prewarm_wanted(self.data))

    def test_handheld_launches_android_on_demand(self):
        (self.data / "app" / "~~r4nd0m==" / "org.example.App-x1y2==").mkdir(parents=True)
        for starts, keep_warm, expected in (
            (True, True, True),
            (True, False, False),  # handheld profile: KEEP_WARM=false
            (False, True, False),
        ):
            with self.subTest(keep_warm=keep_warm, starts=starts), \
                    patch("luma_android.engine.load_runtime_config",
                          return_value=SimpleNamespace(start_when_apps_installed=starts)), \
                    patch("luma_android.engine.load_device_profile",
                          return_value=SimpleNamespace(keep_warm=keep_warm)):
                self.assertEqual(warm_start_wanted(self.data), expected)

    def test_command_skips_the_unit_without_failing_it(self):
        with patch("luma_android.cli.warm_start_wanted", return_value=False):
            self.assertEqual(cli.main(["prewarm-wanted"]), 69)
        with patch("luma_android.cli.warm_start_wanted", return_value=True):
            self.assertEqual(cli.main(["prewarm-wanted"]), 0)

    def test_broker_starts_android_only_for_installed_apps(self):
        try:
            from luma_android.service import Service
        except ImportError:
            self.skipTest("PyGObject is not available")
        # Launchers for the image's own apps do not keep Android warm.
        launchers = self.root / "home" / ".local/share/applications"
        launchers.mkdir(parents=True)
        (launchers / "waydroid.com.android.settings.desktop").write_text("[Desktop Entry]\n")
        service = Service.__new__(Service)
        for wanted, starts in ((False, 0), (True, 1)):
            with patch("luma_android.service.warm_start_wanted", return_value=wanted), \
                    patch("luma_android.service.subprocess.Popen") as popen, \
                    patch("pathlib.Path.home", return_value=self.root / "home"):
                self.assertFalse(service.start_warm_session_if_needed())
            self.assertEqual(popen.call_count, starts)

    def test_prewarm_unit_checks_before_starting(self):
        unit = (Path(__file__).parents[1] / "data" / "luma-android-prewarm.service").read_text().splitlines()
        conditions = [line for line in unit if line.startswith("ExecCondition=")]
        self.assertIn("ExecCondition=/usr/bin/luma-android prewarm-wanted", conditions)


if __name__ == "__main__":
    unittest.main()
