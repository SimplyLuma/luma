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
        self.assertIn("flash-step generator accept this exact", self.guide)
        self.assertNotIn("flash grammar cannot represent", self.guide)

    def test_guide_flash_commands_use_required_split_size(self):
        commands = re.findall(r"^fastboot .*$", self.guide, re.M)
        flashes = [command for command in commands if " flash " in command]
        # The canonical install block plus the deploy runbook's legal boot
        # re-flashes all carry the mandatory split size, in both documented
        # command styles.
        self.assertGreaterEqual(len(flashes), 3)
        for command in flashes:
            self.assertTrue(
                command.startswith("fastboot -S 8M flash ")
                or command.startswith('fastboot -S 8M -s "$SERIAL" flash '),
                command,
            )
        self.assertTrue(commands[-1].endswith("reboot"), commands[-1])
        self.assertTrue(all(step.startswith("-S 8M flash ") or step == "reboot"
                            for step in self.device["kit"]["flash"]))

    def test_validated_flash_sequence_is_pinned(self):
        self.assertEqual(self.device["kit"]["flash"], [
            "-S 8M flash userdata {userdata}",
            "-S 8M flash userdata {kit}",
            "-S 8M flash boot {boot}",
            "reboot",
        ])

    def test_first_boot_flashes_boot_then_reboots(self):
        # Authoritative phone procedure: flash the boot partition, then reboot.
        # RAM boot and bootloader continue are unsafe on this device.
        commands = re.findall(r"^fastboot .*$", self.guide, re.M)
        # The canonical install block ends with plain fastboot reboot; the
        # deploy runbook's later reboot variants are reboots too, never
        # fastboot boot or fastboot continue.
        self.assertIn("fastboot reboot" + chr(10), self.guide)
        self.assertTrue(commands[-1].endswith("reboot"), commands[-1])
        self.assertFalse(any(
            command.startswith(("fastboot boot ", "fastboot continue"))
            for command in commands
        ))

    def test_identity_and_rollback_partitions_are_preserved(self):
        preserve = set(self.device["install"]["preserve"])
        self.assertLessEqual(
            {"modemst1", "modemst2", "dtbo", "bootbak", "dtbobak"}, preserve
        )
        self.assertNotRegex(
            self.guide,
            r"(?i)(?:\bfastboot\b|\$(?:\{FASTBOOT\}|FASTBOOT))(?=\s)[^\n]*?\b(?:flash|erase|format)(?::\S+)?\s+(modemst1|modemst2|dtbo|bootbak|dtbobak)(?:_[a-z0-9]+)*\b")

    def test_a_only_board_has_no_slot_partitions(self):
        # RMX2061 ships without A/B: nothing may name slot partitions. The
        # stock bootbak/dtbobak pair is preserved untouched; Luma never
        # writes bootbak, so the kit sequence cannot contain it.
        self.assertEqual(self.soc["boot"]["slots"], "a-only")
        self.assertEqual(self.boot["dtbo"]["partitions"], ["dtbo"])
        kit = " ".join(self.device["kit"]["flash"])
        self.assertNotIn("bootbak", kit)
        self.assertNotRegex(kit, r"(_a|_b|--set-active)")
        self.assertNotIn("boot_update", self.device)

    def test_stock_dtbo_is_never_flashed(self):
        dtbo = self.boot["dtbo"]
        self.assertEqual(dtbo["policy"], "stock")
        self.assertIn("dtbo", self.device["install"]["preserve"])
        kit = "\n".join(self.device["kit"]["flash"])
        self.assertNotIn("dtbo", kit)
        self.assertNotRegex(self.guide, r"(?i)(?:\bfastboot\b|\$(?:\{FASTBOOT\}|FASTBOOT))(?=\s)[^\n]*?\b(?:flash|erase)(?::\S+)?\s+dtbo(?:_[a-z0-9]+)*\b")
        self.assertNotRegex(self.guide, r"(?i)(?:\bfastboot\b|\$(?:\{FASTBOOT\}|FASTBOOT))(?=\s)[^\n]*?\b(?:flashall|update)\b")
        self.assertNotIn("dtbo-blank", self.guide)
        self.assertIn("2f329d4db1202b78162f5e6de70fa3a1", self.guide)

    def test_selinux_stays_enforcing(self):
        self.assertIn("enforcing=1", self.boot["cmdline"]["args"])
        self.assertIn("selinux=0", self.boot["cmdline"]["forbidden"])
        self.assertIn("never changes `vbmeta`", self.guide)

    def test_cmdline_carries_the_slot_suffix(self):
        # LumaBoot appends nothing to the image's command line (the A/B slot
        # logic left with the slot partitions), and the initramfs boot flow
        # fails without exactly one slot suffix.
        self.assertIn("androidboot.slot_suffix=_a", self.boot["cmdline"]["args"])

    def test_pstore_is_absent_from_cmdline(self):
        # pstore/ramoops was dropped entirely: the device tree has no
        # ramoops reserved-memory node and CONFIG_PSTORE is not set, so
        # no pstore command-line argument may remain.
        for arg in self.boot["cmdline"]["args"]:
            self.assertNotIn("pstore", arg)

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

    def test_kernel_tag_is_blocked_until_upstream_adoption(self):
        self.assertEqual(self.device["soc"], "qcom/sm7125")
        self.assertEqual(self.soc["kernel"]["branch"], "sm7125")
        self.assertNotIn("branch", self.device["kernel"])
        self.assertEqual(self.device["kernel"]["tag"], "luma-kernel-7.2.15-luma1")
        self.assertNotIn("commit", self.device["kernel"])
        manifest = (DEVICE / "device.toml").read_text()
        self.assertIn("BLOCKED on upstream kernel release/PR adoption", manifest)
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
        lib_spec = (ROOT / "packaging/rpm/libfprint.spec").read_text()
        self.assertIn(
            "Source0:        https://gitlab.freedesktop.org/libfprint/libfprint/"
            "-/archive/v%{version}/libfprint-v%{version}.tar.gz",
            lib_spec,
        )
        self.assertIn("Patch0:         0001-goodixqsee-driver.patch", lib_spec)
        self.assertIn("License:        LGPL-2.1-or-later", lib_spec)
        self.assertIn("Release:        1.luma.reatoll12%{?dist}", lib_spec)
        self.assertIn("Name:           libfprint\n", lib_spec)
        self.assertIn("Provides:       libfprint-reatoll = %{version}-%{release}", lib_spec)
        self.assertIn(
            "Obsoletes:      libfprint-reatoll <= %{version}-%{release}\n", lib_spec
        )
        self.assertNotIn("postmarketOS-proven", lib_spec)
        patch_dir = ROOT / "patches/libfprint/reatoll"
        patch = patch_dir / "0001-goodixqsee-driver.patch"
        self.assertEqual(
            hashlib.sha256(patch.read_bytes()).hexdigest(),
            "5b1ef5f7cb667190b59217f3a340610c8aa165bc81efd5422adf8d0034ca56c5",
        )
        manifest = patch_dir / "libfprint-reatoll-1.94.9-changed-files.sha256"
        self.assertEqual(len(manifest.read_text().splitlines()), 11)
        self.assertEqual(
            hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "540442650150128932587b2c81dd04a4368e9d6e32d7844bb4353f5ef21bec2d",
        )
        fprint_spec = (ROOT / "packaging/rpm/fprintd.spec").read_text()
        self.assertIn("Name:           fprintd\n", fprint_spec)
        self.assertIn("%package -n fprintd-pam\n", fprint_spec)
        self.assertIn("Provides:       fprintd-reatoll = %{version}-%{release}", fprint_spec)
        self.assertIn(
            "Obsoletes:      fprintd-reatoll <= %{version}-%{release}\n", fprint_spec
        )
        self.assertIn("Release:        1.luma.reatoll1.8%{?dist}", fprint_spec)
        self.assertIn(
            "https://gitlab.freedesktop.org/libfprint/fprintd/-/archive/",
            fprint_spec,
        )

    def test_device_repo_requests_real_base_package_names(self):
        # scripts/devices/build-device-kit.py compares exact RPM %{name}
        # values, so every requested replacement must be a real spec name.
        # Subpackages declared with %package -n count as real names too.
        replace = self.device["device_repo"]["replace"]
        self.assertEqual(replace, ["libfprint", "fprintd", "fprintd-pam"])
        declared = set()
        for spec in (ROOT / "packaging/rpm").glob("*.spec"):
            for line in spec.read_text().splitlines():
                if line.startswith("Name:"):
                    declared.add(line.split(None, 1)[1].strip())
                elif line.startswith("%package -n "):
                    declared.add(line.split(None, 2)[2].strip())
        self.assertLessEqual(set(replace), declared)

    def test_kit_does_not_ship_libssc(self):
        self.assertNotIn("libssc", self.device["device_repo"]["install"])
        self.assertFalse((ROOT / "packaging/rpm/libssc.spec").exists())

    def test_camera_bringup_follows_the_s5k3m5_lineage(self):
        # Phone-verified lineage: the flashed donor DTB binds samsung,s5k3m5
        # and the running v24 kernel builds s5k3m5.ko; the never-deployed
        # s5k3m5sx rename (tied to the diverged git-tree DTS) is reverted.
        here = ROOT / "src/luma-reatoll-platform/root"
        script = (here / "usr/sbin/luma-camera-bringup.sh").read_text()
        modules = [line for line in script.splitlines() if line.startswith("for m in ")]
        self.assertTrue(modules)
        self.assertIn(" s5k3m5 ", modules[0] + " ")
        # The script must never LOAD s5k3m5sx; comments documenting the
        # revert of the never-deployed rename are legitimate.
        self.assertNotIn("s5k3m5sx", modules[0])
        self.assertNotIn("modprobe s5k3m5sx", script)
        self.assertTrue((here / "etc/libcamera/ipa/simple/s5k3m5.yaml").is_file())
        self.assertFalse((here / "etc/libcamera/ipa/simple/s5k3m5sx.yaml").exists())

    def test_kernel_module_source_manifest_is_complete(self):
        manifest = ROOT / "packaging/rpm/kernel-modules-luma-reatoll-1.24.modules.sha256"
        self.assertEqual(
            hashlib.sha256(manifest.read_bytes()).hexdigest(),
            "add71adeb2e727e0e8d9ea8675e36136c7c50352311f9caaf2496a5a8ccdeb7b",
        )
        rows = [line.split() for line in manifest.read_text().splitlines() if line]
        self.assertEqual(len(rows), 806)
        pins = {path: digest for digest, path in rows}
        required = {
            "kernel/drivers/media/i2c/s5k3m5.ko.zst":
                "8d7334a2914ee73a56038c83dbbfeab46d474e1a09450a9f9e3fc3c6df88b396",
            "kernel/drivers/misc/fastrpc.ko.zst":
                "efc8b02aeb6830719a8e68d3b69deab1e25696caffe33b675cd0bde8e05d631d",
            "kernel/drivers/misc/goodix_fp_tee.ko.zst":
                "a03af4bd0bacd4a1059f11c548f0e6349ccf6622c59d69b2caca87c81f3f2f1f",
            "kernel/drivers/usb/gadget/legacy/g_serial.ko.zst":
                "e6c1d3720a5ef7bb7c771351429680b52dde6fd806a8b559775b4bfa44df2eb3",
            "kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst":
                "9bb31c38b39103f0cb9b260ec1109e154fc7333b978e4708fd9b6ca3b3699407",
            "kernel/sound/soc/qcom/qdsp6/q6asm.ko.zst":
                "3212d7068ec50a1da66fb8f688ad7a7507d04b18e357f47fa0aeda3fd9e364bd",
            "kernel/sound/soc/qcom/qdsp6/q6voice-common.ko.zst":
                "2fd0141af18c205f5f9563bd9491f1b3e7452b26d182655ec81fdc44f3ec6c25",
        }
        for path, digest in required.items():
            self.assertEqual(pins.get(path), digest)
        self.assertNotIn("kernel/drivers/media/i2c/s5k3m5sx.ko.zst", pins)
        spec = (ROOT / "packaging/rpm/kernel-modules-luma-reatoll.spec").read_text()
        self.assertIn("Release:        1.luma.reatoll1.24%{?dist}", spec)
        self.assertIn("Source1:        kernel-modules-luma-reatoll-1.24.modules.sha256", spec)
        self.assertIn("sha256sum --check --strict --quiet %{SOURCE1}", spec)
        self.assertIn("s5k3m5.ko.zst", spec)
        # The spec must not ship s5k3m5sx, but its negative existence check
        # (test ! -e .../s5k3m5sx.ko.zst) is a legitimate, required pin.
        self.assertIn("test ! -e $m/kernel/drivers/media/i2c/s5k3m5sx.ko.zst", spec)
        self.assertNotIn("test -f $m/kernel/drivers/media/i2c/s5k3m5sx.ko.zst", spec)
        for script_name in (
            "build-libfprint-reatoll.sh",
            "build-fprintd-reatoll.sh",
            "build-kernel-modules-luma-reatoll.sh",
        ):
            script = (ROOT / "scripts/packages" / script_name).read_text()
            self.assertIn("PHONE_ACCESSED=false", script)
            self.assertIn("PACKAGE_INSTALLED=false", script)

    def test_kernel_recipe_pins_the_native_rebuild_lineage(self):
        # The running K3 Image stays fixed while only the validated s5k3m5
        # module is replaced. Image and module source heads are distinct;
        # earlier v24/R9 lineage remains historical evidence only.
        script = (ROOT / "scripts/packages/build-kernel-modules-luma-reatoll.sh").read_text()
        spec = (ROOT / "packaging/rpm/kernel-modules-luma-reatoll.spec").read_text()
        image_head = "7858e675021109dc71d185721594d425f5417ec3"
        module_head = "3829a35b3219c33ecbb6de45d76da51fa71e57b0"
        config_sha256 = "d9965d7836334d86de06ff6f7e1a0558068ce6c04e34da81454791f477063e01"
        image_md5 = "f905010abd38acb285df265ed59b6411"
        for text in (script, spec, self.guide):
            self.assertIn(image_head, text)
            self.assertIn(module_head, text)
            self.assertIn(config_sha256, text)
            self.assertIn(image_md5, text)
        # The retired R9 lineage may survive only as historical changelog
        # text; the active recipe (the script) must not carry it.
        for absent in (
            "ee3d79f8a9fd", "1ad0531486", "d5d8d2157d",
            "0d32393376238f9850dab39f03d0b2c51b5d0c8d4d429b73aa599d28d8e810eb",
        ):
            self.assertNotIn(absent, script)
        for variable, digest in {
            "expected_config_sha256":
                "d9965d7836334d86de06ff6f7e1a0558068ce6c04e34da81454791f477063e01",
            "expected_image_sha256":
                "223babc65100d79af3423713a24eb5657651b5a3013c77fc56fadd7c9772c759",
            "expected_image_md5":
                "f905010abd38acb285df265ed59b6411",
            "manifest_sha256":
                "add71adeb2e727e0e8d9ea8675e36136c7c50352311f9caaf2496a5a8ccdeb7b",
            "spec_sha256":
                "d320ff50820bb5bf6219b58533622098a78c925fb16a0ea48f6c3e90d594f0b1",
        }.items():
            self.assertIn(f"{variable}={digest}", script)
        # The R9 fragment-resolution flow is gone from the recipe.
        for absent in (
            "merge_config", "luma.fragment", "sm7125.fragment",
            "release.fragment", "parity_fragment", "olddefconfig",
            "accepted_config_sha256s", "reatoll_defconfig",
        ):
            self.assertNotIn(absent, script)
        for marker in (
            "RUNNING_KERNEL_IMAGE_UNCHANGED=true",
            "BOOT_PARTITION_FLASHED=false",
            "NATIVE_REBUILD_CONFIG_SHA256",
            "NATIVE_REBUILD_IMAGE_SHA256",
            "FULL_KERNEL_RECOMPILE=false",
            "MODULE_BUILD_EVIDENCE_SCOPE=external_native_rebuild_tree",
            "MODULE_BUILD_PERFORMED_BY_PACKAGING=false",
            "PAYLOAD_FILE_ALLOWLIST_VERIFIED=true",
            "HARDWARE_GATE_PASSED=false",
            "MODULE_PAYLOAD_VERIFIED=true",
            "SRPM_PUBLICATION_CANDIDATE=false",
            "CROSS_HOST_BINARY_REPRODUCIBILITY_CLAIM=false",
        ):
            self.assertIn(marker, script)
        self.assertIn("expected-payload-files.sorted", script)
        self.assertIn("actual-packaged-files.sorted", script)
        self.assertIn("modules.weakdep", script)
        self.assertIn('test "$(wc -l < "$check_tmp/actual")" -eq 820', spec)
        self.assertIn("find . -type f -printf '%%P\\n'", spec)
        self.assertNotIn("find . -type f -printf '%P\\n'", spec)
        self.assertIn("LUMA_REATOLL_KERNEL_MODULES_BUILD_VERSION=8", script)
        self.assertIn('check_sha256 "$spec_sha256" "$spec_file"', script)
        self.assertIn("Independent critical pins: a regenerated Source1 cannot silently move these.", spec)
        self.assertIn("e6c1d3720a5ef7bb7c771351429680b52dde6fd806a8b559775b4bfa44df2eb3  kernel/drivers/usb/gadget/legacy/g_serial.ko.zst", spec)
        self.assertIn("s5k3m5.ko.zst", spec)
        # The spec must not ship s5k3m5sx, but its negative existence check
        # (test ! -e .../s5k3m5sx.ko.zst) is a legitimate, required pin.
        self.assertIn("test ! -e $m/kernel/drivers/media/i2c/s5k3m5sx.ko.zst", spec)
        self.assertNotIn("test -f $m/kernel/drivers/media/i2c/s5k3m5sx.ko.zst", spec)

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
