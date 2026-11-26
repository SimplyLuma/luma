# SPDX-License-Identifier: Apache-2.0
"""Fairphone 6 rules that the shared device checks cannot express."""
import hashlib
import re
import tomllib
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]


def toml(path):
    return tomllib.loads(path.read_text())


class FairphoneFp6(unittest.TestCase):
    def setUp(self):
        self.device = toml(DEVICE / "device.toml")
        self.boot = toml(DEVICE / "boot.toml")
        self.soc = toml(ROOT / "socs" / "qcom" / "milos" / "soc.toml")
        self.guide = (DEVICE / "INSTALL.md").read_text()

    def kit_release(self):
        return [release for release in self.device["releases"] if "kit_image" in release][-1]

    def test_install_guide_is_the_newest_kit_guide(self):
        # INSTALL.md is published beside the newest device kit and links its files.
        release = self.kit_release()
        self.assertTrue(release["guide"].endswith("/INSTALL.md"), release["guide"])
        for key in ("kit_image", "boot_image", "dtbo_image"):
            self.assertIn(release[key], self.guide)

    def test_guide_flashes_in_the_kit_order(self):
        release = self.kit_release()
        names = {
            "userdata": "luma-nightly-<build>-aarch64-disk.sparse",
            "kit": release["kit_image"].rsplit("/", 1)[1],
            "boot": release["boot_image"].rsplit("/", 1)[1],
            "dtbo": release["dtbo_image"].rsplit("/", 1)[1],
        }
        commands = "\n".join("fastboot " + line.format(**names) for line in self.device["kit"]["flash"])
        self.assertIn(commands, self.guide)

    def test_first_boot_is_fastboot_boot_so_the_modem_store_survives(self):
        # A normal first restart lets the bootloader wipe modemst (the IMEI).
        commands = re.findall(r"^fastboot .*$", self.guide, re.M)
        self.assertTrue(commands[-1].startswith("fastboot boot "), commands[-1])
        self.assertNotIn("fastboot reboot\n```", self.guide)

    def test_guide_keeps_modemst_and_never_touches_identity(self):
        self.assertIn("/erase modemst/d", self.guide)
        self.assertLessEqual({"modemst1", "modemst2"}, set(self.device["install"]["preserve"]))
        self.assertNotRegex(self.guide, r"fastboot\s+(flash|erase)\s+(modemst|fsg|fsc|persist)")

    def test_blank_dtbo_matches_the_guide(self):
        dtbo = self.boot["dtbo"]
        self.assertEqual(dtbo["policy"], "blank")
        self.assertTrue(self.kit_release()["dtbo_image"].endswith("/dtbo-blank.bin"))
        for partition in dtbo["partitions"]:
            self.assertIn(f"fastboot flash {partition} dtbo-blank.bin", self.guide)

    def test_boot_partition_fits_the_image(self):
        self.assertEqual(self.boot["partition_size"], 96 * 1024 * 1024)
        self.assertEqual(self.boot["avb"]["vbmeta"], "untouched")
        self.assertIn("never change `vbmeta`", self.guide)

    def test_selinux_is_enforcing(self):
        self.assertIn("enforcing=1", self.boot["cmdline"]["args"])

    def test_kernel_is_the_luma_kernel(self):
        # docs/kernel.md "Release build": a luma-kernel release tag, no kernel
        # patches here; config and fragments are paths in the tag's tree, in
        # release order (shared, every family, release).
        kernel = self.device["kernel"]
        self.assertEqual(kernel["tag"], "luma-kernel-" + kernel["release"])
        self.assertEqual(kernel["config"], "arch/arm64/configs/defconfig")
        fragments = kernel["config_fragments"]
        self.assertEqual(fragments[0], "luma/config/luma.fragment")
        self.assertEqual(fragments[-1], "luma/config/release.fragment")
        self.assertIn("luma/config/milos.fragment", fragments)
        self.assertEqual(fragments[1:-1], sorted(fragments[1:-1]))
        self.assertNotIn("patches", kernel)
        self.assertNotIn("dtb_overlays", kernel)
        self.assertFalse((ROOT / "patches" / "linux-milos").exists())

    def test_fuse_is_built_in(self):
        # rpm-ostree runs package scripts under rofiles-fuse, before
        # kernel-modules-luma-fp6 (which would carry fuse.ko) is layered.
        # luma/config/luma.fragment and milos.fragment set CONFIG_FUSE_FS=y.
        spec = (ROOT / "packaging" / "rpm" / "kernel-modules-luma-fp6.spec").read_text()
        self.assertIn("test ! -e $m/kernel/fs/fuse/fuse.ko.zst", spec)

    def test_sensor_stack_is_built(self):
        # Auto-rotate and automatic brightness read these through iio-sensor-proxy.
        # The drivers are milos branch commits; the spec checks the modules.
        spec = (ROOT / "packaging" / "rpm" / "kernel-modules-luma-fp6.spec").read_text()
        for module in ("i2c/busses/i2c-gpio", "spi/spi-gpio", "iio/imu/inv_icm42600/inv-icm42600-spi",
                       "iio/light/stk3310", "iio/magnetometer/qmc6308", "iio/pressure/dps310"):
            self.assertIn(module, spec)

    def test_firewalld_netfilter_modules_are_built(self):
        # firewalld loads no ruleset without the inet fib match and the
        # conntrack helpers of the services its default zone allows.
        # luma/config/luma.fragment sets them; the spec checks the modules.
        spec = (ROOT / "packaging" / "rpm" / "kernel-modules-luma-fp6.spec").read_text()
        helpers = ("amanda", "ftp", "h323", "irc", "netbios_ns", "pptp", "sane", "sip", "snmp", "tftp")
        for module in ("nft_fib_inet", *(f"nf_conntrack_{h}" for h in helpers)):
            self.assertRegex(spec, rf"(?m)^(for k in|    ).*\b{module}\b")
        self.assertIn("test -f $m/kernel/net/netfilter/$k.ko.zst", spec)

    def test_uses_the_shared_milos_kernel(self):
        self.assertEqual(self.device["soc"], "qcom/milos")
        self.assertEqual(self.soc["kernel"]["branch"], "milos")
        self.assertNotIn("branch", self.device["kernel"])

    def test_initramfs_overlay_sources_are_in_this_tree(self):
        # The third cpio archive in the boot image's ramdisk replaces
        # postmarketOS's /init_functions.sh with this file, byte for byte.
        initramfs = self.device["initramfs"]
        script = (ROOT / initramfs["init_functions"]).read_bytes()
        self.assertEqual(hashlib.sha256(script).hexdigest(), initramfs["init_functions_sha256"])
        self.assertIn(b"luma_verify_firmware_store", script)
        self.assertIn(self.device["firmware"]["store"].encode(), script)
        self.assertTrue((ROOT / "patches" / "ostree").is_dir())
        self.assertTrue((ROOT / "packaging" / "rpm" / "ostree-fp6.spec").is_file())

    def test_firmware_is_listed_not_shipped(self):
        rows = (DEVICE / "firmware.manifest").read_text().splitlines()
        device_files = [r.split("\t")[3] for r in rows[1:] if r.startswith("F\t")]
        fp6 = [p for p in device_files if p.startswith(self.soc["firmware"]["directory"] + "/fairphone/fp6/")]
        self.assertEqual(len(device_files), self.device["firmware"]["files"])
        self.assertGreater(len(fp6), 100)
        blobs = [p for p in DEVICE.rglob("*") if p.suffix in (".mbn", ".mdt", ".bin", ".zst", ".jsn")]
        self.assertEqual(blobs, [])


if __name__ == "__main__":
    unittest.main()
