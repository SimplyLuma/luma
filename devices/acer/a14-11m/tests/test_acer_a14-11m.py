# SPDX-License-Identifier: Apache-2.0
import hashlib
import json
from pathlib import Path
import tomllib
import unittest

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]


class AcerA1411mProfile(unittest.TestCase):
    def setUp(self):
        self.device = tomllib.loads((DEVICE / 'device.toml').read_text())
        self.boot = tomllib.loads((DEVICE / 'boot.toml').read_text())

    def test_matched_kernel_and_uefi_device_tree(self):
        self.assertEqual(self.device['soc'], 'qcom/purwa')
        self.assertEqual(self.boot['format'], 'uefi')
        self.assertEqual(self.boot['uefi']['dtb'], self.device['kernel']['dtb'])
        kernel = self.device['kernel']
        self.assertEqual(kernel['tag'], 'luma-kernel-' + kernel['release'])
        spec = (ROOT / 'packaging/rpm' / (kernel['package'] + '.spec')).read_text()
        self.assertIn('%global kver ' + kernel['release'] + '\n', spec)
        self.assertIn('%global luma_kernel_config ' + kernel['config'] + '\n', spec)
        self.assertIn(kernel['dtb'].split('/')[-1], spec)
        self.assertIn('firmware_class.path=/etc/luma/device-firmware', self.boot['cmdline']['args'])

    def test_follows_the_generic_arm_image_with_its_kernel_override(self):
        self.assertEqual(self.device['updates']['ostree_ref'], 'luma/1/aarch64/nightly')
        repo = self.device['device_repo']
        self.assertEqual(repo['install'], [self.device['kernel']['package']])
        self.assertIn('kernel-core', repo['remove'])

    def test_no_firmware_is_carried(self):
        manifest = (DEVICE / 'firmware.manifest').read_bytes()
        self.assertEqual(hashlib.sha256(manifest).hexdigest(), self.device['firmware']['manifest_sha256'])
        self.assertEqual(self.device['firmware']['files'], 0)
        self.assertNotIn(b'\nF\t', manifest)
