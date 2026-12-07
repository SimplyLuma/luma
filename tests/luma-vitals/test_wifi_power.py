# SPDX-License-Identifier: MPL-2.0
"""luma-vitals-wifi-power: the policy, the hardware table, and the service.

The policy and table tests read a fake sysfs. The service tests run the real
service on a private dbus-daemon against a fake UPower and a fake iw, and
read the outcome the way the radio would see it: the power save state iw was
told to set. None of these may be skipped.
"""
import importlib.machinery
import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from gi.repository import Gio, GLib

HERE = Path(__file__).resolve().parent
# The package's %check has tests/ beside wifi-power/; the repository keeps it in src/.
SOURCE = next((p for p in (HERE.parent / "wifi-power", HERE.parents[1] / "src" / "luma-vitals" / "wifi-power")
               if p.is_dir()), HERE.parent / "wifi-power")
SERVICE = SOURCE / "luma-vitals-wifi-power"
TABLE = SOURCE / "quirks.toml"
FAKE = HERE / "fake_power_bus.py"
NAME = "org.projectluma.WifiPower1"
TIMEOUT = 10.0


def load_service():
    loader = importlib.machinery.SourceFileLoader("luma_vitals_wifi_power", str(SERVICE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module  # dataclasses look their module up
    loader.exec_module(module)
    return module


wp = load_service()


def fake_radio(sysfs: Path, interface: str, bus: str, driver: str, pci_id: str = "",
               compatible: str = "", name: str = "dev0") -> Path:
    """A wireless interface whose device sits on `bus`, bound to `driver`."""
    device = sysfs / "devices" / name
    (device / "power").mkdir(parents=True)
    (device / "power/control").write_text("on\n")
    (device / "d3cold_allowed").write_text("1\n")
    for kind, target in (("bus", bus), ("driver", driver)):
        real = sysfs / "bus" / bus / ("drivers/" + driver if kind == "driver" else "")
        real.mkdir(parents=True, exist_ok=True)
        (device / ("subsystem" if kind == "bus" else "driver")).symlink_to(real)
    if pci_id:
        vendor, product = pci_id.split(":")
        (device / "vendor").write_text(f"0x{vendor}\n")
        (device / "device").write_text(f"0x{product}\n")
    if compatible:
        (device / "of_node").mkdir()
        (device / "of_node/compatible").write_text(compatible + "\0")
    net = sysfs / "class/net" / interface
    (net / "wireless").mkdir(parents=True)
    (net / "device").symlink_to(device)
    return device


class WifiPolicyTest(unittest.TestCase):
    def setUp(self):
        self.sysfs = Path(tempfile.mkdtemp(prefix="wifi-sysfs-"))
        (self.sysfs / "class/net/lo").mkdir(parents=True)  # not wireless
        self.quirks = wp.load_quirks(TABLE)

    def a16(self):
        fake_radio(self.sysfs, "wlP4p1s0", "pci", "ath12k_wifi7_pci", "17cb:1112")
        return wp.radios(self.sysfs)[0]

    def test_radios_reads_driver_bus_and_pci_id(self):
        radio = self.a16()
        self.assertEqual((radio.interface, radio.driver, radio.bus, radio.pci_id),
                         ("wlP4p1s0", "ath12k_wifi7_pci", "pci", "17cb:1112"))
        self.assertEqual(len(wp.radios(self.sysfs)), 1, "a non-wireless interface was taken for a radio")

    def test_mains_power_turns_power_save_off(self):
        self.assertEqual(wp.decide(self.a16(), self.quirks, False, []), (False, "mains power"))

    def test_battery_with_no_hold_keeps_power_save_on(self):
        self.assertEqual(wp.decide(self.a16(), self.quirks, True, []), (True, "on battery and idle"))

    def test_a_hold_turns_it_off_on_battery(self):
        on, why = wp.decide(self.a16(), self.quirks, True, ["glide", "glide"])
        self.assertFalse(on)
        self.assertEqual(why, "latency hold: glide")

    def test_the_network_profile_setting_wins(self):
        radio = self.a16()
        self.assertTrue(wp.decide(radio, self.quirks, False, ["glide"], wp.NM_PS_ENABLE)[0])
        self.assertFalse(wp.decide(radio, self.quirks, True, [], wp.NM_PS_DISABLE)[0])

    def test_known_bad_chips_keep_power_save_off_on_battery(self):
        fake_radio(self.sysfs, "wlan0", "platform", "ath11k", compatible="qcom,wcn6750-wifi", name="fp6")
        fake_radio(self.sysfs, "wlan1", "sdio", "brcmfmac", name="pi5")
        fake_radio(self.sysfs, "wlan2", "pci", "brcmfmac", "14e4:4433", name="fold")
        fp6, pi5, fold = wp.radios(self.sysfs)
        self.assertEqual(wp.decide(fp6, self.quirks, True, []), (False, "hardware table: ath11k-wcn6750-powersave"))
        self.assertEqual(wp.decide(pi5, self.quirks, True, []), (False, "hardware table: brcmfmac-sdio-powersave"))
        self.assertTrue(wp.decide(fold, self.quirks, True, [])[0], "brcmfmac on PCIe is not in the table")

    def test_every_shipped_entry_has_reason_and_evidence(self):
        self.assertGreaterEqual(len(self.quirks), 3)
        for quirk in self.quirks:
            self.assertTrue(quirk.reason and len(quirk.evidence) > 40, quirk.id)
            self.assertTrue(quirk.powersave or quirk.runtime_pm or quirk.d3cold is False or quirk.mem_sleep,
                            f"{quirk.id} does nothing")

    def test_the_table_refuses_entries_without_evidence_or_with_unknown_actions(self):
        bad = Path(self.sysfs / "bad.toml")
        for body in ('[[quirk]]\nid = "x"\nmatch = { driver = "a" }\npowersave = "off"\n',
                     '[[quirk]]\nid = "x"\nmatch = { driver = "a" }\npowersave = "on"\nevidence = "e"\n',
                     '[[quirk]]\nid = "x"\nmatch = { driver = "a" }\nwake = "no"\nevidence = "e"\n'):
            bad.write_text(body)
            with self.assertRaises(ValueError, msg=body):
                wp.load_quirks(bad)

    def test_an_unknown_match_key_never_matches(self):
        quirk = wp.Quirk(id="x", match={"driver": "ath12k_wifi7_pci", "subsystem_vendor": "1043"}, powersave="off",
                         evidence="e")
        self.assertFalse(quirk.matches(self.a16()))

    def test_qcc2072_suspends_with_s2idle(self):
        (self.sysfs / "power").mkdir()
        (self.sysfs / "power/mem_sleep").write_text("s2idle [deep]\n")
        dropin = self.sysfs / "run/sleep.conf.d/60-luma-wifi-power.conf"
        radio = self.a16()
        done = wp.apply_hardware_quirks([radio], self.quirks, self.sysfs, dropin)
        self.assertIn("MemorySleepMode=s2idle", dropin.read_text().splitlines())
        self.assertEqual((self.sysfs / "power/mem_sleep").read_text(), "s2idle")
        self.assertEqual(len(done), 2, done)
        # Applied once: a second pass changes nothing.
        (self.sysfs / "power/mem_sleep").write_text("[s2idle] deep\n")
        self.assertEqual(wp.apply_hardware_quirks([radio], self.quirks, self.sysfs, dropin), [])

    def test_runtime_pm_and_d3cold_quirks(self):
        device = fake_radio(self.sysfs, "wlan0", "pci", "rtw89_8852be", "10ec:b852")
        (device / "power/control").write_text("auto\n")
        quirk = wp.Quirk(id="t", match={"pci_id": "10EC:B852"}, runtime_pm="forbid", d3cold=False, evidence="e")
        dropin = self.sysfs / "run/60.conf"
        done = wp.apply_hardware_quirks(wp.radios(self.sysfs), [quirk], self.sysfs, dropin)
        self.assertEqual((device / "power/control").read_text(), "on")
        self.assertEqual((device / "d3cold_allowed").read_text(), "0")
        self.assertFalse(dropin.exists(), "a suspend drop-in was written with no suspend quirk")
        self.assertEqual(len(done), 2, done)


FAKE_IW = textwrap.dedent("""\
    #!/bin/sh
    # iw dev IF get power_save | iw dev IF set power_save on|off
    state="$LUMA_FAKE_IW_DIR/$2"
    case "$3" in
      get) echo "Power save: $(cat "$state" 2>/dev/null || echo on)" ;;
      set) echo "$5" >"$state"; echo "$2 $5" >>"$LUMA_FAKE_IW_DIR/sets" ;;
      *) exit 1 ;;
    esac
""")


class WifiPowerServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wifi-power-"))
        self.processes = []
        self.service = None
        self.log = self.tmp / "service.log"
        sysfs = self.tmp / "sys"
        fake_radio(sysfs, "wlp1s0", "pci", "iwlwifi", "8086:272b")
        (self.tmp / "iw").mkdir()
        iw = self.tmp / "fake-iw"
        iw.write_text(FAKE_IW)
        iw.chmod(0o755)
        self.env = dict(os.environ, LUMA_VITALS_LOG="stderr", LUMA_WIFI_POWER_SYSFS=str(sysfs),
                        LUMA_WIFI_POWER_IW=str(iw), LUMA_FAKE_IW_DIR=str(self.tmp / "iw"),
                        LUMA_WIFI_POWER_QUIRKS=str(TABLE),
                        LUMA_WIFI_POWER_SLEEP_DROPIN=str(self.tmp / "sleep.conf.d/60.conf"))
        bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                               stdout=subprocess.PIPE, text=True)
        self.processes.append(bus)
        self.address = bus.stdout.readline().strip()
        self.assertTrue(self.address, "dbus-daemon printed no address")
        self.env["DBUS_SYSTEM_BUS_ADDRESS"] = self.address
        self.conn = self.connect()

    def tearDown(self):
        for process in [self.service] + self.processes[::-1]:
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()
            if process and process.stdout:
                process.stdout.close()

    def connect(self):
        return Gio.DBusConnection.new_for_address_sync(
            self.address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)

    def start(self, power):
        fake = subprocess.Popen([sys.executable, str(FAKE), self.address, power, "balanced"],
                                stdout=subprocess.PIPE, text=True)
        self.processes.append(fake)
        self.assertEqual(fake.stdout.readline().strip(), "ready")
        with open(self.log, "a") as log:
            self.service = subprocess.Popen([sys.executable, str(SERVICE)], env=self.env, stderr=log,
                                            stdout=subprocess.DEVNULL)
        self.wait_log("Checked (started)")

    def on_battery(self, value):
        self.conn.call_sync("org.luma.Test", "/org/luma/Test", "org.luma.Test", "SetOnBattery",
                            GLib.Variant("(bb)", (value, False)), None, Gio.DBusCallFlags.NONE, 5000, None)

    def call(self, conn, method, args=None, reply=None):
        return conn.call_sync(NAME, "/org/projectluma/WifiPower1", NAME, method, args,
                              GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, 5000, None)

    def lines(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def wait_log(self, text, count=1):
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            if sum(text in line for line in self.lines()) >= count:
                return
            if self.service and self.service.poll() is not None:
                self.fail(f"the service exited ({self.service.returncode}):\n" + "\n".join(self.lines()[-20:]))
            time.sleep(0.05)
        self.fail(f"the service never logged {text!r} x{count}:\n" + "\n".join(self.lines()[-20:]))

    def radio(self):
        state = self.tmp / "iw/wlp1s0"
        return state.read_text().strip() if state.exists() else "on"

    def test_mains_then_battery_then_mains(self):
        self.start("mains")
        self.assertEqual(self.radio(), "off")
        self.on_battery(True)
        self.wait_log("Wi-Fi power save on on wlp1s0: on battery and idle")
        self.assertEqual(self.radio(), "on")
        self.on_battery(False)
        self.wait_log("Wi-Fi power save off on wlp1s0: mains power", 2)
        self.assertEqual(self.radio(), "off")
        self.service.send_signal(signal.SIGTERM)
        self.assertEqual(self.service.wait(5), 0, "the service did not stop cleanly on SIGTERM")

    def test_a_hold_ends_when_its_holder_leaves_the_bus(self):
        self.start("battery")
        self.assertEqual(self.radio(), "on")
        holder = self.connect()
        self.call(holder, "Hold", GLib.Variant("(ss)", ("glide", "screen sharing")), "(u)")
        self.wait_log("Wi-Fi power save off on wlp1s0: latency hold: glide")
        holder.close_sync(None)
        self.wait_log("Latency hold ended: glide left the bus")
        self.wait_log("Wi-Fi power save on on wlp1s0: on battery and idle")
        self.assertEqual(self.radio(), "on")

    def test_release_list_and_state(self):
        self.start("battery")
        (cookie,) = self.call(self.conn, "Hold", GLib.Variant("(ss)", ("hop", "transfer")), "(u)").unpack()
        self.wait_log("latency hold: hop")
        holds = self.call(self.conn, "ListHolds", None, "(a(uss))").unpack()[0]
        self.assertEqual(holds, [(cookie, "hop", "transfer")])
        state = self.conn.call_sync(NAME, "/org/projectluma/WifiPower1", "org.freedesktop.DBus.Properties", "Get",
                                    GLib.Variant("(ss)", (NAME, "PowerSave")), GLib.VariantType("(v)"),
                                    Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
        self.assertEqual(state, {"wlp1s0": False})
        other = self.connect()
        with self.assertRaises(GLib.Error, msg="another client released someone else's hold"):
            self.call(other, "Release", GLib.Variant("(u)", (cookie,)))
        self.call(self.conn, "Release", GLib.Variant("(u)", (cookie,)))
        self.wait_log("Wi-Fi power save on on wlp1s0: on battery and idle")
        self.assertEqual(self.call(self.conn, "ListHolds", None, "(a(uss))").unpack()[0], [])


if __name__ == "__main__":
    unittest.main()
