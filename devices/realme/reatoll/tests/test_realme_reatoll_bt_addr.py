# SPDX-License-Identifier: Apache-2.0
"""Functional tests for runtime-local BT addressing using a mocked btmgmt."""
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
SCRIPT = ROOT / "src/luma-reatoll-platform/root/usr/sbin/luma-bt-addr.sh"


def synthetic_address(octets):
    return ":".join(f"{octet:02x}" for octet in octets)


class BtAddressRuntime(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.hci = self.root / "hci0"
        self.hci.touch()
        self.state = self.root / "state"
        self.log = self.root / "btmgmt.log"
        self.mock = self.root / "btmgmt-mock"
        self.mock.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> \"$MOCK_LOG\"\n"
            "exit \"${MOCK_EXIT:-0}\"\n"
        )
        self.mock.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, exit_code=0, hci=None):
        env = os.environ.copy()
        env.update({
            "BTMGMT": str(self.mock),
            "SLEEP": "true",
            "LUMA_BT_ADDR_HCI_SYSFS": str(hci or self.hci),
            "LUMA_BT_ADDR_STATE_DIR": str(self.state),
            "MOCK_LOG": str(self.log),
            "MOCK_EXIT": str(exit_code),
        })
        return subprocess.run(
            [str(SCRIPT)], env=env, text=True, capture_output=True, check=False
        )

    def test_generated_address_is_valid_private_and_persistent(self):
        first = self.run_script()
        self.assertEqual(first.returncode, 0, first.stderr)
        address_file = self.state / "address"
        address = address_file.read_text().strip()
        self.assertRegex(address, r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
        first_octet = int(address.split(":", 1)[0], 16)
        self.assertEqual(first_octet & 1, 0)
        self.assertEqual(first_octet & 2, 2)
        self.assertEqual(stat.S_IMODE(address_file.stat().st_mode), 0o600)
        self.assertIn("public-addr " + address, self.log.read_text())
        second = self.run_script()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(address_file.read_text().strip(), address)

    def test_runtime_provided_local_address_is_used(self):
        self.state.mkdir()
        provided = synthetic_address([2, 0, 0, 0, 0, 1])
        (self.state / "address").write_text(provided + "\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("public-addr " + provided, self.log.read_text())
        self.assertEqual((self.state / "address").read_text().strip(), provided)

    def test_invalid_runtime_address_fails_before_btmgmt(self):
        self.state.mkdir()
        (self.state / "address").write_text("not-an-address\n")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_btmgmt_failure_is_not_silent(self):
        result = self.run_script(exit_code=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.log.read_text().splitlines()), 3)
        address = (self.state / "address").read_text().strip()
        self.assertNotIn(address, result.stdout + result.stderr)

    def test_missing_controller_fails(self):
        result = self.run_script(hci=self.root / "missing-hci")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / "address").exists())


if __name__ == "__main__":
    unittest.main()
