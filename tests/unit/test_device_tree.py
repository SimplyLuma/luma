# SPDX-License-Identifier: Apache-2.0
"""tools/check-devices.py accepts the real tree and rejects each broken rule."""
import importlib.util
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("check_devices", ROOT / "tools" / "check-devices.py")
check_devices = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_devices)


@unittest.skipIf(check_devices.jsonschema is None, "jsonschema is not installed")
class DeviceTree(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        for name in ("devices", "socs"):
            shutil.copytree(ROOT / name, self.root / name,
                            ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / ".github").mkdir()
        shutil.copy(ROOT / ".github" / "CODEOWNERS", self.root / ".github" / "CODEOWNERS")
        for name in ("scripts/mobile/fp6-native-init-functions.sh", "config/mobile/fp6-ostree-source.json"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        for name in ("config/kernel", "patches/linux-milos", "patches/linux-surface-pro12"):
            shutil.copytree(ROOT / name, self.root / name)
        self.fp6 = self.root / "devices" / "fairphone" / "fp6"

    def tearDown(self):
        self.temporary.cleanup()

    def errors(self):
        checker = check_devices.Checker(self.root)
        checker.run()
        return checker.errors

    def edit(self, path, old, new):
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1))

    def assertRejected(self, needle):
        errors = self.errors()
        self.assertTrue(any(needle in e for e in errors), f"{needle!r} not in {errors}")

    def test_real_tree_is_valid(self):
        self.assertEqual(self.errors(), [])

    def test_kernel_patches_must_be_repository_diffs(self):
        patch = "patches/linux-milos/0041-scsi-ufs-qcom-power-down-ufs-during-system-suspend-on-milos.patch"
        (self.root / patch).write_text("no diff here\n")
        self.assertRejected("has no diff --git section")
        (self.root / patch).unlink()
        self.assertRejected(f"kernel patch {patch} must name a repository file")

    def test_userspace_requirements_reject_dnf_options(self):
        surface = self.root / 'devices/microsoft/sp12in/device.toml'
        self.edit(surface, 'alsa-ucm >= 1.2.16.1', '--disableexcludes=all')
        self.assertRejected('does not match')

    def test_userspace_requirements_reject_extra_commands(self):
        surface = self.root / 'devices/microsoft/sp12in/device.toml'
        self.edit(surface, 'alsa-ucm >= 1.2.16.1', 'alsa-ucm-conf; reboot')
        self.assertRejected('does not match')

    def test_unknown_manifest_key(self):
        self.edit(self.fp6 / "device.toml", 'tier = "supported"', 'tier = "supported"\ncolour = "green"')
        self.assertRejected("Additional properties are not allowed")

    def test_unknown_tier(self):
        self.edit(self.fp6 / "device.toml", 'tier = "supported"', 'tier = "official"')
        self.assertRejected("is not one of")

    def test_supported_device_needs_a_release(self):
        text = (self.fp6 / "device.toml").read_text()
        (self.fp6 / "device.toml").write_text(text.split("[[releases]]")[0])
        self.assertRejected("'releases' is a required property")

    def test_firmware_blob_is_refused(self):
        (self.fp6 / "adsp.mbn").write_bytes(b"\x7fELF")
        self.assertRejected("binary, archive or key file type")
        self.assertRejected("unexpected ['adsp.mbn']")

    def test_large_or_binary_file_is_refused(self):
        (self.fp6 / "tests" / "test_fairphone_fp6_data.py").write_bytes(b"x = 1\n\0")
        self.assertRejected("NUL bytes")

    def test_build_output_in_source_trees_is_refused(self):
        files = {
            "src/tool/helper": b"\x7fELF\x02\x01\x01" + b"\0" * 64,
            "src/tool/module.ko": b"text",
            "packaging/out/rootfs.tar.zst": b"text",
            "packaging/out/notes.txt": b"\x1f\x8b\x08" + b"\0" * 16,
            "packaging/out/data.bin": b"\0" * 257 + b"ustar\x0000",
            "src/tool/main.py": b"print('source')\n",
        }
        for name, data in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(data)
        errors = self.errors()
        for needle in ("src/tool/helper: ELF binary", "src/tool/module.ko: kernel module",
                       "packaging/out/rootfs.tar.zst: archive", "packaging/out/notes.txt: gzip data",
                       "packaging/out/data.bin: tar archive"):
            self.assertTrue(any(e.startswith(needle) for e in errors), f"{needle!r} not in {errors}")
        self.assertFalse(any("main.py" in e for e in errors), errors)

    def test_imei_shaped_number_is_refused(self):
        # A synthetic 15-digit number with a valid Luhn check digit.
        body = "00000000000001"
        number = next(body + d for d in "0123456789" if check_devices.luhn_valid(body + d))
        self.edit(self.fp6 / "device.toml", 'year = 2025', f'year = 2025\n# {number}')
        self.assertRejected("IMEI")

    def test_iccid_shaped_number_is_refused(self):
        self.edit(self.fp6 / "boot.toml", 'schema = 1', 'schema = 1\n# 89' + "0" * 17)
        self.assertRejected("ICCID")

    def test_firmware_manifest_hash_is_enforced(self):
        manifest = self.fp6 / "firmware.manifest"
        manifest.write_text(manifest.read_text() + "D\t755\t-\textra\t-\n")
        self.assertRejected("differs from firmware.manifest_sha256")

    def test_firmware_alias_cannot_escape_the_store(self):
        manifest = self.fp6 / "firmware.manifest"
        manifest.write_text(manifest.read_text() + "L\t777\t-\tescape\t../../etc/passwd\n")
        self.assertRejected("malformed 'L' row")

    def test_initramfs_script_must_match_the_recorded_hash(self):
        script = self.root / "scripts/mobile/fp6-native-init-functions.sh"
        script.write_text(script.read_text() + "# changed\n")
        self.assertRejected("differs from initramfs.init_functions_sha256")

    def test_initramfs_ostree_package_must_match_its_source_pins(self):
        self.edit(self.fp6 / "device.toml", "1.luma.2.fc44", "1.luma.9.fc44")
        self.assertRejected("initramfs.ostree_package does not match")

    def test_selinux_must_stay_enforcing(self):
        self.edit(self.fp6 / "boot.toml", '  "enforcing=1",\n', '')
        self.assertRejected("must contain 'enforcing=1'")

    def test_forbidden_argument_is_refused(self):
        self.edit(self.fp6 / "boot.toml", '"enforcing=1",', '"enforcing=1",\n  "selinux=0",')
        self.assertRejected("forbidden 'selinux=0'")

    def test_guide_may_not_erase_the_modem_store(self):
        self.edit(self.fp6 / "INSTALL.md", "fastboot flash dtbo_a", "fastboot erase modemst1\nfastboot flash dtbo_a")
        self.assertRejected("preserved partition 'modemst1'")

    def test_unknown_soc(self):
        self.edit(self.fp6 / "device.toml", 'soc = "qcom/milos"', 'soc = "qcom/sm8250"')
        self.assertRejected("has no socs/ directory")

    def test_path_and_manifest_must_agree(self):
        self.edit(self.fp6 / "device.toml", 'codename = "fp6"', 'codename = "fp5"')
        self.assertRejected("must match the directory path")

    def test_kernel_tag_names_the_device_and_release(self):
        self.edit(self.fp6 / "device.toml", 'tag = "luma-fp6-', 'tag = "luma-fp5-')
        self.assertRejected("kernel.tag must start with 'luma-kernel-' or 'luma-fp6-'")

    def test_new_device_kernel_is_a_luma_tag(self):
        with mock.patch.object(check_devices, "TRANSITIONAL_KERNELS", set()):
            errors = self.errors()
        refused = "source locks and kernel patches in this repository are refused"
        for device in ("fairphone/fp6", "microsoft/sp12in", "raspberrypi/rpi5"):
            self.assertTrue(any(e.startswith(f"devices/{device}/") and refused in e for e in errors), errors)
        self.assertTrue(any("kernel.tag must start with 'luma-kernel-'" in e for e in errors), errors)

    def test_source_locked_kernel_stays_experimental(self):
        self.edit(self.root / "devices/raspberrypi/rpi5/device.toml", 'tier = "experimental"', 'tier = "community"')
        self.assertRejected("a source-locked kernel is not on the Luma base")

    def test_new_kernel_patch_directory_is_refused(self):
        (self.root / "patches/linux-barbet").mkdir()
        (self.root / "patches/linux-barbet/0001-x.patch").write_text("diff --git a/x b/x\n")
        self.assertRejected("kernel patches go to SimplyLuma/linux")

    def distribution_kernel(self, release="7.2.11-200.fc44.aarch64", extra=""):
        """Turn the Pi 5 into a device on Fedora's unmodified kernel."""
        pi = self.root / "devices/raspberrypi/rpi5/device.toml"
        text = pi.read_text()
        start, end = text.index("[kernel]\n"), text.index("\n[boot]")
        pi.write_text(text[:start] + "[kernel]\n" + 'distribution = "fedora"\n'
                      + 'nevr = "kernel-7.2.11-200.fc44"\n' + f'release = "{release}"\n'
                      + 'dtb = "broadcom/bcm2712-rpi-5-b.dtb"\n' + extra + text[end:])

    def test_distribution_kernel_is_accepted(self):
        self.distribution_kernel()
        self.assertEqual(self.errors(), [])

    def test_distribution_kernel_release_must_match_its_package(self):
        self.distribution_kernel(release="7.2.12-200.fc44.aarch64")
        self.assertRejected("kernel.release must be '7.2.11-200.fc44.aarch64'")

    def test_distribution_kernel_refuses_luma_kernel_keys(self):
        for extra in ('config = "config/kernel/rpi5.config"\n', 'tag = "luma-rpi5-a1-7.2.11-200.fc44.aarch64"\n'):
            with self.subTest(extra=extra):
                self.distribution_kernel(extra=extra)
                self.assertRejected("kernel")

    def test_luma_kernel_still_needs_its_config(self):
        surface = self.root / "devices/microsoft/sp12in/device.toml"
        self.edit(surface, 'config = "config/kernel/surface-pro12.config"\n', '')
        self.assertRejected("kernel")

    def test_every_device_needs_an_owner(self):
        self.edit(self.root / ".github" / "CODEOWNERS", "/devices/fairphone/fp6/ @nmcmil", "")
        self.assertRejected("no entry for /devices/fairphone/fp6/")

    def test_device_needs_tests(self):
        shutil.rmtree(self.fp6 / "tests")
        self.assertRejected("missing ['tests']")


if __name__ == "__main__":
    unittest.main()
