# SPDX-License-Identifier: Apache-2.0
"""Exact RPM identity checks for the reatoll device repository."""
import re
import tomllib
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
SPEC_DIR = ROOT / "packaging/rpm"


def package_names(text):
    """Return main and explicit -n subpackage names, not just the first Name."""
    main = re.search(r"(?m)^Name:\s*([^\s#]+)", text)
    # A few unrelated font specs delegate their entire header to %fontpkg.
    # They have no literal Name to audit; any required name they failed to
    # provide would still be reported by the exact-name set comparison.
    names = {main.group(1)} if main else set()
    names.update(re.findall(r"(?m)^%package\s+-n\s+([^\s#]+)", text))
    return names


def all_package_names():
    names = set()
    for spec in SPEC_DIR.glob("*.spec"):
        names.update(package_names(spec.read_text()))
    return names


class PackageNaming(unittest.TestCase):
    def test_every_device_repo_name_has_an_exact_rpm_name(self):
        device = tomllib.loads((DEVICE / "device.toml").read_text())
        repo = device["device_repo"]
        required = set(repo["install"] + repo["replace"])
        missing = sorted(required - all_package_names())
        self.assertEqual(missing, [], "device_repo names without an exact RPM Name/%package -n")

    def test_tqftpserv_subpackage_positive_control(self):
        names = package_names((SPEC_DIR / "luma-qcom-userspace.spec").read_text())
        self.assertIn("tqftpserv", names)

    def test_replacement_names_and_migration_aliases(self):
        expectations = {
            "libfprint.spec": ("libfprint", "libfprint-reatoll", "1.luma.reatoll12%{?dist}"),
            "fprintd.spec": ("fprintd", "fprintd-reatoll", "1.luma.reatoll1.8%{?dist}"),
        }
        for filename, (name, legacy, release) in expectations.items():
            with self.subTest(filename=filename):
                text = (SPEC_DIR / filename).read_text()
                self.assertIn(f"Name:           {name}\n", text)
                self.assertNotIn(f"Name:           {legacy}\n", text)
                self.assertIn(f"Provides:       {legacy} = %{{version}}-%{{release}}", text)
                self.assertIn(
                    f"Obsoletes:      {legacy} <= %{{version}}-%{{release}}\n", text
                )
                self.assertIn(f"Release:        {release}", text)

    def test_fprintd_pam_is_a_real_separate_payload(self):
        text = (SPEC_DIR / "fprintd.spec").read_text()
        self.assertIn("%package -n fprintd-pam\n", text)
        self.assertIn("%files -n fprintd-pam -f filelist-pam.txt", text)
        self.assertIn("%files -f filelist-main.txt", text)
        self.assertIn('grep -F -x "$pam_path" filelist.txt > filelist-pam.txt', text)
        self.assertIn('if grep -q pam_fprintd.so filelist-main.txt; then exit 1; fi', text)
        self.assertIn('Recommends:     fprintd-pam = %{version}-%{release}', text)
        self.assertIn('Requires:       fprintd = %{version}-%{release}', text)
        self.assertIn('BuildRequires:  pkgconfig(libfprint-2) >= 1.94.9', text)

    def test_fprintd_joint_replacement_is_the_safety_boundary(self):
        device = tomllib.loads((DEVICE / "device.toml").read_text())
        self.assertEqual(
            device["device_repo"]["replace"], ["libfprint", "fprintd", "fprintd-pam"]
        )
        text = (SPEC_DIR / "fprintd.spec").read_text()
        self.assertIn("Do not override the daemon alone", text)
        self.assertIn("Recommends is weak and may be disabled", text)
        self.assertNotIn("Keep the daemon and its PAM payload together during a partial install", text)
        self.assertNotIn("If the installed fprintd is newer, apply with", text)

    def test_build_scripts_find_and_verify_base_name_rpms(self):
        lib = (ROOT / "scripts/packages/build-libfprint-reatoll.sh").read_text()
        self.assertIn("-name 'libfprint-1.94.9-1.luma.reatoll12.*.aarch64.rpm'", lib)
        self.assertNotIn("-name 'libfprint-reatoll-1.94.9-", lib)
        self.assertIn("MIGRATION_PROVIDES_VERIFIED=true", lib)
        fprintd = (ROOT / "scripts/packages/build-fprintd-reatoll.sh").read_text()
        self.assertIn("-name 'fprintd-1.94.4-1.luma.reatoll1.8.*.aarch64.rpm'", fprintd)
        self.assertIn("-name 'fprintd-pam-1.94.4-1.luma.reatoll1.8.*.aarch64.rpm'", fprintd)
        self.assertNotIn("-name 'fprintd-reatoll-1.94.4-", fprintd)
        self.assertIn("PAM_PAYLOAD_SEPARATE_VERIFIED=true", fprintd)
        self.assertIn("PAM_RECOMMENDS_VERIFIED=true", fprintd)
        self.assertIn("PAM_REQUIRES_DAEMON_VERIFIED=true", fprintd)
        self.assertIn("rpm -qp --recommends", fprintd)


if __name__ == "__main__":
    unittest.main()
