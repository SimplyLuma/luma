# SPDX-License-Identifier: MPL-2.0
"""The hardware watchdog drop-in for PID 1."""
import configparser
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The package's %check has tests/ beside crash-evidence/; the repository keeps it in src/.
ROOT = next((p for p in (HERE.parent, HERE.parents[1] / "src" / "luma-vitals")
             if (p / "crash-evidence").is_dir()), HERE.parent)
DROPIN = ROOT / "crash-evidence" / "60-luma-crash-evidence-watchdog.conf"


def seconds(value):
    value = value.strip()
    for suffix, scale in (("min", 60), ("ms", 0.001), ("s", 1)):
        if value.endswith(suffix):
            return float(value[: -len(suffix)]) * scale
    return float(value)


class WatchdogDefaultTest(unittest.TestCase):
    def setUp(self):
        self.conf = configparser.ConfigParser(strict=True)
        self.conf.optionxform = str
        self.conf.read(DROPIN)

    def test_manager_arms_the_runtime_watchdog(self):
        self.assertEqual(self.conf.sections(), ["Manager"])
        self.assertEqual(self.conf["Manager"]["RuntimeWatchdogSec"], "30s")

    def test_timeout_fits_the_smallest_known_watchdog_and_a_slow_resume(self):
        timeout = seconds(self.conf["Manager"]["RuntimeWatchdogSec"])
        self.assertGreaterEqual(timeout, 20)   # firmware calls and resume
        self.assertLessEqual(timeout, 32)      # Qualcomm APSS watchdog maximum

    def test_no_device_or_reboot_setting_is_forced(self):
        # Any watchdog the kernel exposes, and systemd's own reboot default.
        self.assertEqual(set(self.conf["Manager"]), {"RuntimeWatchdogSec"})


if __name__ == "__main__":
    unittest.main()
