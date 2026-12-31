# SPDX-License-Identifier: Apache-2.0
"""The lean gate's verdicts: over budget, worse than the last nightly, not measured."""
import contextlib
import importlib.util
import io
import json
import os
import py_compile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("lean_gate", ROOT / "tools/lean-gate/lean-gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
guest_spec = importlib.util.spec_from_file_location("lean_guest", ROOT / "tools/lean-gate/guest.py")
guest = importlib.util.module_from_spec(guest_spec)
guest_spec.loader.exec_module(guest)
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


class GuestTest(unittest.TestCase):
    def test_finds_the_python_files_every_start_translates_again(self):
        with tempfile.TemporaryDirectory() as folder:
            code = Path(folder) / "usr/lib/python3.14/site-packages/luma_thing"
            code.mkdir(parents=True)
            for name in ("fresh", "touched", "checked", "changed", "without"):
                (code / f"{name}.py").write_text("one = 1\n")
            timestamp, checked = py_compile.PycInvalidationMode.TIMESTAMP, py_compile.PycInvalidationMode.CHECKED_HASH
            for name, mode in (("fresh", timestamp), ("touched", timestamp), ("checked", checked), ("changed", checked)):
                py_compile.compile(code / f"{name}.py", invalidation_mode=mode, doraise=True)
            os.utime(code / "touched.py", (0, 0))       # what an image does to every file
            os.utime(code / "checked.py", (0, 0))
            (code / "changed.py").write_text("one = 2\n")
            found = guest.caches(folder)
            self.assertEqual(found["python_files_without_cache"], 3)
            self.assertEqual(found["worst"], [(f"{code.parent}/luma_thing", 3)])

    def test_counts_what_a_sign_in_forces_to_the_drive(self):
        lines = """# tracer: nop
     dconf-service-1412    [001] .....    52.104: sys_fsync(fd: 9)
     dconf-service-1412    [001] .....    52.304: sys_fdatasync(fd: 9)
   (d-ask-pass)-77      [000] .....    52.400: sched_process_exec: filename=/usr/bin/true pid=77 old_pid=77
   pool-1-gnome-s-2105    [000] .....    52.500: sys_fsync(fd: 40)""".splitlines()
        self.assertEqual(guest.signin_counts(lines), {"signin_syncs": 3, "signin_programs": 1,
                                                      "signin_syncs_by": [("dconf-service", 2), ("pool-1-gnome-s", 1)]})


if __name__ == "__main__":
    unittest.main()
