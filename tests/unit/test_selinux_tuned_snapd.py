# SPDX-License-Identifier: Apache-2.0
"""TuneD's bootc calls and snap installs log no SELinux denial.

luma_tuned.cil runs bootc from TuneD in install_t (TuneD 2.28 calls `bootc
loader-entries set-options-for-source` on every profile change; as tuned_t,
bootc's relabel probe was refused capability2 mac_admin). luma_snapd.cil grants
the accesses snapd logged while installing a snap. Media verification fails on
any denial the known-denials list does not name, so neither may be listed.

LUMA_SELINUX_POLICY=<compiled policy.NN> (with SETools installed) also checks
the compiled policy.
"""
import os
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
SELINUX = ROOT / 'config/desktop/selinux'
CONFIGURE = ROOT / 'image/luma-desktop/scripts/configure-system.sh'
KNOWN = ROOT / 'config/os/selinux-known-denials.txt'

SNAPD = {
    ('snappy_t', 'cupsd_etc_t', 'dir', 'search'),
    ('snappy_t', 'cupsd_rw_etc_t', 'file', 'getattr'),
    ('snappy_t', 'init_t', 'system', 'start'),
    ('snappy_t', 'init_t', 'system', 'status'),
    ('snappy_mount_t', 'cupsd_etc_t', 'dir', 'search'),
    ('snappy_mount_t', 'man_t', 'dir', 'mounton'),
    ('snappy_cli_t', 'init_t', 'system', 'start'),
}
ALLOW = re.compile(r'\(allow (\w+) (\w+) \((\w+) \(([\w ]+)\)\)\)')


def allows(name):
    text = '\n'.join(l for l in (SELINUX / name).read_text().splitlines() if not l.startswith(';'))
    return {(s, t, c, p) for s, t, c, perms in ALLOW.findall(text) for p in perms.split()}


class ImageTests(unittest.TestCase):
    def test_image_compiles_both_modules(self):
        script = CONFIGURE.read_text()
        call = script[script.index('semodule -i '):]
        call = call[:call.index('\n', call.index('luma_snapd.cil'))]
        for name in ('luma_tuned.cil', 'luma_snapd.cil'):
            self.assertIn(f'"$src/config/desktop/selinux/{name}"', call)

    def test_tuned_runs_bootc_in_install_t(self):
        text = (SELINUX / 'luma_tuned.cil').read_text()
        self.assertIn('(typetransition tuned_t install_exec_t process install_t)', text)
        rules = allows('luma_tuned.cil')
        self.assertIn(('tuned_t', 'install_t', 'process', 'transition'), rules)
        self.assertIn(('tuned_t', 'install_exec_t', 'file', 'execute'), rules)
        # The fix is the transition, never mac_admin for TuneD itself.
        self.assertFalse([r for r in rules if r[0] == 'tuned_t' and r[2] == 'capability2'])

    def test_snapd_module_grants_exactly_the_observed_accesses(self):
        self.assertEqual(allows('luma_snapd.cil'), SNAPD)

    def test_known_denials_no_longer_list_tuned_or_snapd(self):
        for line in KNOWN.read_text().splitlines():
            if line.strip() and not line.startswith('#'):
                self.assertNotIn(line.split()[0], {'tuned_t', 'snappy_t', 'snappy_mount_t', 'snappy_cli_t'}, line)


@unittest.skipUnless(os.environ.get('LUMA_SELINUX_POLICY'), 'LUMA_SELINUX_POLICY names no compiled policy')
class PolicyTests(unittest.TestCase):
    def test_compiled_policy_carries_the_rules(self):
        import setools  # noqa: PLC0415 - optional; only this check needs it
        policy = setools.SELinuxPolicy(os.environ['LUMA_SELINUX_POLICY'])
        trans = setools.TERuleQuery(policy, ruletype=['type_transition'], source='tuned_t',
                                    target='install_exec_t', tclass=['process'], default='install_t')
        self.assertTrue(list(trans.results()))
        for source, target, tclass, perm in SNAPD:
            query = setools.TERuleQuery(policy, ruletype=['allow'], source=source, target=target,
                                        tclass=[tclass], perms=[perm])
            self.assertTrue(list(query.results()), (source, target, tclass, perm))


if __name__ == '__main__':
    unittest.main()
