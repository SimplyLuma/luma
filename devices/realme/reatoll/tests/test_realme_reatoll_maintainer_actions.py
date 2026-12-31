# SPDX-License-Identifier: Apache-2.0
"""Canaries for external reatoll maintainer decisions and stale PR claims."""
import importlib.util
import tomllib
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
DOCS = ROOT / "docs/devices/reatoll"


def load_kit_module():
    spec = importlib.util.spec_from_file_location(
        "reatoll_build_device_kit", ROOT / "scripts/devices/build-device-kit.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MaintainerActions(unittest.TestCase):
    def test_every_device_repo_package_name_has_an_exact_rpm_name(self):
        device = tomllib.loads((DEVICE / "device.toml").read_text())
        packages = set()
        for path in (ROOT / "packaging/rpm").glob("*.spec"):
            for line in path.read_text().splitlines():
                if line.startswith("Name:"):
                    packages.add(line.split(":", 1)[1].strip())
                elif line.startswith("%package -n "):
                    packages.add(line.split()[2])
        wanted = set(device["device_repo"].get("replace", []))
        wanted.update(device["device_repo"].get("install", []))
        self.assertEqual(wanted - packages, set())
        kit = load_kit_module()
        document = kit.kit_document(device, sorted(packages), "test")
        self.assertTrue(wanted <= set(document["packages"]))
        self.assertNotIn(
            "BLOCKED package-set audit", (DEVICE / "device.toml").read_text()
        )

    def test_live_pr_and_branch_facts_are_distinct(self):
        text = (DOCS / "MAINTAINER-ACTIONS.md").read_text()
        for evidence in (
            "d8d38e2c42811d7043d4c02eda3cdef6754ce1f0",
            "de8a43a0f14dd841f3d0190df5801f67817e1e0a",
            "aede0295140f2ac24f2f3e8505f190142086089d",
            "base `main`",
            "base `luma-7.2`",
            "contrib/arielrossolato/sm7125",
            "exact `sm7125` family branch was absent",
        ):
            self.assertIn(evidence, text)

    def test_history_addendum_reapplies_staged_state_without_rewriting(self):
        text = (DOCS / "MAINTAINER-ACTIONS.md").read_text()
        for required in (
            "git diff --cached --binary",
            "Reapply the staged change set onto the rewritten tip",
            "privacy-rewrite-noarchives-work",
            "refs/original/*",
            "refs/privacy-audit/*",
            "No C4 rewrite",
        ):
            self.assertIn(required, text)

    def test_pr_draft_drops_stale_overclaims(self):
        text = (DOCS / "PR-BODY-DRAFT.md").read_text()
        for stale in (
            "fingerprint enrollment and authentication",
            "modem registration",
            "known harmless issue",
            "WiFi MAC address service",
            "blank dtbo",
            "100% reviewable",
            "devices/realme/reatoll/docs/research/",
        ):
            self.assertNotIn(stale, text)
        self.assertIn("fastboot -S 8M flash userdata", text)
        self.assertIn("HARDWARE_GATE_PASSED=false", text)
        self.assertIn("NEEDS MAINTAINER DECISION", (DOCS / "MAINTAINER-ACTIONS.md").read_text())


if __name__ == "__main__":
    unittest.main()
