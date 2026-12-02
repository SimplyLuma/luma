# SPDX-License-Identifier: Apache-2.0
"""tools/interim/ci.py: a commit that only pins a CPU's cohort record runs the base's jobs of that CPU still owed."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[2] / "tools/interim/ci.py"
spec = importlib.util.spec_from_file_location("interim_ci", CI)
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


def job(name: str, kind: str, arch: str, status: str | None) -> dict:
    out = {"name": name, "kind": kind, "arch": arch}
    if status:
        out["result"] = {"status": status}
    return out


BASE = {
    "commit": "e49dd7d2",
    "jobs": [
        job("source-checks/tester", "check", "x86_64", "pass"),
        job("desktop-toolkit/admission/x86_64", "check", "x86_64", "pass"),
        job("desktop-toolkit/admission/aarch64", "check", "aarch64", "fail"),
        job("desktop-components/hop/x86_64", "build", "x86_64", "pass"),
        job("desktop-components/hop/aarch64", "build", "aarch64", "pending"),
        job("desktop-components/hop-viewer/aarch64", "build", "aarch64", "pending"),
        job("desktop-ui/nautilus/aarch64", "build", "aarch64", "skip"),
        job("desktop-ui/gnome-shell/aarch64", "build", "aarch64", "pass"),
        job("source-checks/gradle-wrapper", "skip", "aarch64", "skip"),
    ],
}


class CarryOwedJobsTests(unittest.TestCase):
    def test_the_base_jobs_of_the_pinned_cpu_not_passed_are_carried(self) -> None:
        carried = ci.owed_base_jobs(BASE, {"aarch64"})
        self.assertEqual([j["name"] for j in carried], [
            "desktop-toolkit/admission/aarch64",
            "desktop-components/hop/aarch64",
            "desktop-components/hop-viewer/aarch64",
            "desktop-ui/nautilus/aarch64",
        ])

    def test_carried_jobs_start_without_a_result_and_name_their_base(self) -> None:
        for carried in ci.owed_base_jobs(BASE, {"aarch64"}):
            self.assertNotIn("result", carried)
            self.assertEqual(carried["carried_from"], "e49dd7d2")
        self.assertIn("result", BASE["jobs"][2])  # the base record is left as it was

    def test_other_cpus_are_not_carried(self) -> None:
        self.assertEqual(ci.owed_base_jobs(BASE, {"x86_64"}), [])
        self.assertEqual(ci.owed_base_jobs({"commit": "x", "jobs": []}, {"aarch64"}), [])


if __name__ == "__main__":
    unittest.main()
