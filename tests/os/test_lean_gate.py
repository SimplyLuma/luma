# SPDX-License-Identifier: Apache-2.0
"""The lean gate's verdicts: over budget, worse than the last nightly, not measured."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("lean_gate", ROOT / "tools/lean-gate/lean-gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
BUDGETS = json.loads(gate.BUDGET.read_text())["figures"]


class LeanGateTest(unittest.TestCase):
    def verdicts(self, result, base=None):
        return {row[0]: row[-1] for row in gate.check(result, BUDGETS, base)}

    def test_every_budget_leaves_room_above_its_goal(self):
        for name, entry in BUDGETS.items():
            self.assertEqual(set(entry), {"budget", "goal", "margin"}, name)
            self.assertLessEqual(entry["goal"], entry["budget"], name)

    def test_at_budget_passes_and_over_it_fails(self):
        at = {name: entry["budget"] for name, entry in BUDGETS.items()}
        self.assertEqual({v for v in self.verdicts(at).values() if v.startswith("FAIL")}, set())
        self.assertEqual(self.verdicts({**at, "used_mb": at["used_mb"] + 1})["used_mb"], "FAIL: over budget")

    def test_worse_than_the_last_nightly_fails_within_the_budget(self):
        last = {name: entry["goal"] for name, entry in BUDGETS.items()}
        self.assertEqual(set(self.verdicts(last, last).values()), {"goal met"})
        worse = {**last, "python_mb": last["python_mb"] + BUDGETS["python_mb"]["margin"] + 1}
        self.assertEqual(self.verdicts(worse, last)["python_mb"], "FAIL: worse than the last nightly")

    def test_what_was_not_measured_is_a_failure_and_ends_1(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "now.json"
            path.write_text("{}")
            with contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(gate.main(["check", str(path)]), 1)
            self.assertEqual(said.getvalue().count("FAIL: not measured"), len(BUDGETS))


if __name__ == "__main__":
    unittest.main()
