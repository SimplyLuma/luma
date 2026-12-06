# SPDX-License-Identifier: Apache-2.0
"""tools/interim/ci.py: package-check offers a Luma spec's BuildRequires on packages this repository builds."""
from __future__ import annotations

import importlib.util
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("interim_ci_buildrequires", ROOT / "tools/interim/ci.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class SpecBuildRequiresTests(unittest.TestCase):
    def test_literal_requirements(self) -> None:
        text = (
            "Name: x\n"
            "BuildRequires:  python3-devel >= 3.11\n"
            "BuildRequires:  systemd-rpm-macros, gtk4\n"
            "BuildRequires:  luma-application-installer >= 0.1.0-1.luma.53.creator20261007.1\n"
            "BuildRequires:  %{py3_dist pytest}\n"
            "BuildRequires:  (a or b)\n"
            "BuildRequires:  /usr/bin/true\n"
            "%changelog\nBuildRequires: not-this\n"
        )
        self.assertEqual(ci.spec_buildrequires(text), {
            "python3-devel": "python3-devel >= 3.11",
            "systemd-rpm-macros": "systemd-rpm-macros",
            "gtk4": "gtk4",
            "luma-application-installer": "luma-application-installer >= 0.1.0-1.luma.53.creator20261007.1",
        })

    def test_step_installs_only_what_fedora_lacks(self) -> None:
        step = ci.buildrequires_step(["luma-application-installer >= 0.1.0-1.luma.53"])
        self.assertIn("repoquery --available --whatprovides", step)
        self.assertIn("'luma-application-installer >= 0.1.0-1.luma.53'", step)
        self.assertIn('--repofrompath="luma-pins,$repo"', step)

    @unittest.skipUnless((ROOT / ".git").exists(), "needs the repository checkout")
    def test_luma_background_gets_the_pinned_installer(self) -> None:
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        jobs = ci.package_check_jobs(ROOT, head, head, ["src/luma-background/luma_background/__init__.py"], [])
        job = next(j for j in jobs if j["name"] == "package-check/luma-background/x86_64")
        offered = [dep for dep in job["deps"] if dep.get("install")]
        self.assertEqual([dep["dir"] for dep in offered], ["luma-application-installer"])
        self.assertTrue(offered[0]["install"].startswith("luma-application-installer >= "))
        self.assertTrue(all(n.startswith("luma-application-installer-") for n in offered[0]["nevras"]))
        self.assertEqual(offered[0]["dests"], [])
        self.assertTrue(job["steps"][0]["name"].startswith("Install Luma BuildRequires"))


if __name__ == "__main__":
    unittest.main()
