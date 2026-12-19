# SPDX-License-Identifier: MPL-2.0
"""luma-vitals-lid-guard: the policy on a fake clock, sysfs read from a
synthetic tree, the request it makes, the next login's notice, and the real
guard on a private bus against a fake logind.

None of these may be skipped: a missing dbus-daemon or PyGObject fails the
bus test, because a guard test that did not run is not a guard test that
passed.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The package's %check has tests/ beside power-guard/; the repository keeps it in src/.
GUARD = next((p for p in (HERE.parent / "power-guard" / "luma-vitals-lid-guard",
                          HERE.parents[1] / "src" / "luma-vitals" / "power-guard" / "luma-vitals-lid-guard")
              if p.is_file()), HERE.parent / "power-guard" / "luma-vitals-lid-guard")
FAKE_LOGIND = HERE / "fake_logind.py"


def load_guard():
    loader = importlib.machinery.SourceFileLoader("luma_vitals_lid_guard", str(GUARD))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module  # dataclasses look their module up
    loader.exec_module(module)
    return module


lg = load_guard()
#: What the guard logged in this process: kept off stderr, where it would split
#: unittest's "... ok" lines that the package's %check counts.
LOGGED = []
lg.log = lambda message, *args, **details: LOGGED.append(message)


class Clock:
    """(monotonic, boottime): awake time moves both, sleep moves boottime only."""

    def __init__(self):
        self.mono, self.boot = 1000.0, 1000.0

    def __call__(self):
        return self.mono, self.boot

    def awake(self, seconds):
        self.mono += seconds
        self.boot += seconds

    def asleep(self, seconds):
        self.boot += seconds


def closed(**overrides):
    return lg.Facts(lid_closed=True, **overrides)


def hot(celsius=70.0, limit=60.0):
    return [lg.Reading("thermal_zone3 (skin)", celsius, limit, "passive/hot trip")]


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.guard = lg.LidGuard(self.clock)

    def cycle(self, asleep, facts=None, awake=30.0):
        """logind's lid loop: a sleep of ``asleep`` s, then ``awake`` s until the next one."""
        facts = facts or closed()
        self.assertIsNone(self.guard.evaluate(facts))
        self.guard.sleeping()
        self.clock.asleep(asleep)
        self.guard.resumed()
        decision = self.guard.evaluate(facts)
        self.clock.awake(awake)
        return decision

    def test_wake_loop_powers_off_on_the_third_short_sleep(self):
        self.assertIsNone(self.cycle(1.0))
        self.assertIsNone(self.cycle(0.0))  # a failed suspend ends at once
        decision = self.cycle(1.2)
        self.assertEqual((decision.action, decision.reason), ("poweroff", "wake-loop"))
        self.assertEqual(decision.details["short_sleeps"], 3)

    def test_a_real_sleep_between_short_ones_starts_the_count_again(self):
        self.assertIsNone(self.cycle(1.0))
        self.assertIsNone(self.cycle(1.0))
        self.assertIsNone(self.cycle(8 * 3600))
        self.assertIsNone(self.cycle(1.0))
        self.assertIsNone(self.cycle(1.0))
        self.assertEqual(self.cycle(1.0).reason, "wake-loop")

    def test_wake_loop_hibernates_when_hibernation_works_then_powers_off_if_it_comes_back(self):
        facts = closed(hibernate=True)
        self.cycle(1.0, facts)
        self.cycle(1.0, facts)
        self.assertEqual(self.cycle(1.0, facts).action, "hibernate")
        # The hibernation came straight back with the lid still closed.
        self.assertEqual(self.cycle(2.0, facts).action, "poweroff")

    def test_a_hibernation_that_worked_resets_everything(self):
        facts = closed(hibernate=True)
        for _ in range(2):
            self.cycle(1.0, facts)
        self.assertEqual(self.cycle(1.0, facts).action, "hibernate")
        self.assertIsNone(self.cycle(6 * 3600, facts))  # it hibernated; someone powered it on
        self.assertIsNone(self.cycle(1.0, facts))
        self.assertIsNone(self.cycle(1.0, facts))
        self.assertEqual(self.cycle(1.0, facts).action, "hibernate")

    def test_no_sleep_for_two_minutes_is_a_fault(self):
        self.assertIsNone(self.guard.evaluate(closed()))
        self.clock.awake(lg.AWAKE_GRACE_SECONDS - 1)
        self.assertIsNone(self.guard.evaluate(closed()))
        self.clock.awake(1)
        decision = self.guard.evaluate(closed())
        self.assertEqual((decision.action, decision.reason), ("poweroff", "no-sleep"))

    def test_heat_needs_the_grace_period_and_two_readings(self):
        self.assertIsNone(self.guard.evaluate(closed(temperatures=hot())))
        self.clock.awake(30)
        self.assertIsNone(self.guard.evaluate(closed(temperatures=hot())))  # inside the grace
        self.clock.awake(31)
        self.assertIsNone(self.guard.evaluate(closed(temperatures=hot())))  # first reading over
        self.clock.awake(10)
        self.assertIsNone(self.guard.evaluate(closed(temperatures=hot())))  # not yet 20 s apart
        self.clock.awake(10)
        decision = self.guard.evaluate(closed(temperatures=hot()))
        self.assertEqual((decision.action, decision.reason), ("poweroff", "heat"))
        self.assertIn("thermal_zone3", decision.message)

    def test_heat_counts_across_sleeps_and_a_cool_reading_resets_it(self):
        facts = closed(temperatures=hot(), hibernate=True)
        cool = closed(temperatures=hot(50.0), hibernate=True)
        self.assertIsNone(self.cycle(3600, facts, awake=65))  # inside the grace
        self.assertIsNone(self.cycle(3600, facts, awake=15))  # first reading over
        self.assertIsNone(self.cycle(3600, cool, awake=15))   # cool: starts again
        self.assertIsNone(self.cycle(3600, facts, awake=15))  # without the reset this would act
        self.assertIsNone(self.cycle(3600, facts, awake=10))
        decision = self.guard.evaluate(facts)
        self.assertEqual((decision.action, decision.reason), ("hibernate", "heat"))

    def test_an_external_display_means_no_action(self):
        facts = closed(external_displays=["DP-2"], temperatures=hot(95.0))
        for _ in range(5):
            self.assertIsNone(self.cycle(0.5, facts))
        self.clock.awake(600)
        self.assertIsNone(self.guard.evaluate(facts))
        self.assertIsNone(self.guard.evaluate(closed(docked=True, temperatures=hot(95.0))))

    def test_lid_open_means_no_action_and_ends_the_count(self):
        self.cycle(1.0)
        self.cycle(1.0)
        self.assertIsNone(self.cycle(1.0, lg.Facts(lid_closed=False)))
        self.clock.awake(600)
        self.assertIsNone(self.guard.evaluate(lg.Facts(lid_closed=False, temperatures=hot(99.0))))
        self.assertIsNone(self.cycle(1.0))
        self.assertIsNone(self.cycle(1.0))
        self.assertEqual(self.cycle(1.0).reason, "wake-loop")

    def test_an_update_in_progress_defers_until_it_ends(self):
        updating = closed(updating="rpm-ostree Deploy")
        for _ in range(4):
            self.assertIsNone(self.cycle(1.0, updating))
        self.clock.awake(600)
        self.assertIsNone(self.guard.evaluate(updating))
        decision = self.guard.evaluate(closed())
        self.assertEqual((decision.action, decision.reason), ("poweroff", "wake-loop"))

    def test_a_lid_inhibitor_or_a_stay_awake_lid_action_means_no_action(self):
        for facts in (closed(lid_inhibitors=["nick: keep running with the lid closed"]),
                      closed(lid_action="ignore"), closed(lid_action="lock")):
            guard = lg.LidGuard(self.clock)
            self.assertIsNone(guard.evaluate(facts))
            self.clock.awake(3600)
            self.assertIsNone(guard.evaluate(facts), facts)

    def test_phones_and_tablets_with_a_cover_are_left_alone(self):
        for chassis in ("handset", "tablet", "desktop", ""):
            guard = lg.LidGuard(self.clock)
            facts = closed(chassis=chassis, temperatures=hot(95.0))
            self.assertIsNone(guard.evaluate(facts))
            for _ in range(5):
                guard.sleeping()
                self.clock.asleep(0.5)
                guard.resumed()
            self.clock.awake(600)
            self.assertIsNone(guard.evaluate(facts), chassis)
        guard = lg.LidGuard(self.clock)
        guard.evaluate(closed(chassis="convertible"))
        self.clock.awake(lg.AWAKE_GRACE_SECONDS)
        self.assertEqual(guard.evaluate(closed(chassis="convertible")).reason, "no-sleep")

    def test_a_refused_request_is_tried_again_after_thirty_seconds(self):
        self.guard.evaluate(closed())
        self.clock.awake(lg.AWAKE_GRACE_SECONDS)
        self.assertEqual(self.guard.evaluate(closed()).action, "poweroff")
        self.guard.failed()
        self.clock.awake(lg.RETRY_SECONDS - 1)
        self.assertIsNone(self.guard.evaluate(closed()))
        self.clock.awake(1)
        self.assertEqual(self.guard.evaluate(closed()).action, "poweroff")


class LogindFactsTest(unittest.TestCase):
    def test_the_desktop_external_display_inhibitor_does_not_count(self):
        rows = [("handle-lid-switch", "nick", lg.DESKTOP_EXTERNAL_DISPLAY_WHY, "block", 1000, 10),
                ("sleep:idle", "Viola", "Downloading", "block", 1000, 11),
                ("handle-lid-switch", "nick", "Lid switch disabled by the person", "delay", 1000, 12)]
        self.assertEqual(lg.lid_inhibitors(rows), [])
        rows.append(("sleep:idle:handle-lid-switch:handle-suspend-key", "Luma installer",
                     "Luma is being installed", "block", 0, 13))
        rows.append(("handle-lid-switch", "nick", "Keep awake", "block-weak", 1000, 14))
        self.assertEqual(lg.lid_inhibitors(rows),
                         ["Luma installer: Luma is being installed", "nick: Keep awake"])

    def test_lid_action_follows_logind(self):
        self.assertEqual(lg.lid_action("suspend", "", True), "suspend")
        self.assertEqual(lg.lid_action("suspend", "ignore", True), "ignore")
        self.assertEqual(lg.lid_action("suspend", "ignore", False), "suspend")
        self.assertEqual(lg.lid_action("", "", False), "suspend")


class SysfsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="lid-guard-sysfs-"))
        self.sys, self.proc = self.root / "sys", self.root / "proc"
        self.proc.mkdir()
        self.sysfs = lg.Sysfs(self.sys, self.proc)

    def tearDown(self):
        shutil.rmtree(self.root)

    def write(self, relative, value):
        path = self.sys / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{value}\n")

    def connector(self, name, status, enabled):
        self.write(f"class/drm/{name}/status", status)
        self.write(f"class/drm/{name}/enabled", enabled)

    def zone(self, index, kind, milli, trips=()):
        self.write(f"class/thermal/thermal_zone{index}/type", kind)
        self.write(f"class/thermal/thermal_zone{index}/temp", milli)
        for number, (trip_kind, trip_milli) in enumerate(trips):
            self.write(f"class/thermal/thermal_zone{index}/trip_point_{number}_type", trip_kind)
            self.write(f"class/thermal/thermal_zone{index}/trip_point_{number}_temp", trip_milli)

    def test_external_displays_follow_loginds_rule(self):
        self.connector("card0-eDP-1", "connected", "enabled")
        self.connector("card0-DP-1", "connected", "disabled")
        self.connector("card0-DP-2", "disconnected", "enabled")
        self.connector("card1-Virtual-1", "connected", "enabled")
        self.write("class/drm/card0/dev", "226:0")
        self.assertEqual(self.sysfs.external_displays(), [])
        self.connector("card0-HDMI-A-1", "connected", "enabled")
        self.connector("card1-DP-3", "unknown", "enabled")
        self.assertEqual(self.sysfs.external_displays(), ["HDMI-A-1", "DP-3"])

    def test_zone_limits_come_from_the_platform(self):
        self.zone(0, "cpu0-thermal", 61000, [("passive", 90000), ("critical", 115000)])
        self.zone(1, "skin", 47000, [("active", 40000), ("passive", 55000), ("hot", 70000)])
        self.zone(2, "x86_pkg_temp", 52000, [("passive", 0)])
        self.zone(3, "pmic", 40000, [("critical", 125000)])
        self.zone(4, "acpitz", 30000, [("passive", 20000)])  # a firmware placeholder
        self.zone(5, "broken", 255000)                       # not a reading
        self.zone(6, "absent", -274000)
        found = {r.name.split()[0]: (r.celsius, r.limit, r.source) for r in self.sysfs.temperatures()}
        self.assertEqual(found["thermal_zone0"], (61.0, 90.0, "passive/hot trip"))
        self.assertEqual(found["thermal_zone1"], (47.0, 55.0, "passive/hot trip"))
        self.assertEqual(found["thermal_zone2"], (52.0, lg.ZONE_FIXED_C, "fixed cap"))
        self.assertEqual(found["thermal_zone3"], (40.0, 105.0, "critical trip - 20"))
        self.assertEqual(found["thermal_zone4"][1], lg.ZONE_FLOOR_C)
        self.assertNotIn("thermal_zone5", found)
        self.assertNotIn("thermal_zone6", found)

    def test_battery_limit_is_its_own_or_a_fixed_cap(self):
        self.write("class/power_supply/BAT0/type", "Battery")
        self.write("class/power_supply/BAT0/temp", 412)
        self.write("class/power_supply/BAT1/type", "Battery")
        self.write("class/power_supply/BAT1/temp", 300)
        self.write("class/power_supply/BAT1/temp_alert_max", 450)
        self.write("class/power_supply/hid-mouse/type", "Battery")
        self.write("class/power_supply/hid-mouse/scope", "Device")
        self.write("class/power_supply/hid-mouse/temp", 900)
        found = {r.name: (r.celsius, r.limit) for r in self.sysfs.temperatures()}
        self.assertEqual(found, {"battery BAT0": (41.2, lg.BATTERY_FIXED_C), "battery BAT1": (30.0, 45.0)})

    def test_chassis_from_dmi_else_the_device_tree(self):
        self.assertEqual(self.sysfs.chassis(), "")
        self.write("firmware/devicetree/base/chassis-type", "handset\0")
        self.assertEqual(self.sysfs.chassis(), "handset")
        self.write("class/dmi/id/chassis_type", 10)
        self.assertEqual(self.sysfs.chassis(), "laptop")
        self.write("class/dmi/id/chassis_type", 31)
        self.assertEqual(self.sysfs.chassis(), "convertible")
        self.write("class/dmi/id/chassis_type", 3)
        self.assertEqual(self.sysfs.chassis(), "desktop")

    def test_external_power(self):
        self.write("class/power_supply/BAT0/type", "Battery")
        self.write("class/power_supply/AC/type", "Mains")
        self.write("class/power_supply/AC/online", 0)
        self.assertFalse(self.sysfs.on_external_power())
        self.write("class/power_supply/ucsi-source-psy-1/type", "USB")
        self.write("class/power_supply/ucsi-source-psy-1/online", 1)
        self.assertTrue(self.sysfs.on_external_power())

    def test_resume_device(self):
        (self.proc / "cmdline").write_text("root=UUID=0000 rw quiet\n")
        self.assertFalse(self.sysfs.resume_configured())
        self.write("power/resume", "0:0")
        self.assertFalse(self.sysfs.resume_configured())
        self.write("power/resume", "259:3")
        self.assertTrue(self.sysfs.resume_configured())
        (self.proc / "cmdline").write_text("root=UUID=0000 resume=UUID=1111 noresume\n")
        self.assertFalse(self.sysfs.resume_configured())
        (self.proc / "cmdline").write_text("root=UUID=0000 resume=UUID=1111\n")
        self.write("power/resume", "0:0")
        self.assertTrue(self.sysfs.resume_configured())


class ActTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lid-guard-act-"))
        self.calls = self.tmp / "calls"
        self.systemctl = self.tmp / "systemctl"
        os.environ["STATE_DIRECTORY"] = str(self.tmp / "state")

    def tearDown(self):
        os.environ.pop("STATE_DIRECTORY", None)
        shutil.rmtree(self.tmp)

    def fake_systemctl(self, status=0):
        self.systemctl.write_text(f'#!/bin/sh\necho "$@" >> "{self.calls}"\nexit {status}\n')
        self.systemctl.chmod(0o755)

    def test_poweroff_is_clean_and_recorded_first(self):
        self.fake_systemctl()
        decision = lg.Decision("poweroff", "wake-loop", "3 sleeps in a row ended within 10 s", {"short_sleeps": 3})
        self.assertTrue(lg.act(decision, str(self.systemctl)))
        self.assertEqual(self.calls.read_text().split(), ["--no-ask-password", "--check-inhibitors=no", "poweroff"])
        record_path = self.tmp / "state" / "last-action.json"
        record = json.loads(record_path.read_text())
        self.assertEqual((record["action"], record["reason"]), ("poweroff", "wake-loop"))
        self.assertEqual(stat.S_IMODE(record_path.stat().st_mode), 0o644)

    def test_a_refused_request_reports_failure(self):
        self.fake_systemctl(1)
        self.assertFalse(lg.act(lg.Decision("hibernate", "heat", "hot", {}), str(self.systemctl)))
        self.assertEqual(self.calls.read_text().split()[-1], "hibernate")


class NextLoginTest(unittest.TestCase):
    def test_the_next_login_is_told_once(self):
        sys.path.insert(0, str(HERE.parents[1] / "src" / "luma-vitals"))
        sys.path.insert(0, str(HERE.parent))
        from luma_vitals.crashes import CrashWatch, lid_guard_notice

        class State(dict):
            def set(self, key, value):
                self[key] = value

        tmp = Path(tempfile.mkdtemp(prefix="lid-guard-login-"))
        self.addCleanup(shutil.rmtree, tmp)
        record = tmp / "last-action.json"
        watch = CrashWatch(State(), runner=lambda arguments: "", uid=1000, boot_id="0" * 32,
                           lid_guard_record=record)
        self.assertEqual(watch.lid_guard_events(), [])
        record.write_text(json.dumps({"time": time.time() - 60, "action": "poweroff", "reason": "heat",
                                      "message": "skin at 61 °C", "details": {}}))
        [event] = watch.lid_guard_events()
        self.assertEqual(event.kind, "lid-guard-acted")
        self.assertIn("it was getting too hot, so Luma turned off the computer", event.summary)
        title, body = lid_guard_notice(event)
        self.assertEqual(title, "Your computer was turned off to stay cool")
        self.assertTrue(body.startswith("The lid was closed and"))
        self.assertEqual(watch.lid_guard_events(), [])
        record.write_text(json.dumps({"time": time.time() - 30 * 86400, "action": "hibernate", "reason": "x"}))
        self.assertEqual(watch.lid_guard_events(), [])


class BusTest(unittest.TestCase):
    """The real guard process against a fake logind: the D-Bus glue works."""

    def setUp(self):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.tmp = Path(tempfile.mkdtemp(prefix="lid-guard-bus-"))
        self.processes = []
        bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                               stdout=subprocess.PIPE, text=True)
        self.processes.append(bus)
        self.address = bus.stdout.readline().strip()
        self.assertTrue(self.address, "dbus-daemon printed no address")
        fake = subprocess.Popen([sys.executable, str(FAKE_LOGIND), self.address], stdout=subprocess.PIPE, text=True)
        self.processes.append(fake)
        self.assertEqual(fake.stdout.readline().strip(), "ready")
        self.conn = Gio.DBusConnection.new_for_address_sync(
            self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.calls = self.tmp / "calls"
        systemctl = self.tmp / "systemctl"
        systemctl.write_text(f'#!/bin/sh\necho "$@" >> "{self.calls}"\n')
        systemctl.chmod(0o755)
        (self.tmp / "sys/firmware/devicetree/base").mkdir(parents=True)
        (self.tmp / "sys/firmware/devicetree/base/chassis-type").write_bytes(b"laptop\0")
        (self.tmp / "proc").mkdir()
        self.log = self.tmp / "guard.log"
        env = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=self.address, STATE_DIRECTORY=str(self.tmp / "state"),
                   LUMA_VITALS_LOG="stderr", LUMA_LID_GUARD_SYSTEMCTL=str(systemctl),
                   LUMA_LID_GUARD_SYSFS=str(self.tmp / "sys"), LUMA_LID_GUARD_PROC=str(self.tmp / "proc"),
                   LUMA_UPDATE_STATUS_FILE=str(self.tmp / "no-update.json"))
        with open(self.log, "w") as out:
            self.guard = subprocess.Popen([sys.executable, str(GUARD)], env=env, stderr=out, stdout=subprocess.DEVNULL)
        self.processes.append(self.guard)

    def tearDown(self):
        for process in self.processes[::-1]:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()
            if process.stdout:
                process.stdout.close()
        shutil.rmtree(self.tmp)

    def fake(self, method, args=None):
        self.conn.call_sync("org.luma.Test", "/org/luma/Test", "org.luma.Test", method, args, None,
                            self.Gio.DBusCallFlags.NONE, 5000, None)

    def wait_log(self, text, count=1):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            lines = self.log.read_text().splitlines()
            if sum(text in line for line in lines) >= count:
                return
            self.assertIsNone(self.guard.poll(), "the guard exited:\n" + "\n".join(lines[-20:]))
            time.sleep(0.05)
        self.fail(f"the guard never logged {text!r} x{count}:\n" + self.log.read_text())

    def test_wake_loop_powers_off_through_systemctl(self):
        self.wait_log("Lid closed: watching")
        for count in (1, 2, 3):
            self.fake("Sleep")
            self.wait_log(f"({count} in a row)")
        self.wait_log("Powering off: 3 sleeps in a row")
        deadline = time.monotonic() + 10
        while not self.calls.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.calls.read_text().split(), ["--no-ask-password", "--check-inhibitors=no", "poweroff"])
        record = json.loads((self.tmp / "state" / "last-action.json").read_text())
        self.assertEqual(record["reason"], "wake-loop")

    def test_a_lid_inhibitor_keeps_it_away(self):
        self.fake("AddInhibitor", self.GLib.Variant("(ssss)", ("handle-lid-switch", "nick",
                                                              lg.DESKTOP_EXTERNAL_DISPLAY_WHY, "block")))
        self.wait_log("Lid closed: watching")  # the desktop's own inhibitor does not count
        self.fake("AddInhibitor", self.GLib.Variant("(ssss)", ("handle-lid-switch", "nick", "Keep awake", "block")))
        for _ in range(4):
            self.fake("Sleep")
        self.wait_log("guard not watching: lid switch inhibited by nick: Keep awake")
        time.sleep(0.5)
        self.assertFalse(self.calls.exists())
        self.assertNotIn("Sleep with the lid closed", self.log.read_text())


if __name__ == "__main__":
    unittest.main()
