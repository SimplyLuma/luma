# SPDX-License-Identifier: Apache-2.0
"""No package pulls a sibling of a Raspberry Pi 5 override package into the ARM image.

The Pi 5 hardware target (config/os/desktop-targets.json) replaces Fedora packages
such as gstreamer1-plugins-bad-free and -libs with its own build. Fedora's other
subpackages of the same source (-extras) require the libs of their own release,
so a generic ARM image carrying one cannot take the Pi override: card builds and
Pi updates fail to depsolve (luma-streamy 20261121, luma-cast 20261129). A Luma
package may depend on such a sibling only where aarch64 is excluded: %ifnarch
aarch64 in an arch package, or a rich dependency conditioned on an x86-64
provide in a noarch one (%ifnarch is decided on the build host there).
"""
import json
from pathlib import Path
import re
import unittest

REPO = Path(__file__).resolve().parents[2]
TARGETS = REPO / 'config/os/desktop-targets.json'
SPECS = REPO / 'packaging/rpm'
DEP = re.compile(r'^(Requires|Recommends)(\([^)]*\))?:\s*(.+)$')
NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.+-]*')
RICH_WORDS = {'if', 'unless', 'else', 'and', 'or', 'with', 'without'}


def replaced():
    targets = json.loads(TARGETS.read_text())['hardware_targets'].values()
    return {name for target in targets for name in target.get('packages', [])}


def siblings_in(dep, names):
    """Package names in one dependency value that are siblings of a replaced package."""
    found = []
    for token in NAME.findall(re.sub(r'[<>=]+\s*\S+', ' ', dep)):
        if token in RICH_WORDS or token in names:
            continue
        if any(token.startswith(name + '-') for name in names):
            found.append(token)
    return found


def x86_only_rich(dep):
    return dep.startswith('(') and re.search(r'\bif\s+[^()\s]+\(x86-64\)', dep) is not None


def unsafe_deps(text, names):
    noarch = re.search(r'^BuildArch:\s*noarch\s*$', text, re.M) is not None
    stack, problems = [], []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith('%changelog'):
            break
        word = line.split()[0] if line else ''
        if word in ('%ifarch', '%ifnarch'):
            stack.append((word, set(line.split()[1:])))
        elif word.startswith('%if'):
            stack.append(('%if', set()))
        elif word == '%else' and stack:
            kind, archs = stack[-1]
            flip = {'%ifarch': '%ifnarch', '%ifnarch': '%ifarch'}.get(kind, kind)
            stack[-1] = (flip, archs)
        elif word == '%endif' and stack:
            stack.pop()
        match = DEP.match(line)
        if not match:
            continue
        dep = match.group(3)
        bad = siblings_in(dep, names)
        if not bad or x86_only_rich(dep):
            continue
        excluded = any((kind == '%ifnarch' and 'aarch64' in archs) or
                       (kind == '%ifarch' and 'aarch64' not in archs) for kind, archs in stack)
        if excluded and not noarch:
            continue
        problems.append(f'{number}: {line}')
    return problems


class PiOverrideWeakDeps(unittest.TestCase):
    def test_no_spec_pulls_an_override_sibling_on_aarch64(self):
        names = replaced()
        self.assertIn('gstreamer1-plugins-bad-free', names)
        problems = []
        for spec in sorted(SPECS.glob('*.spec')):
            problems += [f'{spec.relative_to(REPO)}:{p}' for p in unsafe_deps(spec.read_text(), names)]
        self.assertEqual(problems, [], 'aarch64 would install a sibling of a Pi 5 override package; '
                         'use %ifnarch aarch64 (arch packages) or "(PKG if glibc(x86-64))" (noarch)')

    def test_rules(self):
        names = {'gstreamer1-plugins-bad-free', 'gstreamer1-plugins-bad-free-libs'}
        extras = 'Recommends:     gstreamer1-plugins-bad-free-extras\n'
        self.assertTrue(unsafe_deps(extras, names))
        self.assertFalse(unsafe_deps('Requires: gstreamer1-plugins-bad-free-libs >= 1.28\n', names))
        self.assertFalse(unsafe_deps('%ifnarch aarch64\n' + extras + '%endif\n', names))
        self.assertTrue(unsafe_deps('%ifarch aarch64\n' + extras + '%endif\n', names))
        self.assertFalse(unsafe_deps('%ifarch aarch64\n%else\n' + extras + '%endif\n', names))
        self.assertTrue(unsafe_deps('BuildArch: noarch\n%ifnarch aarch64\n' + extras + '%endif\n', names))
        self.assertFalse(unsafe_deps('BuildArch: noarch\nRecommends: (gstreamer1-plugins-bad-free-extras '
                                     'if glibc(x86-64))\n', names))
        self.assertTrue(unsafe_deps('Recommends: (gstreamer1-plugins-bad-free-extras if glibc)\n', names))


if __name__ == '__main__':
    unittest.main()
