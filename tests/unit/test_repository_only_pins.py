# SPDX-License-Identifier: Apache-2.0
"""Repository-only pins: in the pool and the build repository, never installed.

config/desktop/repository-packages.txt (first user: ibus-panel, which Luma's
ibus requires under Plasma and other non-GNOME desktops). The image's own
selection must not change when the class has entries.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('desktop_target', ROOT / 'scripts/os/lib/desktop_target.py')
target = importlib.util.module_from_spec(spec)
spec.loader.exec_module(target)

PANEL = 'ibus-panel-1.5.34-4.luma.3.fc44.x86_64'
TARGETS = (('x86_64', 'full', ''), ('aarch64', 'full', ''), ('aarch64', 'arm-preview', ''),
           ('aarch64', 'arm-preview', 'raspberrypi,rpi5'))


class RepositoryOnlyPins(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / 'config', self.root / 'config')
        (self.root / 'scripts/os/lib').mkdir(parents=True)
        shutil.copy(ROOT / 'scripts/os/lib/devices.tsv', self.root / 'scripts/os/lib/devices.tsv')
        self.path = self.root / 'config/desktop/repository-packages.txt'

    def write(self, *values):
        self.path.write_text('# test\n' + ''.join(value + '\n' for value in values))

    def selection(self, root):
        return {(arch, profile, hardware): (target.packages(root, arch, profile_name=profile, hardware_target=hardware),
                                            target.packages(root, arch, fedora=True, profile_name=profile),
                                            target.roles(root, arch, profile))
                for arch, profile, hardware in TARGETS}

    def test_image_selection_is_unchanged_by_repository_pins(self):
        # The default (GNOME) image installs exactly what it did without the class.
        self.path.unlink()
        without = self.selection(self.root)
        self.write(PANEL)
        self.assertEqual(self.selection(self.root), without)
        self.assertEqual(self.selection(ROOT), without)
        for arch, profile, hardware in TARGETS:
            names = {target.package_name(p) for p in target.packages(self.root, arch, profile_name=profile,
                                                                      hardware_target=hardware)}
            self.assertNotIn('ibus-panel', names)
            self.assertIn('ibus', names)

    def test_resolves_per_architecture_like_image_pins(self):
        self.write(PANEL, 'example-data-1.0-1.luma.1.fc44.noarch')
        self.assertEqual(target.repository_packages(self.root, 'x86_64'),
                         [PANEL, 'example-data-1.0-1.luma.1.fc44.noarch'])
        self.assertEqual(target.repository_packages(self.root, 'aarch64', 'arm-preview', 'raspberrypi,rpi5'),
                         [PANEL.removesuffix('.x86_64') + '.aarch64', 'example-data-1.0-1.luma.1.fc44.noarch'])

    def test_panel_release_follows_the_ibus_pin(self):
        # The entry the next IBus release adds: same version-release as ibus.
        ibus = next(p for p in target.packages(ROOT, 'x86_64') if target.package_name(p) == 'ibus')
        self.write(ibus.replace('ibus-', 'ibus-panel-', 1))
        for arch in target.ARCHITECTURES:
            pin = next(p for p in target.packages(self.root, arch) if target.package_name(p) == 'ibus')
            self.assertEqual(target.repository_packages(self.root, arch), [pin.replace('ibus-', 'ibus-panel-', 1)])

    def test_current_tree_resolves(self):
        for arch, profile, hardware in TARGETS:
            values = target.repository_packages(ROOT, arch, profile, hardware)
            self.assertFalse(set(values) & set(target.packages(ROOT, arch, profile_name=profile, hardware_target=hardware)))

    def test_missing_file_is_empty(self):
        self.path.unlink()
        self.assertEqual(target.repository_packages(self.root, 'x86_64'), [])

    def test_rejects_names_the_image_installs(self):
        for value in ('ibus-1.5.34-4.luma.2.fc44.x86_64',      # an image pin
                      'greenboot-1-1.fc44.noarch'):              # a Fedora addition requested by name
            self.write(value)
            with self.assertRaisesRegex(ValueError, 'also installed'):
                target.repository_packages(self.root, 'x86_64')
        role = target.roles(ROOT, 'x86_64')[0]
        self.write(f'{role}-1.0-1.fc44.x86_64')
        with self.assertRaisesRegex(ValueError, 'also installed'):
            target.repository_packages(self.root, 'x86_64')

    def test_rejects_bare_names_and_duplicates(self):
        self.write('ibus-panel')
        with self.assertRaisesRegex(ValueError, 'exact NEVRA'):
            target.repository_packages(self.root, 'x86_64')
        self.write(PANEL, PANEL.removesuffix('.x86_64') + '.aarch64')
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            target.repository_packages(self.root, 'x86_64')

    def test_profile_exclusions_apply(self):
        self.write(PANEL, 'wine-extra-1.0-1.luma.1.fc44.x86_64')
        self.assertEqual(target.repository_packages(self.root, 'aarch64', 'arm-preview'),
                         [PANEL.removesuffix('.x86_64') + '.aarch64'])

    def test_cli_and_shell_helper(self):
        script = str(ROOT / 'scripts/os/lib/desktop_target.py')
        self.path.unlink()
        empty = subprocess.run(['python3', script, '--root', str(self.root), '--arch', 'x86_64', 'repository'],
                               text=True, capture_output=True, check=True)
        self.assertEqual(empty.stdout, '')     # mapfile must not get one empty pin
        self.write(PANEL)
        env = {**os.environ, 'LUMA_TARGET_ARCHITECTURE': 'aarch64'}
        result = subprocess.run(['bash', '-ec', f'. scripts/os/lib/common.sh; luma_os_desktop_packages {self.root} repository'],
                                cwd=ROOT, env=env, text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [PANEL.removesuffix('.x86_64') + '.aarch64'])


class ConsumersKeepTheClassApart(unittest.TestCase):
    """The pool and the build repository get the class; the transaction does not."""

    def test_image_transaction_never_requests_repository_pins(self):
        text = (ROOT / 'image/luma-desktop/scripts/install-packages.sh').read_text()
        installs = re.findall(r'^dnf5 [^\n]*install [^\n]*$', text, re.M)
        self.assertEqual(installs, ['dnf5 -y --setopt=keepcache=False install "${pins[@]}" "${requests[@]}"'])
        self.assertIn('desktop_target.py" "${target_args[@]}" repository)', text)
        self.assertIn("repository-only package %s is installed", text)

    def test_pool_and_build_repository_include_repository_pins(self):
        collect = (ROOT / 'scripts/os/collect-packages.sh').read_text()
        self.assertIn('luma_os_desktop_packages "$luma_os_repo_root" repository', collect)
        build = (ROOT / 'scripts/os/build-image.sh').read_text()
        self.assertIn('luma_os_desktop_packages "$source_dir" repository', build)
        # luma-packages.manifest stays the image's own set (provenance, nightly tiers).
        self.assertIn('repository-packages.manifest', build)

    def test_release_at_merge_rewrites_repository_pins(self):
        spec = importlib.util.spec_from_file_location('package_releases', ROOT / 'scripts/os/lib/package_releases.py')
        releases = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = releases     # dataclasses look their module up
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(releases)
        self.assertIn('config/desktop/repository-packages.txt', releases.PIN_FILES)


if __name__ == '__main__':
    unittest.main()
