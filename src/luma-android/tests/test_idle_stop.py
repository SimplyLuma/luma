from pathlib import Path
from types import SimpleNamespace
import array, json, os, sys, tempfile, unittest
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

    def test_sound_counts_only_audible_uncorked_android_streams(self):
        # As pactl reports Waydroid's HAL stream (nightly 20261204.1 VM).
        streams = lambda *rows: json.dumps([
            {"index": index, "corked": corked,
             "properties": {"application.name": name, "application.process.binary": "threaded-ml"}}
            for index, (name, corked) in enumerate(rows, start=40)])
        levels = {}
        peak = lambda index: levels.get(index)
        playing = lambda value: idle.android_sound_playing(lambda _c: value, peak)
        with patch("luma_android.idle.shutil.which", return_value="/usr/bin/pactl"):
            self.assertFalse(playing("[]"))
            self.assertFalse(playing(streams(("Firefox", False))))
            self.assertFalse(playing(streams(("Waydroid", True))))
            # AudioFlinger out of standby with no player: open, uncorked, silent.
            levels[41] = 0
            self.assertFalse(playing(streams(("Firefox", False), ("Waydroid", False))))
            levels[41] = idle.AUDIBLE_PEAK - 1
            self.assertFalse(playing(streams(("Firefox", False), ("Waydroid", False))))
            levels[41] = 9000
            self.assertTrue(playing(streams(("Firefox", False), ("Waydroid", False))))
            # Unknown never stops Android: an unreadable level or stream list.
            del levels[41]
            self.assertTrue(playing(streams(("Firefox", False), ("Waydroid", False))))
            self.assertTrue(playing(None))
            self.assertTrue(playing("not json"))
            self.assertTrue(playing(json.dumps([{"corked": False,
                                                 "properties": {"application.name": "Waydroid"}}])))

    def test_open_stream_without_a_recorder_counts_as_playing(self):
        value = json.dumps([{"index": 3, "corked": False, "properties": {"application.name": "Waydroid"}}])
        with patch("luma_android.idle.shutil.which",
                   side_effect=lambda name: None if name == "parec" else "/usr/bin/" + name):
            self.assertTrue(idle.android_sound_playing(lambda _c: value, lambda _i: 0))
            self.assertFalse(idle.android_sound_playing(lambda _c: "[]", lambda _i: 0))

    def test_stream_peak_reads_the_loudest_sample(self):
        commands = []

        def record(command, size, seconds):
            commands.append((command, size, seconds))
            return array.array("h", [0, 3, -1200, 40, 0]).tobytes() if sys.byteorder == "little" else None

        self.assertEqual(idle.stream_peak(41, record), 1200)
        command, size, _seconds = commands[0]
        self.assertIn("--monitor-stream=41", command)
        self.assertEqual(size, idle.SAMPLE_RATE * idle.SAMPLE_SECONDS * 2)
        self.assertIsNone(idle.stream_peak(41, lambda *_a: None))
        self.assertIsNone(idle.stream_peak(41, lambda *_a: b"\x01"))

    def test_background_use(self):
        report = lambda services, media: json.dumps(
            {"foreground_services": services, "playing_media": media})
        installed = {"org.example.maps"}
        # The image's own foreground services never hold Android.
        self.assertEqual(idle.background_use(installed, lambda _a: report(
            ["com.android.bluetooth"], [])), [])
        self.assertEqual(idle.background_use(installed, lambda _a: report(
            ["org.example.maps", "com.android.bluetooth"], [])), ["org.example.maps"])
        self.assertEqual(idle.background_use(set(), lambda _a: report(
            [], ["org.example.radio"])), ["org.example.radio"])
        self.assertEqual(idle.background_use(installed, lambda _a: report([], [])), [])
        for broken in (None, "", "{}", "[]", report("x", []), report([], None)):
            self.assertIsNone(idle.background_use(installed, lambda _a, value=broken: value))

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
        broker.use_generation = 0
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

    def run_minutes(self, minutes, in_use, limit=15, keeping=(), requests=None):
        """Run the minute checks with probes inline, as the main loop would."""
        config = SimpleNamespace(stop_after_idle_minutes=limit)
        self.broker.engine.reset_mock()
        asked = []

        def background(_installed):
            asked.append(True)
            return keeping if keeping is None else list(keeping)

        class Inline:
            def __init__(self, target, args=(), **_kwargs):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        def idle_add(callback, *args):
            if requests:
                requests(self.broker)
            callback(*args)

        with patch.object(self.service_module, "container_service_active", return_value=True), \
                patch.object(self.service_module, "load_runtime_config", return_value=config), \
                patch.object(self.service_module, "android_in_use", return_value=in_use), \
                patch.object(self.service_module, "background_use", side_effect=background), \
                patch.object(self.service_module, "user_installed_packages", return_value=set()), \
                patch.object(self.service_module.Service, "session_running", return_value=True), \
                patch.object(self.service_module.threading, "Thread", Inline), \
                patch.object(self.service_module.GLib, "idle_add", side_effect=idle_add):
            for _ in range(minutes):
                self.assertTrue(self.broker.on_idle_check())
        self.broker.loop.quit.assert_not_called()
        self.assertIsNone(self.broker.idle_stop_worker)
        return self.broker.engine.stop_session.called, len(asked)

    def test_unused_android_stops_after_the_limit(self):
        self.assertEqual(self.run_minutes(14, False), (False, 0))
        # Background work is asked once, at the limit.
        self.assertEqual(self.run_minutes(1, False), (True, 1))

    def test_android_in_use_is_never_stopped(self):
        self.assertEqual(self.run_minutes(60, True), (False, 0))

    def test_zero_keeps_android_running(self):
        self.assertEqual(self.run_minutes(60, False, limit=0), (False, 0))

    def test_background_work_keeps_android_and_is_asked_again_later(self):
        stopped, asked = self.run_minutes(45, False, keeping=["org.example.maps"])
        self.assertFalse(stopped)
        self.assertEqual(asked, 3)
        stopped, asked = self.run_minutes(15, False, keeping=[])
        self.assertTrue(stopped)

    def test_unknown_background_work_keeps_android(self):
        self.assertEqual(self.run_minutes(30, False, keeping=None), (False, 2))

    def test_a_request_during_the_check_restarts_the_count(self):
        def launch(broker):
            broker.use_generation += 1

        self.assertEqual(self.run_minutes(30, False, requests=launch), (False, 0))
        self.assertEqual(self.broker.unused_seconds, 0)

    def test_probes_never_run_on_the_main_loop(self):
        config = SimpleNamespace(stop_after_idle_minutes=15)
        with patch.object(self.service_module, "container_service_active", return_value=True), \
                patch.object(self.service_module, "load_runtime_config", return_value=config), \
                patch.object(self.service_module, "android_in_use") as probe, \
                patch.object(self.service_module.threading, "Thread") as thread:
            self.broker.on_idle_check()
            # A check still running is not started twice.
            self.broker.on_idle_check()
        probe.assert_not_called()
        thread.assert_called_once()
        thread.return_value.start.assert_called_once()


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
