# SPDX-License-Identifier: Apache-2.0
"""Retroid Pocket 6 rules that the shared device checks cannot express."""
import hashlib
import re
import tomllib
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]


def toml(path):
    return tomllib.loads(path.read_text())


class RetroidPocket6(unittest.TestCase):
    def setUp(self):
        self.device = toml(DEVICE / "device.toml")
        self.boot = toml(DEVICE / "boot.toml")
        self.soc = toml(ROOT / "socs" / "qcom" / "sm8550" / "soc.toml")
        self.guide = (DEVICE / "INSTALL.md").read_text()

    def test_guide_flashes_in_the_kit_order(self):
        # build-device-kit.py names the kit files; the userdata image is the nightly's.
        names = {
            "userdata": "luma-nightly-<build>-aarch64-disk.sparse",
            "kit": "luma-rp6-<version>-kit.sparse",
            "boot": "luma-rp6-<version>-boot.img",
            "dtbo": "dtbo-blank.img",
        }
        commands = "\n".join("fastboot " + line.format(**names) for line in self.device["kit"]["flash"])
        self.assertIn(commands, self.guide)

    def test_bootloader_and_android_boot_pieces_are_never_written(self):
        preserved = set(self.device["install"]["preserve"])
        self.assertLessEqual({"abl_a", "abl_b", "xbl_a", "xbl_b", "vbmeta_a", "vbmeta_b",
                              "vendor_boot_a", "vendor_boot_b", "init_boot_a", "init_boot_b",
                              "super", "persist", "devinfo"}, preserved)
        written = {line.split()[1] for line in self.device["kit"]["flash"] if line.startswith("flash ")}
        self.assertEqual(written, {"userdata", "dtbo_a", "dtbo_b", "boot_a", "boot_b"})
        self.assertNotRegex(self.guide, r"fastboot\s+(flash|erase)\s+(abl|xbl|vbmeta|super)")
        self.assertIn("Never change `vbmeta`", self.guide)

    def test_both_slots_boot_the_same_luma_image(self):
        # The bootloader's A/B fallback must land on Luma, not on Android without its userdata.
        flash = self.device["kit"]["flash"]
        self.assertIn("flash boot_a {boot}", flash)
        self.assertIn("flash boot_b {boot}", flash)
        self.assertEqual(self.device["boot_update"]["partitions"], ["boot_a", "boot_b"])

    def test_blank_dtbo_fits_its_partition(self):
        dtbo = self.boot["dtbo"]
        self.assertEqual(dtbo["policy"], "blank")
        self.assertEqual(dtbo["size"], 12 * 1024 * 1024)
        for partition in dtbo["partitions"]:
            self.assertIn(f"fastboot flash {partition} dtbo-blank.img", self.guide)

    def test_header_2_image_with_the_dtb_inside(self):
        self.assertEqual(self.soc["boot"]["format"], "android-boot-v2")
        self.assertTrue(self.soc["boot"]["dtb_in_boot_image"])
        self.assertEqual(self.soc["boot"]["page_size"], 4096)
        self.assertEqual(self.boot["partition_size"], 96 * 1024 * 1024)
        self.assertEqual(self.boot["avb"]["vbmeta"], "untouched")

    def test_selinux_is_enforcing(self):
        self.assertIn("enforcing=1", self.boot["cmdline"]["args"])

    def test_luma_kernel_from_the_sm8550_family(self):
        kernel = self.device["kernel"]
        self.assertTrue(kernel["tag"].startswith("luma-kernel-"))
        self.assertTrue(kernel["tag"].endswith("-" + kernel["release"]))
        self.assertEqual(kernel["config_fragments"], ["luma/config/sm8550.fragment"])
        self.assertEqual(kernel["dtb"], "qcom/qcs8550-retroidpocket-rp6.dtb")
        self.assertEqual(self.soc["kernel"]["branch"], "sm8550")
        spec = (ROOT / "packaging" / "rpm" / f"{kernel['package']}.spec").read_text()
        self.assertIn(f"%global kver {kernel['release']}\n", spec)
        self.assertIn(kernel["tag"], spec)
        self.assertIn(kernel["package"], self.device["device_repo"]["install"])

    def test_kit_names_the_device_tree_compatible(self):
        self.assertEqual(self.device["kit"]["compatible"], ["retroidpocket,rp6"])

    def test_firmware_is_listed_not_shipped(self):
        manifest = (DEVICE / "firmware.manifest").read_bytes()
        self.assertEqual(hashlib.sha256(manifest).hexdigest(), self.device["firmware"]["manifest_sha256"])
        names = re.findall(r"^F\t\d+\t[0-9a-f]{64}\t(\S+)\t", manifest.decode(), re.M)
        # The paths the qcs8550-retroidpocket-rp6 device tree and its sound card ask for.
        self.assertEqual(sorted(names), sorted([
            "qcom/sm8550/AYN-Odin2-tplg.bin",
            "qcom/sm8550/ayntec/cdsp.mbn",
            "qcom/sm8550/ayntec/cdsp_dtb.mbn",
            "qcom/sm8550/retroidpocket/rp6/adsp.mbn",
            "qcom/sm8550/retroidpocket/rp6/adsp_dtb.mbn",
            "qcom/sm8550/retroidpocket/rp6/aw883xx_acf.bin",
        ]))
        spec = (ROOT / "packaging" / "rpm" / "luma-rp6-firmware.spec").read_text()
        self.assertIn("luma-rp6-firmware", self.device["device_repo"]["install"])
        self.assertIn("Requires:       linux-firmware", spec)

    def test_android_backup_reads_only(self):
        # Step 1 runs as root on the device: it may read partitions, never write one.
        text = (ROOT / "scripts" / "devices" / "collect-android-device.sh").read_text()
        script = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.assertIn("collect-android-device.sh", self.guide)
        self.assertNotRegex(script, r"of=\S*/dev/")
        self.assertNotRegex(script, r"\b(fastboot|blockdev --setrw|mkfs|wipe|format)\b")
        for line in re.findall(r"^\s*dd .*$", script, re.M):
            self.assertRegex(line, r'if="\$blocks/\$name" of="\$out/partitions/')
        # The guide puts the backup before the bootloader and the overlays back from it.
        self.assertLess(self.guide.index("## 1. Back up from Android"), self.guide.index("fastboot "))
        for slot in ("dtbo_a", "dtbo_b"):
            self.assertIn(f"fastboot flash {slot} luma-device/<name>/partitions/{slot}.img", self.guide)

if __name__ == "__main__":
    unittest.main()
