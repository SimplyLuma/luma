# SPDX-License-Identifier: Apache-2.0
"""luma_hop_auth.cil lets dbus-broker and GDM receive the sign-in password pipe.

GdmHop1.SignIn takes the password as a pipe created by luma-hop-auth
(unconfined_service_t). Without the module the kernel refuses the descriptor
silently and dbus-broker disconnects the daemon.

LUMA_SELINUX_POLICY=<compiled policy.NN> (with SETools installed) also checks
that the base policy still refuses those pipes, so the module is needed.
"""
import os
import re
import unittest
from pathlib import Path

import luma_hop_auth

SOURCE = Path(luma_hop_auth.__file__).resolve().parents[1]
CIL = SOURCE / "data/luma_hop_auth.cil"
RULE = re.compile(r"^\(allow (\w+_t) (\w+_t) \((\w+) \(([a-z ]+)\)\)\)$")
EXPECTED = [
    ("system_dbusd_t", "unconfined_service_t", "fifo_file", {"read"}),
    ("xdm_t", "unconfined_service_t", "fifo_file", {"getattr", "read"}),
]


def rules():
    found = []
    for line in CIL.read_text().splitlines():
        if not line or line.startswith(";"):
            continue
        match = RULE.match(line)
        if not match:
            raise AssertionError(f"luma_hop_auth.cil: not a single allow rule: {line}")
        source, target, cls, perms = match.groups()
        found.append((source, target, cls, set(perms.split())))
    return found


class SelinuxModuleTests(unittest.TestCase):
    def test_module_grants_only_the_password_pipe(self):
        self.assertEqual(rules(), EXPECTED)

    def test_meson_installs_the_module(self):
        meson = (SOURCE / "meson.build").read_text()
        self.assertIn("'data/luma_hop_auth.cil'", meson)
        self.assertIn("'selinux/packages'", meson)

    def test_sign_in_passes_a_pipe(self):
        system = (SOURCE / "luma_hop_auth/system.py").read_text()
        self.assertIn("os.pipe()", system)
        self.assertIn('"(sh)"', system)

    @unittest.skipUnless(os.environ.get("LUMA_SELINUX_POLICY"), "LUMA_SELINUX_POLICY not set")
    def test_base_policy_refuses_service_pipes(self):
        import setools  # noqa: PLC0415

        policy = setools.SELinuxPolicy(os.environ["LUMA_SELINUX_POLICY"])

        def allowed(source, target, perm):
            query = setools.TERuleQuery(policy, ruletype=["allow"], source=source, target=target,
                                        tclass=["fifo_file"], perms=[perm])
            return any(True for _ in query.results())

        for source, target, _cls, perms in EXPECTED:
            self.assertTrue(allowed(source, "unconfined_t", "read"), source)
            for perm in perms:
                self.assertFalse(allowed(source, target, perm), (source, perm))


if __name__ == "__main__":
    unittest.main()
