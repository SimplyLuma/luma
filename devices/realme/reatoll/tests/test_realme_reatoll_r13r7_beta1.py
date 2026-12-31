# SPDX-License-Identifier: Apache-2.0
"""Acceptance tests for the reatoll R13+R7 Beta 1.0 kit."""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[4]
DEVICE = ROOT / "devices/realme/reatoll"
DEBUG_SRC = ROOT / "src/luma-reatoll-debug"


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


class R13R7Beta1KitTest(unittest.TestCase):
    def test_debug_source_tree_contains_only_registered_files(self):
        expected = [
            "initramfs/51-reatoll-debug-console.sh",
            "root/usr/lib/systemd/system/luma-reatoll-debug-usb-serial.service",
            "root/usr/lib/systemd/system/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf",
            "root/usr/libexec/luma-reatoll-debug-usb-serial",
        ]
        actual = sorted(
            path.relative_to(DEBUG_SRC).as_posix()
            for path in DEBUG_SRC.rglob("*")
            if path.is_file()
        )
        self.assertEqual(actual, expected)
        for relative in expected:
            self.assertIn("SPDX-License-Identifier", (DEBUG_SRC / relative).read_text())

    def test_helper_preserves_ncm_and_the_same_udc(self):
        helper = read("src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial")
        for required in (
            "DBG-USB-SERIAL-01",
            "function_name=acm.GS0",
            "configuration=$gadget/configs/c.1",
            "network_function=ncm.usb0",
            "needs_restore=1",
            "created_link=0",
            "created_link=1",
            "restore_network",
            'printf \'%s\\n\' "$udc" > "$gadget/UDC"',
            "[ -c /dev/ttyGS0 ]",
        ):
            self.assertIn(required, helper)
        self.assertNotIn("insmod ", helper)
        self.assertNotIn("pmos.debug-shell", helper)
        self.assertNotIn("sysrq", helper.lower())

    def test_helper_reserves_port_zero_before_linking(self):
        helper = read("src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial")
        for required in (
            "# The configfs instance name does not select the tty number: port_num must be 0.",
            'elif [ -e /sys/class/tty/ttyGS0 ] || [ -c /dev/ttyGS0 ]; then',
            "ttyGS0 is already allocated by another function",
            '[ "$(cat "$gadget/functions/$function_name/port_num")" = 0 ]',
            '[ -e /sys/class/tty/ttyGS0 ]',
            '[ -c /dev/ttyGS0 ]',
        ):
            self.assertIn(required, helper)
        mkdir_pos = helper.index('mkdir "$gadget/functions/$function_name"')
        port_pos = helper.index('port_num=$(cat "$gadget/functions/$function_name/port_num")', mkdir_pos)
        link_pos = helper.index('ln -s "$gadget/functions/$function_name"', port_pos)
        self.assertLess(mkdir_pos, port_pos)
        self.assertLess(port_pos, link_pos)

    def test_helper_functional_mocked_configfs(self):
        script = ROOT / "scripts/mobile/tests/test-luma-reatoll-debug-helper.sh"
        if shutil.which("bwrap") is None or shutil.which("unshare") is None:
            self.skipTest("bwrap/unshare unavailable")
        probe = subprocess.run(
            ["unshare", "-Ur", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        if probe.returncode != 0:
            self.skipTest("user namespaces unavailable")
        result = subprocess.run(
            [str(script)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        output = result.stdout + result.stderr
        if result.returncode == 77:
            self.skipTest(output)
        self.assertEqual(result.returncode, 0, output)
        for marker in (
            "PASS: success and idempotent rerun preserve NCM, UDC and ttyGS0",
            "PASS: wrong port_num rolls back ACM and restores NCM/UDC",
            "PASS: pre-existing ttyGS0 is refused before gadget reconfiguration",
        ):
            self.assertIn(marker, output)

    def test_debug_failure_paths_are_fail_open_and_rollback_is_safe(self):
        helper = read("src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial")
        hook = read("src/luma-reatoll-debug/initramfs/51-reatoll-debug-console.sh")
        restore = helper.split("restore_network() {", 1)[1].split("trap restore_network EXIT", 1)[0]
        self.assertIn('if ! "$helper"; then', hook)
        self.assertIn("continuing boot without assuming USB rollback succeeded", hook)
        self.assertIn("continuing boot without the early handshake", hook)
        self.assertNotIn('\n"$helper"\n', hook)
        self.assertIn('if [ "$created_link" -eq 1 ] && [ -L "$configuration/$function_name" ]', restore)
        self.assertIn("leaving the current configuration untouched", restore)
        self.assertLess(
            restore.index("current_udc=$(cat"),
            restore.index('rm -f "$configuration/$function_name"'),
        )
        self.assertLess(
            restore.index('if [ -n "$current_udc" ]'),
            restore.index('rm -f "$configuration/$function_name"'),
        )

    def test_early_hook_answers_one_ping_and_continues(self):
        hook = read("src/luma-reatoll-debug/initramfs/51-reatoll-debug-console.sh")
        self.assertIn("timeout 2 sh -c", hook)
        self.assertIn("DBG-USB-SERIAL-01-EARLY-OK:", hook)
        self.assertIn("continuing boot", hook)
        self.assertNotIn("pmos.debug-shell", hook)
        self.assertNotIn("run_getty", hook)
        self.assertNotIn("/tmp/continue_boot", hook)

    def test_persistent_root_getty_has_one_ordered_enablement_path(self):
        unit = read("src/luma-reatoll-debug/root/usr/lib/systemd/system/luma-reatoll-debug-usb-serial.service")
        dropin = read("src/luma-reatoll-debug/root/usr/lib/systemd/system/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf")
        spec = read("packaging/rpm/luma-reatoll-debug.spec")
        self.assertIn("WantedBy=getty.target", unit)
        self.assertIn("Before=getty.target serial-getty@ttyGS0.service", unit)
        self.assertIn("Requires=luma-reatoll-debug-usb-serial.service", dropin)
        self.assertIn("After=luma-reatoll-debug-usb-serial.service", dropin)
        self.assertIn("--autologin root", dropin)
        self.assertIn("getty.target.wants/luma-reatoll-debug-usb-serial.service", spec)
        self.assertIn("getty.target.wants/serial-getty@ttyGS0.service", spec)
        self.assertIn('= ../serial-getty@.service', spec)

    def test_official_builder_enforces_beta_and_debug_pins(self):
        builder = read("scripts/mobile/build-reatoll-boot-image.sh")
        for required in (
            "debug_helper=src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial",
            "debug_hook=src/luma-reatoll-debug/initramfs/51-reatoll-debug-console.sh",
            "debug_helper_sha256=3c21657c58502a29e293a2e1b4c4d6aba0db349b868b8b01c3c2ce66b7f6eb1a",
            "debug_hook_sha256=600082f15c13deb25aaa05543aaf7f1aee7e0a9c1c15d96f4bb8d3fdcb8b722f",
            "beta_kernel_sha256=3ec1d4ad19b13e5763b13df14cb053e19e031b44a5176759b6883b8ee25bb317",
            "beta_dtb_sha256=e2e41e7e323fc5347500a9f2f45752952c238692ddc7488dc2b77de8498a7779",
            "beta_g_serial_sha256=1294abdec7b2ba2d284f586ebc574e7293736d91f412a4366d313753341f2de1",
            'install -D -m 0755 "$repo_root/$debug_helper"',
            'install -D -m 0755 "$repo_root/$debug_hook"',
            'echo "$debug_helper_sha256  $helper" | sha256sum -c --quiet -',
            'echo "$debug_hook_sha256  $hook" | sha256sum -c --quiet -',
            'echo "$beta_g_serial_sha256  $g_serial" | sha256sum -c --quiet -',
            'echo "$beta_kernel_sha256  $kernel" | sha256sum -c --quiet -',
            'echo "$beta_dtb_sha256  $dtb" | sha256sum -c --quiet -',
            "console=ttyGS0,115200",
            "G_SERIAL_PAYLOAD_SHA256",
            "G_SERIAL_PIN_SHA256",
            "KERNEL_PIN_SHA256",
            "DTB_PIN_SHA256",
            "DEBUG_HELPER_SHA256",
            "DEBUG_HOOK_SHA256",
            "FLASH_CANDIDATE=false",
            "HARDWARE_GATE_PASSED=false",
            "PHONE_ACCESSED=false",
            "refusing to replace existing output",
            "--g-serial",
            "*.zst) ;;",
        ):
            self.assertIn(required, builder)
        self.assertNotIn("insmod /usr/lib/modules/g_serial.ko 2>/dev/null || true", builder)
        self.assertNotIn('*) install -D -m 0644 "$g_serial"', builder)

    def run_debug_builder(
        self,
        helper=None,
        hook=None,
        debug=True,
        patch_donor=False,
        patch_kernel=False,
    ):
        helper_rel = "src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial"
        hook_rel = "src/luma-reatoll-debug/initramfs/51-reatoll-debug-console.sh"
        files = [
            "scripts/mobile/build-reatoll-boot-image.sh",
            "devices/realme/reatoll/boot.toml",
            "scripts/mobile/common/initramfs/luma-ostree-boot.sh",
            "scripts/mobile/common/initramfs/hooks-extra/50-luma-ostree-default.sh",
            "scripts/mobile/common/initramfs/ostree-prepare-root",
            helper_rel,
            hook_rel,
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative in files:
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / relative, destination)
            for name in ("donor.img", "kernel.gz", "dtb.img"):
                (root / name).write_bytes(b"test")
            if helper is not None:
                (root / helper_rel).write_bytes(helper)
            if hook is not None:
                (root / hook_rel).write_bytes(hook)

            # Patch only unrelated earlier gates in the disposable copy when a
            # test needs to reach a later input pin. Production pins stay fixed.
            builder_path = root / files[0]
            if patch_donor or patch_kernel:
                builder = builder_path.read_text()
                dummy_hash = hashlib.sha256(b"test").hexdigest()
                if patch_donor:
                    old = "donor_sha256=57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a"
                    self.assertEqual(builder.count(old), 1)
                    builder = builder.replace(old, f"donor_sha256={dummy_hash}")
                if patch_kernel:
                    old = "beta_kernel_sha256=3ec1d4ad19b13e5763b13df14cb053e19e031b44a5176759b6883b8ee25bb317"
                    self.assertEqual(builder.count(old), 1)
                    builder = builder.replace(old, f"beta_kernel_sha256={dummy_hash}")
                builder_path.write_text(builder)

            command = [
                "bash",
                str(builder_path),
                "--donor",
                str(root / "donor.img"),
                "--kernel",
                str(root / "kernel.gz"),
                "--dtb",
                str(root / "dtb.img"),
                "--output",
                str(root / "output.img"),
            ]
            if debug:
                (root / "g_serial.ko.zst").write_bytes(b"test")
                command += [
                    "--debug",
                    "--g-serial",
                    str(root / "g_serial.ko.zst"),
                ]
            result = subprocess.run(
                command,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
                check=False,
            )
        return result

    def test_official_builder_debug_pin_positive_control(self):
        result = self.run_debug_builder()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("not the pinned donor boot image", result.stderr)
        for later_gate in (
            "debug helper differs",
            "debug hook differs",
            "g_serial differs",
            "Beta 1.0 Image.gz",
            "Beta 1.0 DTB",
        ):
            self.assertNotIn(later_gate, result.stderr)

    def test_official_builder_rejects_debug_helper_hash_mismatch(self):
        result = self.run_debug_builder(helper=b"tampered helper\n")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "debug helper differs from the pinned DBG-USB-SERIAL-01 source",
            result.stderr,
        )
        self.assertNotIn("not the pinned donor boot image", result.stderr)

    def test_official_builder_rejects_debug_hook_hash_mismatch(self):
        result = self.run_debug_builder(hook=b"tampered hook\n")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "debug hook differs from the pinned DBG-USB-SERIAL-01 source",
            result.stderr,
        )
        self.assertNotIn("not the pinned donor boot image", result.stderr)

    def test_official_builder_rejects_g_serial_hash_mismatch(self):
        result = self.run_debug_builder(patch_donor=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "g_serial differs from the pinned R13+R7 Beta 1.0 module",
            result.stderr,
        )
        self.assertNotIn("not the pinned donor boot image", result.stderr)
        self.assertNotIn("Beta 1.0 Image.gz", result.stderr)

    def test_official_builder_rejects_kernel_hash_mismatch(self):
        result = self.run_debug_builder(debug=False, patch_donor=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("not the pinned R13+R7 Beta 1.0 Image.gz", result.stderr)
        self.assertNotIn("not the pinned donor boot image", result.stderr)
        self.assertNotIn("Beta 1.0 DTB", result.stderr)

    def test_official_builder_rejects_dtb_hash_mismatch(self):
        result = self.run_debug_builder(
            debug=False,
            patch_donor=True,
            patch_kernel=True,
        )
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("not the pinned R13+R7 Beta 1.0 DTB", result.stderr)
        self.assertNotIn("not the pinned donor boot image", result.stderr)
        self.assertNotIn("Beta 1.0 Image.gz", result.stderr)

    def test_donor_cleaner_is_hash_pinned_and_removes_only_nested_archive(self):
        cleaner = read("scripts/mobile/clean-reatoll-donor-ramdisk.py")
        builder = read("scripts/mobile/build-reatoll-boot-image.sh")
        for required in (
            'EXPECTED_INPUT_SHA256 = "70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078"',
            'EXPECTED_REMOVED_SHA256 = "a79faa1793340308a4b7c8d6bea800ca7f83675148b1aa93c12b0c4e478aef72"',
            'REMOVED_NAME = "r.cpio"',
            "output.extend(raw_entry)",
            "if removed != 1:",
            'raise ValueError(f"refusing to replace existing output: {output_path}")',
        ):
            self.assertIn(required, cleaner)
        for required in (
            "ramdisk_cleaner=scripts/mobile/clean-reatoll-donor-ramdisk.py",
            "donor_cpio_sha256=70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078",
            "clean_donor_cpio_sha256=05718d003b705d9f39be967800c64076839026e3ac230bbcfb636bb0ac36f7f8",
            "clean_donor_ramdisk_sha256=19d980e7adcbbe4dbb3481b10e7e56ce5dc8f0645c4709c5a9618beedc61aa47",
            "ramdisk_cleaner_sha256=15a97f65d0541e2f610c3d74913884097229934c2f6e00b1954e5a0554bf1f1b",
            'python3 "$cleaner" "$work/donor-original.cpio" "$work/donor-clean.cpio"',
            'cat "$work/donor-clean.ramdisk" "$work/overlay.cpio.gz"',
            'assert final.startswith(clean_donor), "the cleaned donor ramdisk is not the prefix"',
        ):
            self.assertIn(required, builder)
        self.assertNotIn('cat "$work/in/ramdisk" "$work/overlay.cpio.gz"', builder)

    def test_boot_policy_rejects_stale_and_unapproved_tokens(self):
        boot = tomllib.loads(read("devices/realme/reatoll/boot.toml"))
        args = boot["cmdline"]["args"]
        forbidden = set(boot["cmdline"]["forbidden"])
        self.assertIn("console=tty0", args)
        self.assertIn("enforcing=1", args)
        self.assertNotIn("console=ttyGS0,115200", args)
        # Beta 2 boot.toml keeps the minimal forbidden list; the removed
        # r13r7-era tokens (pstore neutralizer, debug shell, log_buf_len,
        # sysrq) are instead rejected by the no-pstore/no-debug-shell args
        # assertions below and by the main device test suite.
        for token in (
            "selinux=0",
            "enforcing=0",
            "lsm=",
        ):
            self.assertIn(token, forbidden)
        self.assertFalse(any("pstore" in arg for arg in args))
        self.assertFalse(any("debug-shell" in arg for arg in args))

    def test_debug_package_rejects_extra_payload_and_stale_source_paths(self):
        spec = read("packaging/rpm/luma-reatoll-debug.spec")
        builder = read("scripts/packages/build-luma-reatoll-debug.sh")
        self.assertIn("BuildArch:      noarch", spec)
        self.assertIn("test -x initramfs/51-reatoll-debug-console.sh", spec)
        self.assertIn("cp -a root/. %{buildroot}/", spec)
        self.assertNotIn("root/root", spec)
        self.assertIn('find %{buildroot} -type f | wc -l)" -eq 3', spec)
        self.assertIn('find %{buildroot} -type l | wc -l)" -eq 2', spec)
        self.assertIn("root initramfs", builder)
        self.assertIn("SRPM Source0 differs", builder)
        self.assertIn("exactly three regular files", builder)
        self.assertIn("exactly two enablement links", builder)

    def test_debug_register_covers_every_source_and_removal_path(self):
        register = read("docs/mobile/reatoll-debug-usb-serial-01.md")
        for required in (
            "DBG-USB-SERIAL-01",
            "kernel-modules-luma-reatoll-r13r7-beta1.modules.sha256",
            "src/luma-reatoll-debug/initramfs/51-reatoll-debug-console.sh",
            "src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial",
            "src/luma-reatoll-debug/root/usr/lib/systemd/system/luma-reatoll-debug-usb-serial.service",
            "src/luma-reatoll-debug/root/usr/lib/systemd/system/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf",
            "packaging/rpm/luma-reatoll-debug.spec",
            "scripts/packages/build-luma-reatoll-debug.sh",
            "scripts/mobile/clean-reatoll-donor-ramdisk.py",
            "scripts/mobile/tests/test-luma-reatoll-debug-helper.sh",
            "port_num",
            "acm.usb0",
            "--autologin root",
            "root:uucp",
            "one",
        ):
            self.assertIn(required, register)

    def test_debug_package_is_explicit_and_never_a_default_install(self):
        device = tomllib.loads(read("devices/realme/reatoll/device.toml"))
        guide = read("devices/realme/reatoll/INSTALL.md")
        self.assertNotIn("luma-reatoll-debug", device["device_repo"]["install"])
        self.assertIn("rpm-ostree install --idempotent /var/tmp/$DEBUG_RPM", guide)
        self.assertIn("DBG-USB-SERIAL-01", guide)
        self.assertIn("bootbak", guide)

    def test_beta_guide_pins_match_the_merged_kernel_recipe(self):
        # Beta 2 adopted the native-rebuild 1.22 kernel-modules recipe on
        # merits: the guide must document exactly those pins, and the boot
        # image stays the release boot image (the debug package is separate).
        guide = read("devices/realme/reatoll/INSTALL.md")
        for required in (
            "5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c",
            "d9965d7836334d86de06ff6f7e1a0558068ce6c04e34da81454791f477063e01",
            "kernel-modules-luma-reatoll-1.22.modules.sha256",
            "PHONE_ACCESSED=false",
            "PACKAGE_INSTALLED=false",
            "HARDWARE_GATE_PASSED=false",
        ):
            self.assertIn(required, guide)
        self.assertNotIn("r13r7-beta1-debug.img", guide)

    def test_parity_inventory_keeps_hardware_and_exceptions_visible(self):
        inventory = read("docs/mobile/reatoll-r13r7-beta1.md")
        for area in (
            "Display cutout and safe area",
            "Cameras and actuator",
            "Display and touch",
            "Audio, UCM and haptics",
            "ADSP/CDSP FastRPC D2",
            "Fingerprint",
            "Modem and data",
            "GNSS and sensors",
            "Suspend, power and charging",
            "Waydroid and input",
            "K1-K6, D2 and R9",
            "USB serial debug",
            "Packaging, update and rollback",
            "Image, DTB, modules and boot image",
        ):
            self.assertIn(area, inventory)
        self.assertIn("PENDING", inventory)
        self.assertIn("No parity exception is approved here", inventory)
        self.assertIn("only approved donor-content exception", inventory)
        for required in (
            "69d1492865c5b594f9cf0580d3f4c0caad771fa8",
            "b833ae0fca1c51971e3ec1c56cff10151e211304",
            "5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c",
            "8c9d31ba526734457f5599b71ad607b564e4b3bc",
            "d9ff314616adf1b73624041a2874c803ae203b8c0ff5daed25a968eb5882462c",
            "57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a",
            "70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078",
            "a79faa1793340308a4b7c8d6bea800ca7f83675148b1aa93c12b0c4e478aef72",
            "05718d003b705d9f39be967800c64076839026e3ac230bbcfb636bb0ac36f7f8",
            "19d980e7adcbbe4dbb3481b10e7e56ce5dc8f0645c4709c5a9618beedc61aa47",
            "BUILDER_DIAGNOSTIC_ONLY=true",
            "FLASH_CANDIDATE=false",
        ):
            self.assertIn(required, inventory)
        self.assertNotIn("ee3d79f8a9fd4db5af73b52577215aba617075c9", inventory)
        self.assertNotIn("HARDWARE_GATE_PASSED=true", inventory)


if __name__ == "__main__":
    unittest.main()
