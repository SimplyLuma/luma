# SPDX-License-Identifier: Apache-2.0
"""Regression: kernel.py must not carry duplicate or dead GPU-admission code.

Defect (coordinator-verified): a reatoll admission path was added with two
identical REATOLL constant blocks, two is_reatoll() definitions and two
reatoll_kernel_admission() definitions, and no callers outside kernel.py —
duplicated dead code that also claimed verified-kernel/qualification without
hardware evidence. The correction omits the dead admission implementation.
These rules keep it omitted and catch the defect class generally.
"""
import ast
import re
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
KERNEL = ROOT / "src/luma-android/luma_android/kernel.py"
SRC = ROOT / "src/luma-android"


def top_level_names(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    funcs, assigns = [], []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.append(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigns.append(t.id)
    return funcs, assigns


def callers_outside(module_path: Path, name: str):
    """Return files under src/luma-android (other than module_path) referencing name."""
    hits = []
    for py in SRC.rglob("*.py"):
        if py.resolve() == module_path.resolve():
            continue
        try:
            text = py.read_text(encoding="utf-8")
        except OSError:
            continue
        if re.search(r"\b" + re.escape(name) + r"\b", text):
            hits.append(str(py.relative_to(ROOT)))
    return hits


class KernelNoDuplicateDefs(unittest.TestCase):
    def test_no_duplicate_top_level_functions(self):
        funcs, _ = top_level_names(KERNEL)
        dupes = {f for f in funcs if funcs.count(f) > 1}
        self.assertEqual(dupes, set(), f"duplicate function definitions: {dupes}")

    def test_no_duplicate_top_level_constants(self):
        _, assigns = top_level_names(KERNEL)
        dupes = {a for a in assigns if assigns.count(a) > 1}
        self.assertEqual(dupes, set(), f"duplicate constant assignments: {dupes}")

    def test_no_dead_reatoll_admission_code(self):
        """reatoll admission was omitted: no hardware evidence, no call path.

        If is_reatoll/reatoll_kernel_admission are ever (re)introduced they must
        have a real caller outside kernel.py; dead admission code is rejected.
        """
        text = KERNEL.read_text(encoding="utf-8")
        for name in ("is_reatoll", "reatoll_kernel_admission"):
            if re.search(r"def " + name + r"\b", text):
                callers = callers_outside(KERNEL, name)
                self.assertTrue(
                    callers,
                    f"{name} is defined in kernel.py but has no caller outside it "
                    "(dead code). Wire a real call path with tests or omit it.",
                )

    def test_every_kernel_admission_fn_has_an_external_caller(self):
        """General rule: any *_kernel_admission function needs a real call path."""
        funcs, _ = top_level_names(KERNEL)
        for fn in funcs:
            if fn.endswith("_kernel_admission"):
                callers = callers_outside(KERNEL, fn)
                self.assertTrue(
                    callers,
                    f"{fn} has no caller outside kernel.py (dead admission code).",
                )


if __name__ == "__main__":
    unittest.main()
