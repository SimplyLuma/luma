from pathlib import Path
from types import SimpleNamespace
import json, os, tempfile, unittest
from unittest.mock import MagicMock, patch

from luma_android import engine, idle, waydroid_hardware
from luma_android.config import load_runtime_config


class ContainerQueries(unittest.TestCase):
    def test_status_never_asks_a_stopped_container(self):
        with tempfile.TemporaryDirectory() as root, \
                patch.dict(os.environ, {"LUMA_WAYDROID_CONTAINER_CGROUP": f"{root}/absent"}), \
                patch("luma_android.initialize.STATE", Path(root)), \
                patch.object(engine.WaydroidEngine, "_run") as run, \
                patch("luma_android.engine.shutil.which", return_value="/usr/bin/waydroid"):
            status = engine.WaydroidEngine("waydroid").status()
            (Path(root) / "waydroid.cfg").write_text("")
            initialized = engine.WaydroidEngine("waydroid").status()
        run.assert_not_called()
        self.assertFalse(status["initialized"])
        self.assertEqual(initialized["session"], "STOPPED")
        self.assertEqual(initialized["container"], "STOPPED")

    def test_status_asks_a_running_container(self):
        with tempfile.TemporaryDirectory() as root, \
                patch.dict(os.environ, {"LUMA_WAYDROID_CONTAINER_CGROUP": root}), \
                patch.object(engine.WaydroidEngine, "_run",
                             return_value=engine.CommandResult("Session:\tRUNNING\n", "", 0)) as run:
            status = engine.WaydroidEngine("waydroid").status()
        run.assert_called_once()
        self.assertEqual(status["session"], "RUNNING")


class UseProbes(unittest.TestCase):
    def test_open_windows_count(self):
        self.assertFalse(idle.android_windows_open(lambda _c: "0\n"))
        self.assertTrue(idle.android_windows_open(lambda _c: "2\n"))
        # Unknown never stops Android.
        self.assertTrue(idle.android_windows_open(lambda _c: None))
        self.assertTrue(idle.android_windows_open(lambda _c: "\n"))

    def test_sound_counts_only_uncorked_android_streams(self):
        # As pactl reports Waydroid's HAL stream (nightly 20261204.1 VM).
        streams = lambda *rows: json.dumps([
            {"corked": corked, "properties": {"application.name": name,
                                              "application.process.binary": "threaded-ml"}}
            for name, corked in rows])
        with patch("luma_android.idle.shutil.which", return_value="/usr/bin/pactl"):
            self.assertFalse(idle.android_sound_playing(lambda _c: "[]"))
            self.assertFalse(idle.android_sound_playing(lambda _c: streams(("Firefox", False))))
            self.assertFalse(idle.android_sound_playing(lambda _c: streams(("Waydroid", True))))
            self.assertTrue(idle.android_sound_playing(lambda _c: streams(("Firefox", False), ("Waydroid", False))))
            self.assertTrue(idle.android_sound_playing(lambda _c: None))

    def test_default_stop_after_fifteen_minutes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "android.conf"
            path.write_text("[runtime]\n")
            self.assertEqual(load_runtime_config(path).stop_after_idle_minutes, 15)
            path.write_text("[runtime]\nstop_after_idle_minutes=0\n")
            self.assertEqual(load_runtime_config(path).stop_after_idle_minutes, 0)


class ContainerManagerIdleExit(unittest.TestCase):
    def test_exits_only_after_the_container_stayed_stopped(self):
        with tempfile.TemporaryDirectory() as root:
            payload = Path(root) / "lxc.payload.waydroid"
            payload.mkdir()
            terminate = MagicMock()
            with patch("gi.repository.GLib.timeout_add_seconds") as add:
                waydroid_hardware.install_idle_exit(
                    payload, children=lambda: [], terminate=terminate, interval=30, limit=90)
            check = add.call_args.args[1]
            self.assertTrue(check())
            payload.rmdir()
            self.assertTrue(check())
            self.assertTrue(check())
            terminate.assert_not_called()
            self.assertFalse(check())
            terminate.assert_called_once()

    def test_setup_children_keep_it_running(self):
        terminate = MagicMock()
        with patch("gi.repository.GLib.timeout_add_seconds") as add:
            waydroid_hardware.install_idle_exit(
                Path("/nonexistent"), children=lambda: [object()], terminate=terminate,
                interval=30, limit=30)
        self.assertTrue(add.call_args.args[1]())
        terminate.assert_not_called()


class BrokerIdle(unittest.TestCase):
    def setUp(self):
        try:
            from luma_android import service
        except ImportError:
            self.skipTest("PyGObject is not available")
        self.service_module = service
        broker = service.Service.__new__(service.Service)
        broker.loop = MagicMock()
        broker.engine = MagicMock()
        broker.requests_in_flight = 0
        broker.unused_seconds = 0
        broker.broker_idle_seconds = 0
        broker.idle_stop_worker = None
        broker.appearance_worker = broker.presentation_worker = broker.bars_worker = None
        broker.launcher_sync_id = 0
        self.broker = broker

    def test_broker_exits_two_minutes_after_android_stopped(self):
        with patch.object(self.service_module, "container_service_active", return_value=False):
            self.assertTrue(self.broker.on_idle_check())
            self.broker.loop.quit.assert_not_called()
            self.assertFalse(self.broker.on_idle_check())
        self.broker.loop.quit.assert_called_once()

    def test_broker_stays_while_a_request_runs(self):
        self.broker.requests_in_flight = 1
        with patch.object(self.service_module, "container_service_active", return_value=False):
            for _ in range(5):
                self.assertTrue(self.broker.on_idle_check())
        self.broker.loop.quit.assert_not_called()

    def run_minutes(self, minutes, in_use, limit=15):
        config = SimpleNamespace(stop_after_idle_minutes=limit)
        with patch.object(self.service_module, "container_service_active", return_value=True), \
                patch.object(self.service_module, "load_runtime_config", return_value=config), \
                patch.object(self.service_module, "android_in_use", return_value=in_use), \
                patch.object(self.service_module.Service, "session_running", return_value=True), \
                patch.object(self.service_module.threading, "Thread") as thread:
            for _ in range(minutes):
                self.broker.on_idle_check()
        self.broker.loop.quit.assert_not_called()
        return thread

    def test_unused_android_stops_after_the_limit(self):
        self.assertFalse(self.run_minutes(14, False).called)
        self.assertTrue(self.run_minutes(1, False).called)

    def test_android_in_use_is_never_stopped(self):
        self.assertFalse(self.run_minutes(60, True).called)

    def test_zero_keeps_android_running(self):
        self.assertFalse(self.run_minutes(60, False, limit=0).called)


class Units(unittest.TestCase):
    DATA = Path(__file__).resolve().parents[1] / "data"

    def test_broker_is_not_started_at_sign_in(self):
        unit = (self.DATA / "luma-android.service").read_text()
        self.assertNotIn("[Install]", unit)
        self.assertNotIn("WantedBy=", unit)
        for name in ("org.projectluma.Android1.service", "org.projectluma.ApplicationInstaller1.service"):
            self.assertIn("SystemdService=luma-android.service", (self.DATA / name).read_text())

    def test_android_session_brings_its_broker(self):
        unit = (self.DATA / "luma-android-session.service").read_text()
        self.assertIn("Wants=luma-android.service", unit.splitlines())


if __name__ == "__main__":
    unittest.main()
