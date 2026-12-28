# SPDX-License-Identifier: Apache-2.0
"""Device manifest packages must have a proven provider and no NEVR conflict.

Defect (coordinator-verified): Task 1 added waydroid, waydroid-selinux, lxc*,
libgbinder, libglibutil, python3-gbinder, luma-android-runtime and
luma-android-images to devices/realme/reatoll/device.toml without proving a
provider. packaging/rpm has no spec Name for waydroid, waydroid-selinux, lxc,
lxc-libs, lxc-templates, lxcfs, libgbinder, libglibutil or python3-gbinder;
external repo providers are unverified (not proven absent). Two specs declare
Name luma-android-images (a duplicate/NEVR conflict). The correction reverts
the unproven install entries. These rules validate every install entry against
in-repo providers and reject install entries with a duplicate Name conflict.
"""
import re
import tomllib
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
SPEC_DIR = ROOT / "packaging/rpm"


def spec_providers():
    """Map provider name -> list of declaring spec files (Name: and %package -n)."""
    names = {}
    for spec in sorted(SPEC_DIR.glob("*.spec")):
        try:
            text = spec.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            m = re.match(r"^Name:\s*(\S+)", line)
            if m:
                names.setdefault(m.group(1), []).append(spec.name)
            m2 = re.match(r"^%package\s+-n\s*(\S+)", line)
            if m2:
                names.setdefault(m2.group(1), []).append(spec.name + ":subpkg")
    return names


def duplicate_names(names):
    """Names declared by more than one distinct spec file (true NEVR conflict)."""
    dupes = {}
    for n, files in names.items():
        base = sorted({f for f in files if not f.endswith(":subpkg")})
        if len(base) > 1:
            dupes[n] = base
    return dupes


class DevicePackageProviders(unittest.TestCase):
    def setUp(self):
        self.device = tomllib.loads((DEVICE / "device.toml").read_text(encoding="utf-8"))
        # The package install list lives under [device_repo]; [install] is the
        # fastboot guide section (guide/method/preserve), not a package list.
        self.install = list(self.device.get("device_repo", {}).get("install", []))
        self.replace = list(self.device.get("device_repo", {}).get("replace", []))
        self.names = spec_providers()
        self.dupes = duplicate_names(self.names)

    def test_install_entries_have_inrepo_provider(self):
        """Every install/replace entry needs an in-repo spec provider.

        Baseline entries all resolve (tqftpserv and fprintd-pam via %package -n
        subpackages). An entry with no provider must not be added on the
        assumption that an external repo provides it — that is unverified.
        """
        missing = [p for p in self.install + self.replace if p not in self.names]
        self.assertEqual(
            missing, [],
            "install/replace entries with no in-repo spec provider (external "
            f"repo provision is unverified, not proven): {missing}",
        )

    def test_install_entries_have_no_nevr_conflict(self):
        """An install entry must not name a package two specs both declare."""
        conflicted = [p for p in self.install + self.replace if p in self.dupes]
        self.assertEqual(
            conflicted, [],
            "install/replace entries with a duplicate Name: declaration across "
            f"specs (NEVR conflict): {[(p, self.dupes[p]) for p in conflicted]}",
        )

    def test_known_duplicate_names_documented(self):
        """Characterization: record pre-existing duplicate Name declarations.

        luma-android-images is declared by both luma-android-images.spec and
        luma-android-images-reference.spec in the baseline. It is NOT in the
        install list; this test documents the conflict so adding it to install
        is a deliberate, reviewed decision rather than an accident.
        """
        # Informational: assert the known conflict is exactly the one expected,
        # so a NEW duplicate elsewhere fails loudly.
        self.assertEqual(
            set(self.dupes.keys()), {"luma-android-images"},
            f"unexpected duplicate Name declarations: {self.dupes}",
        )

    def test_waydroid_stack_not_listed_without_proven_provider(self):
        """Guard: the waydroid stack must not be (re)added without a provider."""
        waydroid_pkgs = {"waydroid", "waydroid-selinux", "lxc", "lxc-libs",
                         "lxc-templates", "lxcfs", "libgbinder", "libglibutil",
                         "python3-gbinder", "luma-android-runtime", "luma-android-images"}
        listed = waydroid_pkgs.intersection(self.install)
        for pkg in listed:
            self.assertIn(pkg, self.names,
                          f"{pkg} added to install but has no in-repo spec provider")
            self.assertNotIn(pkg, self.dupes,
                             f"{pkg} added to install but has a duplicate Name conflict")


if __name__ == "__main__":
    unittest.main()
