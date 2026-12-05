from pathlib import Path
from types import SimpleNamespace
import os, tempfile, unittest
from unittest.mock import patch
from luma_android import cli
from luma_android.engine import prewarm_wanted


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

    def test_command_skips_the_unit_without_failing_it(self):
        with patch("luma_android.cli.prewarm_wanted", return_value=False):
            self.assertEqual(cli.main(["prewarm-wanted"]), 69)
        with patch("luma_android.cli.prewarm_wanted", return_value=True):
            self.assertEqual(cli.main(["prewarm-wanted"]), 0)

    def test_broker_start_never_starts_android(self):
        # The broker is D-Bus activated (an APK type query, a launch): sign-in
        # warmth belongs to luma-android-prewarm.timer alone.
        try:
            from luma_android import service
        except ImportError:
            self.skipTest("PyGObject is not available")
        self.assertFalse(hasattr(service.Service, "start_warm_session_if_needed"))
        self.assertNotIn("luma-android-session.service", Path(service.__file__).read_text())

    def test_prewarm_unit_checks_before_starting(self):
        unit = (Path(__file__).parents[1] / "data" / "luma-android-prewarm.service").read_text().splitlines()
        conditions = [line for line in unit if line.startswith("ExecCondition=")]
        self.assertIn("ExecCondition=/usr/bin/luma-android prewarm-wanted", conditions)


if __name__ == "__main__":
    unittest.main()
