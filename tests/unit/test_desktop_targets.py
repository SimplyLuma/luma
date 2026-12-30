# SPDX-License-Identifier: Apache-2.0
"""Architecture selection must preserve releases and isolate update identities."""
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('desktop_target', ROOT / 'scripts/os/lib/desktop_target.py')
target = importlib.util.module_from_spec(spec)
spec.loader.exec_module(target)


class DesktopTargets(unittest.TestCase):
    @staticmethod
    def arm_only():
        """Packages for ARM images only (desktop-targets.json hardware_packages), such as the phones' call audio."""
        scoped = target.target(ROOT, 'aarch64')[1]
        return {name for name, architectures in scoped.items() if architectures == ['aarch64']}

    def test_existing_x86_selection_is_unchanged(self):
        # Hardware-target packages (desktop-targets.json) are never in a generic image.
        owned = target.device_package_names(ROOT) | self.arm_only()
        self.assertEqual(target.packages(ROOT, 'x86_64'),
                         [p for p in target.lines(ROOT / 'config/desktop/packages.txt') if target.package_name(p) not in owned])
        self.assertFalse(any(p.endswith('.aarch64') for p in target.packages(ROOT, 'x86_64')))
        self.assertEqual(target.packages(ROOT, 'x86_64', fedora=True),
                         target.lines(ROOT / 'config/os/fedora-packages.txt') + target.fedora_kernel(ROOT, 'x86_64'))
        old = dict(line.split('=', 1) for line in target.lines(ROOT / 'config/os/release.env'))
        # New installations use the arch URL; every other x86 contract field stays identical.
        old['LUMA_OS_GRAPH_PREFIX'] += '/x86_64'
        self.assertEqual(target.contract(ROOT, 'x86_64'), old)

    def test_arm_uses_same_releases_and_noarch_packages(self):
        original = target.packages(ROOT, 'x86_64')
        everything = target.packages(ROOT, 'aarch64')
        arm_only = self.arm_only()
        self.assertIn('callaudiod', {target.package_name(p) for p in everything})
        actual = [p for p in everything if target.package_name(p) not in arm_only]
        self.assertEqual(actual, [p.removesuffix('.x86_64') + '.aarch64' if p.endswith('.x86_64') else p
                                  for p in original
                                  if target.package_name(p) not in ('intel-crashlog', 'libva-intel-media-driver', 'wine-mono')])
        self.assertFalse(any(p.endswith('.x86_64') for p in everything))
        self.assertFalse(any('surfacepreview' in p for p in actual))

    def test_arm_fedora_exact_pins_follow_target(self):
        values = target.packages(ROOT, 'aarch64', fedora=True)
        self.assertIn('gstreamer1-1.28.7-1.fc44.aarch64', values)
        self.assertIn('greenboot', values)

    def test_image_and_installer_share_one_fedora_kernel(self):
        releases = set()
        for architecture, name in (('x86_64', 'runtime-kernel.env'), ('aarch64', 'runtime-kernel-aarch64.env')):
            pin = dict(line.split('=', 1) for line in target.lines(ROOT / 'config/install/atlas' / name) if '=' in line)
            release = pin['ATLAS_RUNTIME_KERNEL_NVR']
            values = [p for p in target.packages(ROOT, architecture, fedora=True)
                      if target.package_name(p) in target.KERNEL_PACKAGES]
            self.assertEqual(values, [f'{p}-{release}.{architecture}' for p in target.KERNEL_PACKAGES])
            self.assertIn(f'/{release.replace("-", "/", 1)}/{architecture}', pin['ATLAS_RUNTIME_KERNEL_BASE_URL'])
            releases.add(release)
        self.assertEqual(len(releases), 1)

    def test_a_device_kernel_replaces_the_fedora_kernel(self):
        values = target.packages(ROOT, 'aarch64', fedora=True, hardware_target='raspberrypi,rpi5')
        self.assertFalse([p for p in values if target.package_name(p) in target.KERNEL_PACKAGES])

    def test_every_desktop_has_the_controller_rules(self):
        """Steam, Wine and emulators cannot bring these themselves; without them they report it or find no pad."""
        for architecture in ('x86_64', 'aarch64'):
            self.assertIn('steam-devices', target.packages(ROOT, architecture, fedora=True), architecture)

    def test_arm_update_ref_and_graph_are_isolated(self):
        values = target.contract(ROOT, 'aarch64')
        self.assertEqual(values['LUMA_OS_REF_PREFIX'], 'luma/1/aarch64')
        self.assertEqual(values['LUMA_OS_GRAPH_PREFIX'], 'os/graph/aarch64')
        self.assertIn('arch=aarch64', values['LUMA_OS_HUB_GRAPH_URL_TEMPLATE'])
        self.assertTrue(values['LUMA_OS_BASE_IMAGE_TAG'].endswith('-aarch64'))
        self.assertEqual(values['LUMA_OS_RELEASE_KEY_FINGERPRINT'], target.contract(ROOT, 'x86_64')['LUMA_OS_RELEASE_KEY_FINGERPRINT'])

    def test_shell_consumers_receive_same_target(self):
        command = '. scripts/os/lib/common.sh; luma_os_select_architecture aarch64; luma_os_channel_ref nightly; luma_os_desktop_packages'
        result = subprocess.run(['bash', '-ec', command], cwd=ROOT, text=True, capture_output=True, check=True)
        values = result.stdout.splitlines()
        self.assertEqual(values[0], 'luma/1/aarch64/nightly')
        self.assertEqual(values[1:], target.packages(ROOT, 'aarch64'))

    def test_unknown_architecture_fails_before_build(self):
        with self.assertRaises(ValueError):
            target.packages(ROOT, 'armv7l')
        result = subprocess.run(['bash', '-ec', '. scripts/os/lib/common.sh; luma_os_select_architecture amd64'], cwd=ROOT, capture_output=True)
        self.assertNotEqual(result.returncode, 0)

    def test_wrong_base_architecture_or_digest_is_rejected(self):
        registry = json.loads((ROOT / 'config/os/desktop-targets.json').read_text())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'config/os').mkdir(parents=True)
            path = root / 'config/os/desktop-targets.json'
            registry['architectures']['aarch64']['base_tag'] = '44.20261022.0-x86_64'
            path.write_text(json.dumps(registry))
            with self.assertRaises(ValueError):
                target.target(root, 'aarch64')
            registry['architectures']['aarch64']['base_tag'] = '44.20261022.0-aarch64'
            registry['architectures']['aarch64']['base_digest'] = 'latest'
            path.write_text(json.dumps(registry))
            with self.assertRaises(ValueError):
                target.target(root, 'aarch64')

    def test_runtime_requires_current_desktop_and_owner_webkit_for_both_arches(self):
        def requirements(architecture):
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'must-not-be-created'
                result = subprocess.run(
                    ['bash', 'scripts/depot/collect-luma-rpms.sh', '--print-required'],
                    cwd=ROOT, env={**os.environ, 'DEPOT_ARCH': architecture, 'DEPOT_ROOT': str(output)},
                    capture_output=True, text=True, check=True)
                self.assertFalse(output.exists())
                return result.stdout.splitlines()
        x86, arm = requirements('x86_64'), requirements('aarch64')
        # flatpak-runtime-config: the release this repository's spec builds.
        spec = (ROOT / 'packaging/flatpak/runtime/flatpak-runtime-config/flatpak-runtime-config.spec').read_text()
        release = re.search(r'^Release:\s*([^%\s]+)', spec, re.M).group(1)
        self.assertIn(f'flatpak-runtime-config-44-{release}.fc44.x86_64', x86)
        # The Intel VA-API driver exists only for x86_64 (GL.default extension).
        x86_only = [p for p in x86 if p.startswith('libva-intel-media-driver-')]
        self.assertEqual(len(x86_only), 1)
        self.assertEqual(arm, [p.removesuffix('.x86_64') + '.aarch64' if p.endswith('.x86_64') else p
                               for p in x86 if p not in x86_only])
        desktop = set(target.packages(ROOT, 'aarch64'))
        for name in ('gtk4-', 'libadwaita-', 'luma-developer-platform-', 'mesa-dri-drivers-', 'mesa-libgbm-'):
            main = next(p for p in arm if p.startswith(name) and '-devel-' not in p)
            self.assertIn(main, desktop)
        for name in ('webkitgtk6.0', 'webkit2gtk4.1', 'javascriptcoregtk6.0', 'javascriptcoregtk4.1'):
            self.assertTrue(any(p.startswith(name + '-') and '-devel-' not in p for p in arm))
            self.assertTrue(any(p.startswith(name + '-devel-') for p in arm))
