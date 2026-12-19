# SPDX-License-Identifier: Apache-2.0
"""Realme 6 Pro rules that the shared device checks cannot express."""
import hashlib
import json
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

    def test_cmdline_carries_the_slot_suffix(self):
        # LumaBoot appends nothing to the image's command line (the A/B slot
        # logic left with the slot partitions), and the initramfs boot flow
        # fails without exactly one slot suffix.
        self.assertIn("androidboot.slot_suffix=_a", self.boot["cmdline"]["args"])

    def test_pstore_records_stay_uncompressed(self):
        # The stock ramoops region takes scattered single-bit errors
        # across warm resets (measured on hardware); deflate-compressed
        # oops records come back unreadable, so pstore must not compress.
        self.assertIn("pstore.compress=none", self.boot["cmdline"]["args"])

    def test_boot_image_ships_ostree_prepare_root(self):
        # The donor ramdisk has no ostree tooling; without the shared
        # prepare-root wrapper in the overlay the boot fails in the initramfs.
        script = (ROOT / "scripts" / "mobile" / "build-reatoll-boot-image.sh").read_text()
        shared = ROOT / "scripts" / "mobile" / "common" / "initramfs"
        self.assertIn("ostree-prepare-root", script)
        wrapper = (shared / "ostree-prepare-root").read_text()
        self.assertTrue(wrapper.startswith("#!/bin/sh"))
        self.assertIn("readlink -f", wrapper)
        self.assertIn("ld-linux-aarch64.so.1", wrapper)
        self.assertIn("ostree-prepare-root", wrapper)

    def test_uses_the_shared_sm7125_kernel(self):
        self.assertEqual(self.device["soc"], "qcom/sm7125")
        self.assertEqual(self.soc["kernel"]["branch"], "sm7125")
        self.assertNotIn("branch", self.device["kernel"])
        self.assertTrue(self.device["kernel"]["tag"].startswith("luma-kernel-"))
        self.assertEqual(self.device["kernel"]["config"], "luma/config/sm7125.fragment")
        self.assertEqual(self.device["kernel"]["package"], "kernel-modules-luma-reatoll")

    def test_firmware_is_listed_not_shipped(self):
        rows = (DEVICE / "firmware.manifest").read_text().splitlines()
        device_files = [r.split("\t")[3] for r in rows[1:] if r.startswith("F\t")]
        self.assertEqual(len(device_files), self.device["firmware"]["files"])
        blobs = [p for p in DEVICE.rglob("*")
                 if p.suffix in (".mbn", ".mdt", ".bin", ".zst", ".jsn")]
        self.assertEqual(blobs, [])

    def test_haptics_use_the_native_device_theme(self):
        platform = ROOT / "src" / "luma-reatoll-platform" / "root"
        themes = platform / "usr/share/feedbackd/themes"
        compatibles = self.device["kit"]["compatible"]
        self.assertEqual(compatibles, ["realme,reatoll"])

        theme_path = themes / f"{compatibles[0]}.json"
        theme = json.loads(theme_path.read_text())
        self.assertEqual(theme["name"], "$device")
        self.assertEqual(theme["parent-name"], "default")
        self.assertFalse((themes / "luma.json").exists())
        self.assertFalse(
            (platform / "etc/dconf/db/luma.d/02-luma-feedbackd").exists()
        )

        for profile in theme["profiles"]:
            events = [f["event-name"] for f in profile["feedbacks"]]
            self.assertEqual(len(events), len(set(events)), profile["name"])

        quiet = next(p for p in theme["profiles"] if p["name"] == "quiet")
        button = next(
            f for f in quiet["feedbacks"] if f["event-name"] == "button-pressed"
        )
        self.assertEqual(
            button,
            {
                "type": "VibraRumble",
                "event-name": "button-pressed",
                "duration": 100,
                "magnitude": 1.0,
                "count": 1,
            },
        )

    def test_sensor_stack_uses_the_generic_ssc_recipe(self):
        patch = (ROOT / "patches/iio-sensor-proxy/0000-luma-fedora-spec.patch").read_text()
        self.assertIn("-Dssc-support=enabled", patch)
        self.assertNotIn("iio-sensor-proxy", self.device["device_repo"]["replace"])
        self.assertFalse((ROOT / "packaging/rpm/iio-sensor-proxy.spec").exists())

    def test_fingerprint_package_sources_are_pinned(self):
        lib_spec = (ROOT / "packaging/rpm/libfprint-reatoll.spec").read_text()
        self.assertIn(
            "Source0:        https://gitlab.freedesktop.org/libfprint/libfprint/"
            "-/archive/v%{version}/libfprint-v%{version}.tar.gz",
            lib_spec,
        )
        self.assertIn("Patch0:         0001-goodixqsee-driver.patch", lib_spec)
        self.assertIn("License:        LGPL-2.1-or-later", lib_spec)
        self.assertIn("Release:        1.luma.reatoll3%{?dist}", lib_spec)
        self.assertNotIn("postmarketOS-proven", lib_spec)
        patch_dir = ROOT / "patches/libfprint/reatoll"
        patch = patch_dir / "0001-goodixqsee-driver.patch"
        self.assertEqual(
            hashlib.sha256(patch.read_bytes()).hexdigest(),
            "96b9490d526d13249444d69c15f2f115a7395ca52835647fd9e5899ccba7e843",
        )
        manifest = patch_dir / "libfprint-reatoll-1.94.9-changed-files.sha256"
        self.assertEqual(len(manifest.read_text().splitlines()), 11)
        self.assertEqual(
            hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "4ba83f048fbfbcb89b3013633476e02a04ea2ba1bc1b3039532c43e956df6ea4",
        )
        fprint_spec = (ROOT / "packaging/rpm/fprintd-reatoll.spec").read_text()
        self.assertIn("Name:           fprintd-reatoll", fprint_spec)
        self.assertIn("Release:        1.luma.reatoll1.2%{?dist}", fprint_spec)
        self.assertIn(
            "https://gitlab.freedesktop.org/libfprint/fprintd/-/archive/",
            fprint_spec,
        )

    def test_kernel_module_source_manifest_is_complete(self):
        manifest = ROOT / "packaging/rpm/kernel-modules-luma-reatoll-1.20.modules.sha256"
        self.assertEqual(
            hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "e44f561a569ad7cfd6eb0a26824f0af340bff268a8e51c0a59d2e58dcb83b38f",
        )
        rows = [line.split() for line in manifest.read_text().splitlines() if line]
        self.assertEqual(len(rows), 806)
        pins = {path: digest for digest, path in rows}
        required = {
            "kernel/drivers/misc/fastrpc.ko.zst":
                "82f9f3db52a0e30b67f30dd38af3787e0d760218a761e4ba46a595e21a4be6cc",
            "kernel/drivers/misc/goodix_fp_tee.ko.zst":
                "dc6ebef01dcc0ab54eec7ff70539e3d407908bbcffec522b88398683a9bbfd63",
            "kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst":
                "03917bd2e1a2e88fac26b6254a1fc1fe68c8a15df3c95b441b64597f3405817d",
            "kernel/sound/soc/qcom/qdsp6/q6asm.ko.zst":
                "afeeab6666d0e5e75f4615a530e0944b48ad106642326077bb4fc357b6d27f11",
            "kernel/sound/soc/qcom/qdsp6/q6voice-common.ko.zst":
                "d39f4536da29cb47d7e47c0b3b911d5445cb792c16fef6a9c72ca66739cb9411",
        }
        for path, digest in required.items():
            self.assertEqual(pins.get(path), digest)
        spec = (ROOT / "packaging/rpm/kernel-modules-luma-reatoll.spec").read_text()
        self.assertIn("Release:        1.luma.reatoll1.20%{?dist}", spec)
        self.assertIn("Source1:        kernel-modules-luma-reatoll-1.20.modules.sha256", spec)
        self.assertIn("sha256sum --check --strict --quiet %{SOURCE1}", spec)
        for script_name in (
            "build-libfprint-reatoll.sh",
            "build-fprintd-reatoll.sh",
            "build-kernel-modules-luma-reatoll.sh",
        ):
            script = (ROOT / "scripts/packages" / script_name).read_text()
            self.assertIn("PHONE_ACCESSED=false", script)
            self.assertIn("PACKAGE_INSTALLED=false", script)

    def test_kernel_recipe_separates_fragments_from_deployed_payload(self):
        script = (ROOT / "scripts/packages/build-kernel-modules-luma-reatoll.sh").read_text()
        spec = (ROOT / "packaging/rpm/kernel-modules-luma-reatoll.spec").read_text()
        head = "925382a3f081ebb04c33f85c766df577346c8b6f"
        for text in (script, spec, self.guide):
            self.assertIn(head, text)
            self.assertNotIn("7312d6fb603e", text)
            self.assertNotIn(
                "0d32393376238f9850dab39f03d0b2c51b5d0c8d4d429b73aa599d28d8e810eb",
                text,
            )
        for variable, digest in {
            "luma_fragment_sha256":
                "7ff75a86483cf2aa094b5c7757209fce7ba98da5771428b5c48379d914451a64",
            "sm7125_fragment_sha256":
                "f2f770baa341ea18297d54f8167a2acce1dc2d8e56e794d1822282b25721ac4c",
            "release_fragment_sha256":
                "b06b682217d78f2b3a05a7842d352306616af29d2c3f0330becea5ef8d70a9ba",
        }.items():
            self.assertIn(f"{variable}={digest}", script)
        for fragment in ("luma.fragment", "sm7125.fragment", "release.fragment"):
            self.assertIn(fragment, script)
            self.assertIn(fragment, self.guide)
        self.assertIn(
            'make -C "$kernel_src" O="$kernel_output" ARCH=arm64 LLVM=1 defconfig',
            script,
        )
        self.assertIn(
            'make -C "$kernel_src" O="$kernel_output" ARCH=arm64 LLVM=1 olddefconfig',
            script,
        )
        self.assertIn("arch/arm64/configs/reatoll_defconfig", script)
        self.assertIn("luma/reatoll/7.2.15-luma1/config-7.2.15-luma1", script)
        for marker in (
            "FRAGMENT_CONFIG_RESOLUTION_PASS=true",
            "DEPLOYED_CONFIG_REPRODUCED=false",
            "FULL_KERNEL_RECOMPILE=false",
            "HARDWARE_GATE_PASSED=false",
            "DEPLOYED_MODULE_PAYLOAD_VERIFIED=true",
            "CROSS_HOST_BINARY_REPRODUCIBILITY_CLAIM=false",
        ):
            self.assertIn(marker, script)
        for marker in (
            "DEPLOYED_CONFIG_REPRODUCED=false",
            "FULL_KERNEL_RECOMPILE=false",
            "HARDWARE_GATE_PASSED=false",
        ):
            self.assertIn(marker, self.guide)
        self.assertIn("deployed-config equivalence", spec)
        self.assertIn("hardware gate remains open", spec)
        for unpublished in (
            "reatoll-boot851-base.dts",
            "0001-smp2p-sleepstate.patch",
            "build-deployed-dtb.sh",
        ):
            self.assertNotIn(unpublished, self.guide)

    def test_display_geometry_is_the_canonical_realme_profile(self):
        relative = Path("config/mobile/display-geometry/realme-reatoll.json")
        path = ROOT / relative
        profile = json.loads(path.read_text())
        self.assertEqual(profile["schema"], 1)
        self.assertEqual(profile["connector"], "DSI-1")
        self.assertEqual(profile["nativeWidth"], 1080)
        self.assertEqual(profile["nativeHeight"], 2400)
        self.assertEqual(
            profile["cutouts"],
            [
                {"x": 0, "y": 0, "width": 253, "height": 108},
                {"x": 987, "y": 0, "width": 93, "height": 93},
                {"x": 0, "y": 2307, "width": 93, "height": 93},
                {"x": 987, "y": 2307, "width": 93, "height": 93},
            ],
        )
        self.assertEqual(list((ROOT / "config").rglob(path.name)), [path])
        self.assertFalse(
            (ROOT / "src/luma-reatoll-platform/root/usr/share/luma/display-geometry.json").exists()
        )

    def test_platform_package_installs_and_verifies_that_profile(self):
        spec = (ROOT / "packaging/rpm/luma-reatoll-platform.spec").read_text()
        script = (ROOT / "scripts/mobile/build-reatoll-platform.sh").read_text()
        profile = json.loads(
            (ROOT / "config/mobile/display-geometry/realme-reatoll.json").read_text()
        )
        self.assertIn("Source1:        reatoll-display-geometry.json", spec)
        self.assertIn("BuildRequires:  diffutils", spec)
        self.assertIn(
            "install -D -m 0644 %{SOURCE1} "
            "%{buildroot}/usr/share/luma/display-geometry.json",
            spec,
        )
        self.assertIn("\n/usr/share/luma/display-geometry.json\n", spec)
        self.assertIn(
            "cmp -s %{SOURCE1} %{buildroot}/usr/share/luma/display-geometry.json",
            spec,
        )
        for rect in profile["cutouts"]:
            self.assertIn(f"grep -qF '{json.dumps(rect)}'", spec)

        self.assertIn(
            "geometry=$repo_root/config/mobile/display-geometry/realme-reatoll.json",
            script,
        )
        self.assertIn(
            'install -m 0644 "$geometry" '
            '"$topdir/SOURCES/reatoll-display-geometry.json"',
            script,
        )
        self.assertIn(
            'cmp -s "$geometry" "$payload_dir/usr/share/luma/display-geometry.json"',
            script,
        )
        self.assertIn("DISPLAY_GEOMETRY_SHA256=", script)
        self.assertIn("cpio cmp gcc", script)
        self.assertIn("dbus-devel diffutils gcc", script)

    def test_platform_changelog_uses_the_merge_release_token(self):
        spec = (ROOT / "packaging/rpm/luma-reatoll-platform.spec").read_text()
        release = re.search(r"^Release:\s*(\S+)", spec, re.MULTILINE)
        self.assertIsNotNone(release)
        self.assertNotIn("@RELEASE@", release.group(1))
        self.assertIn(" - 0.7.1-@RELEASE@\n", spec)


if __name__ == "__main__":
    unittest.main()
