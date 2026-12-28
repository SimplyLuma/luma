# SPDX-License-Identifier: Apache-2.0
"""Static regressions for reatoll rmtfs read-only and identity review state."""
import re
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
DROPIN = ROOT / "src/rmtfs-reatoll/rmtfs.service.d/10-oppostanvbk.conf"
SPEC = ROOT / "packaging/rpm/rmtfs-reatoll.spec"
BUILD = ROOT / "scripts/mobile/build-rmtfs-reatoll.sh"
PATCH1 = ROOT / "patches/rmtfs/reatoll/0001-reatoll-oem-nv-shadow.patch"
PATCH2 = ROOT / "patches/rmtfs/reatoll/0002-reatoll-oem-partion-synthesis.patch"
README = ROOT / "patches/rmtfs/README.md"
REVIEW = ROOT / "patches/rmtfs/reatoll/REVIEW.md"
INSTALL = DEVICE / "INSTALL.md"
READ_ONLY = "ExecStart=/usr/sbin/rmtfs-reatoll -r -P -s -v"
OLD_READ_WRITE = "ExecStart=/usr/sbin/rmtfs-reatoll -P -s -v"


class RmtfsIdentityReview(unittest.TestCase):
    def test_read_only_command_is_consistent_and_checked(self):
        dropin = DROPIN.read_text()
        spec = SPEC.read_text()
        check = spec.split("%check", 1)[1].split("%files", 1)[0]
        build = BUILD.read_text()
        self.assertEqual(dropin.count(READ_ONLY), 1)
        self.assertIn("ExecStart=\n", dropin)
        self.assertIn("grep -q '^ExecStart=$'", check)
        self.assertIn(READ_ONLY, check)
        self.assertIn(READ_ONLY, build)
        self.assertNotIn(OLD_READ_WRITE, check)
        self.assertNotIn(OLD_READ_WRITE, build)
        self.assertIn("set -e", check)
        self.assertIn("RMTFS_OEM_WRITABLE", check)
        self.assertRegex(check, r"ExecStart=\.\*\[\[:space:\]\]-W")
        self.assertNotIn("RMTFS_OEM_WRITABLE=1", dropin)
        self.assertNotRegex(dropin, r"ExecStart=.*\s-W(?:\s|$)")

    def test_identity_disclosures_are_removed_without_removing_restore(self):
        patch = PATCH2.read_text()
        self.assertIn("oem_syn_dev4", patch)
        self.assertIn("t[0x188] = dev4", patch)
        self.assertIn("OEM_SYN_SERIAL_PATH", patch)
        self.assertNotRegex(patch, r"dev4=0x%")
        self.assertNotRegex(patch, r'ASCII "[0-9]+" of [0-9]+')
        self.assertNotIn("dyc source: env %s", patch)
        self.assertNotIn("sta source: env %s", patch)
        self.assertIn("path not logged", patch)
        check = SPEC.read_text().split("%check", 1)[1].split("%files", 1)[0]
        self.assertIn("dev4=0x%", check)
        self.assertIn("dyc source: env %s", check)

    def test_review_boundary_and_external_decisions_are_explicit(self):
        review = REVIEW.read_text()
        readme = README.read_text()
        install = INSTALL.read_text()
        for required in (
            "NEEDS MAINTAINER DECISION",
            "No maintainer hand review",
            "own commit",
            "What the identity path reads",
            "What it writes",
            "Why stock `rmtfs -r`",
            "SIM inserted",
            PATCH1.name,
            PATCH2.name,
        ):
            self.assertIn(required, review)
        self.assertIn("Maintainer hand-review required — not yet performed", readme)
        self.assertIn("REVIEW.md", readme)
        self.assertIn("NEEDS MAINTAINER DECISION", install)
        self.assertIn("SIM-present persistence is unverified", install)

    def test_spec_preserves_patch_order_and_read_only_description(self):
        spec = SPEC.read_text()
        self.assertLess(spec.index("Patch0:"), spec.index("Patch1:"))
        self.assertIn(PATCH1.name, spec)
        self.assertIn(PATCH2.name, spec)
        description = spec.split("%description", 1)[1].split("%prep", 1)[0]
        self.assertIn("All partition backing is read-only", description)
        self.assertNotIn("keep the stock read-write behavior", description)


if __name__ == "__main__":
    unittest.main()
