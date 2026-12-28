#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Tests for the generated Beta 2 re-base boot builder.

The official Beta 1 builder keeps its fixed pins; the Beta 2 variant is
generated from it with the proven on-phone v24 kernel, DTB and header pins.
These tests pin that relationship and the variant's input rejection.
"""

import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
OFFICIAL = ROOT / "scripts/mobile/build-reatoll-boot-image.sh"
VARIANT_REL = "scripts/mobile/build-reatoll-beta2-boot-image.sh"
VARIANT = ROOT / VARIANT_REL
GENERATOR = ROOT / "scripts/mobile/derive-reatoll-beta2-boot-builder.py"

KERNEL_V24 = "514b8bab45e26f01fa186374e2e59c967d3bc9e5c65eea2071d1516d125bafd8"
DTB_V24 = "9ef2fa1959083325839836f1016889a8adac09220fa25c25156106d190dbfbd9"
HEADER_V24 = "6406bb15a29ca28e2330d0d1316d1806b4088f780521af4d3aec12831419b7de"
KERNEL_BETA1 = "3ec1d4ad19b13e5763b13df14cb053e19e031b44a5176759b6883b8ee25bb317"
DONOR_CPIO = "70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078"

SUPPORT_FILES = [
    "devices/realme/reatoll/boot.toml",
    "scripts/mobile/fp6-native-init-functions.sh",
    "scripts/mobile/clean-reatoll-donor-ramdisk.py",
    "scripts/mobile/common/initramfs/luma-ostree-boot.sh",
    "scripts/mobile/common/initramfs/hooks-extra/50-luma-ostree-default.sh",
    "scripts/mobile/common/initramfs/ostree-prepare-root",
]


class Beta2BootBuilderTest(unittest.TestCase):
    def test_generator_check_passes(self):
        result = subprocess.run(
            [sys.executable, str(GENERATOR), "--check"],
            cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_variant_pins_proven_v24_inputs(self):
        builder = VARIANT.read_text()
        for required in (
            "beta_kernel_sha256=" + KERNEL_V24,
            "beta_dtb_sha256=" + DTB_V24,
            "header_image_sha256=" + HEADER_V24,
            "donor_cpio_sha256=" + DONOR_CPIO,
            "this Beta 2 variant requires --donor-cpio",
            "this Beta 2 variant requires --header-image",
            "GENERATED FILE, do not edit by hand",
            "FLASH_CANDIDATE=false",
            "HARDWARE_GATE_PASSED=false",
        ):
            self.assertIn(required, builder)

    def test_official_builder_keeps_beta1_pins(self):
        builder = OFFICIAL.read_text()
        self.assertIn("beta_kernel_sha256=" + KERNEL_BETA1, builder)
        self.assertNotIn(KERNEL_V24, builder)
        self.assertNotIn(DTB_V24, builder)
        self.assertNotIn("donor-cpio", builder)

    def run_variant(self, builder_text, donor_flag=False):
        # Mirror the repo layout: the builder locates the repo root from its
        # own path, exactly as the Beta 1 helper tests do.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / VARIANT_REL
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_text(builder_text)
            for relative in SUPPORT_FILES:
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / relative, destination)
            inputs = {}
            for name in ("donor.cpio", "header.img", "kernel.gz", "dtb.img"):
                path = root / name
                path.write_bytes(b"test")
                inputs[name] = path
            command = ["bash", str(script)]
            if donor_flag:
                command += ["--donor", str(inputs["header.img"])]
            command += [
                "--donor-cpio", str(inputs["donor.cpio"]),
                "--header-image", str(inputs["header.img"]),
                "--kernel", str(inputs["kernel.gz"]),
                "--dtb", str(inputs["dtb.img"]),
                "--output", str(root / "out.img"),
            ]
            return subprocess.run(command, cwd=ROOT, capture_output=True, text=True)

    def test_variant_rejects_kernel_hash_mismatch(self):
        builder = VARIANT.read_text()
        dummy = hashlib.sha256(b"test").hexdigest()
        # Satisfy the earlier input gates with matching dummy pins so the
        # kernel gate is the one under test, as the Beta 1 helper tests do.
        builder = builder.replace(
            "donor_cpio_sha256=" + DONOR_CPIO, "donor_cpio_sha256=" + dummy)
        builder = builder.replace(
            "header_image_sha256=" + HEADER_V24, "header_image_sha256=" + dummy)
        result = self.run_variant(builder)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Beta 2 v24 kernel pin", result.stderr)

    def test_variant_rejects_donor_image_flag(self):
        result = self.run_variant(VARIANT.read_text(), donor_flag=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not accept --donor", result.stderr)


if __name__ == "__main__":
    unittest.main()
