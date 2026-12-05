# SPDX-License-Identifier: Apache-2.0
"""Realme 6 Pro rules that the shared device checks cannot express."""
import re
import tomllib
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]

NAMES = {
    "userdata": "luma-nightly-<build>-aarch64-disk.sparse",
    "kit": "luma-realme-reatoll-kit.sparse",
    "boot": "luma-realme-reatoll-boot.img",
    "dtbo": "dtbo-blank.bin",
}


def toml(path):
    return tomllib.loads(path.read_text())


class RealmeReatoll(unittest.TestCase):
    def setUp(self):
        self.device = toml(DEVICE / "device.toml")
        self.boot = toml(DEVICE / "boot.toml")
        self.soc = toml(ROOT / "socs" / "qcom" / "sm7125" / "soc.toml")
        self.guide = (DEVICE / "INSTALL.md").read_text()

    def test_guide_flashes_in_the_kit_order(self):
        commands = "\n".join("fastboot " + line.format(**NAMES)
                             for line in self.device["kit"]["flash"])
        self.assertIn(commands, self.guide)

    def test_first_boot_is_fastboot_boot(self):
        # A normal restart from the bootloader would let the phone's rollback
        # logic pick the image; the first start must be the written image.
        commands = re.findall(r"^fastboot .*$", self.guide, re.M)
        self.assertTrue(commands[-1].startswith("fastboot boot "), commands[-1])
        self.assertNotIn("fastboot reboot\n```", self.guide)

    def test_identity_and_rollback_partitions_are_preserved(self):
        preserve = set(self.device["install"]["preserve"])
        self.assertLessEqual({"modemst1", "modemst2", "bootbak", "dtbobak"}, preserve)
        self.assertNotRegex(
            self.guide,
            r"fastboot\s+(flash|erase|format)(:\S+)?\s+(modemst1|modemst2|bootbak|dtbobak)\b")

    def test_a_only_board_has_no_slot_partitions(self):
        # RMX2061 ships without A/B: nothing may name slot partitions.
        self.assertEqual(self.soc["boot"]["slots"], "a-only")
        self.assertEqual(self.boot["dtbo"]["partitions"], ["dtbo"])
        kit = " ".join(self.device["kit"]["flash"])
        self.assertNotRegex(kit, r"(_a|_b|--set-active)")
        self.assertNotIn("boot_update", self.device)

    def test_blank_dtbo_matches_the_guide(self):
        dtbo = self.boot["dtbo"]
        self.assertEqual(dtbo["policy"], "blank")
        for partition in dtbo["partitions"]:
            self.assertIn(f"fastboot flash {partition} dtbo-blank.bin", self.guide)

    def test_selinux_stays_enforcing(self):
        self.assertIn("enforcing=1", self.boot["cmdline"]["args"])
        self.assertIn("selinux=0", self.boot["cmdline"]["forbidden"])
        self.assertIn("never changes `vbmeta`", self.guide)

    def test_uses_the_shared_sm7125_kernel(self):
        self.assertEqual(self.device["soc"], "qcom/sm7125")
        self.assertEqual(self.soc["kernel"]["branch"], "sm7125")
        self.assertNotIn("branch", self.device["kernel"])
        self.assertTrue(self.device["kernel"]["tag"].startswith("luma-kernel-"))

    def test_firmware_is_listed_not_shipped(self):
        rows = (DEVICE / "firmware.manifest").read_text().splitlines()
        device_files = [r.split("\t")[3] for r in rows[1:] if r.startswith("F\t")]
        self.assertEqual(len(device_files), self.device["firmware"]["files"])
        blobs = [p for p in DEVICE.rglob("*")
                 if p.suffix in (".mbn", ".mdt", ".bin", ".zst", ".jsn")]
        self.assertEqual(blobs, [])


if __name__ == "__main__":
    unittest.main()
