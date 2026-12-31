# SPDX-License-Identifier: MPL-2.0
"""Whoever asks luma-call-guard from a sandboxed service has to be able to write down what it learned.

The guard stops waiting for a modem service that doesn't answer after two minutes. The clock for that is in the
guard's folder under /run. An asker that may only read there starts the two minutes anew with every question, and
waits for ever: a flat battery then ends in a hard stop."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FOLDER = "/run/luma-call-guard"
#: The services that ask, and the source that does.
ASKERS = {
    "src/luma-vitals/power-guard/luma-vitals-power-guard.service": ("src/luma-guards/src/power.rs", "calls::hold_on"),
    "src/luma-fp6-platform/root/usr/lib/systemd/system/luma-fp6-cellular-link.service":
        ("src/luma-fp6-platform/root/usr/libexec/luma-fp6-cellular-link", "CALL_GUARD"),
    "config/mobile/fp6-physical/overlay/etc/systemd/system/luma-fp6-cellular-link.service":
        ("src/luma-fp6-platform/root/usr/libexec/luma-fp6-cellular-link", "CALL_GUARD"),
}


def values(unit: str, key: str) -> list[str]:
    return " ".join(re.findall(rf"(?m)^{key}=(.*)$", (ROOT / unit).read_text())).split()


class Askers(unittest.TestCase):
    def test_every_sandboxed_asker_can_write_the_guards_folder(self):
        for unit, (source, asks) in ASKERS.items():
            with self.subTest(unit):
                self.assertIn(asks, (ROOT / source).read_text(), "doesn't ask any more: take it off the list")
                self.assertEqual(values(unit, "ProtectSystem"), ["strict"])
                self.assertIn(f"-{FOLDER}", values(unit, "ReadWritePaths"))
                # A folder that comes later isn't in the service's view of the files.
                self.assertIn("luma-call-guard.service", values(unit, "After"))

    def test_the_guards_folder_is_there_when_the_guard_counts_as_started(self):
        guard = "src/luma-guards/luma-call-guard.service"
        self.assertEqual(values(guard, "RuntimeDirectory"), ["luma-call-guard"])
        self.assertEqual(values(guard, "Type"), ["exec"])       # "simple" is up before the folder is made
        # Made anew it would be another folder than the one the askers see.
        self.assertEqual(values(guard, "RuntimeDirectoryPreserve"), ["yes"])


if __name__ == "__main__":
    unittest.main()
