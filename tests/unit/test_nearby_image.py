# SPDX-License-Identifier: Apache-2.0
"""Nearby (ADR-059) is composed into the desktop image on both CPUs and starts with the session."""
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = {
    'luma-nearbyd': ('LUMA_NEARBYD_NEVRA', 'nearbyd'),
    'luma-nearby-hand': ('LUMA_NEARBY_HAND_NEVRA', 'nearby-hand'),
    'luma-nearby-bridge-localsend': ('LUMA_NEARBY_BRIDGE_LOCALSEND_NEVRA', 'nearby-bridge-localsend'),
    'luma-nearby-bridge-quickshare': ('LUMA_NEARBY_BRIDGE_QUICKSHARE_NEVRA', 'nearby-bridge-quickshare'),
}
UNITS = {
    'src/luma-nearbyd/data': 'luma-nearbyd.service',
    'src/luma-nearby-hand/data': 'luma-nearby-hand.service',
}


def inputs():
    values = {}
    for line in (ROOT / 'config/desktop/inputs.env').read_text().splitlines():
        match = re.match(r'([A-Z0-9_]+)=(.*)$', line)
        if match:
            values[match[1]] = match[2]
    return values


def pins(arch):
    out = subprocess.run(
        [sys.executable, str(ROOT / 'scripts/os/lib/desktop_target.py'), '--root', str(ROOT),
         '--arch', arch, '--profile', 'full', '--hardware-target', '', 'pins'],
        check=True, capture_output=True, text=True).stdout
    return set(out.split())


class NearbyImage(unittest.TestCase):
    def test_pinned_on_both_architectures(self):
        env = inputs()
        for arch in ('x86_64', 'aarch64'):
            image = pins(arch)
            for name, (variable, _group) in PACKAGES.items():
                nevra = env[variable]
                if not nevra.endswith('.noarch'):
                    nevra = re.sub(r'\.x86_64$', '.' + arch, nevra)
                    if arch == 'aarch64':
                        self.assertEqual(env[variable.replace('_NEVRA', '_AARCH64_NEVRA')], nevra)
                self.assertIn(nevra, image, f'{name} missing from the {arch} image')

    def test_built_by_a_release_group(self):
        groups = json.loads((ROOT / 'config/os/desktop-build-groups.json').read_text())['groups']
        build = (ROOT / 'scripts/build-luma-desktop.sh').read_text()
        for name, (_variable, group) in PACKAGES.items():
            recipe = groups[group]['recipe']
            self.assertTrue((ROOT / recipe).is_file(), recipe)
            self.assertIn(f'packaging/rpm/{name}.spec', groups[group]['paths'])
            self.assertIn('"$repo_root/' + recipe + '"', build)

    def test_daemons_start_with_the_session(self):
        for directory, unit in UNITS.items():
            presets = list((ROOT / directory).glob('*.preset'))
            self.assertTrue(any(f'enable {unit}' in p.read_text().split('\n') for p in presets), unit)
            text = (ROOT / directory / unit).read_text()
            self.assertIn('WantedBy=graphical-session.target', text)
            spec = (ROOT / 'packaging/rpm' / (unit.removesuffix('.service') + '.spec')).read_text()
            self.assertIn(f'systemctl --no-reload --global preset {unit}', spec)


if __name__ == '__main__':
    unittest.main()
