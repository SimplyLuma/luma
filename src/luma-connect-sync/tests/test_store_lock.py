# SPDX-License-Identifier: Apache-2.0
"""The service's threads share one connection to each of its stores: whoever uses it holds the store's lock."""
from __future__ import annotations

import ast
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

PACKAGE = Path(__file__).resolve().parent.parent / "luma_connect_sync"
sys.path.insert(0, str(PACKAGE.parent))

from luma_connect_sync.device_data import Owners, unanswered  # noqa: E402
from luma_connect_sync.engine import LocalState  # noqa: E402

# Opened before anyone else has it, or called with the lock held.
ALONE = {"__init__", "_data", "_reset_tokens", "_next_seq"}


def without_lock(node: ast.AST, inside: str = "", held: bool = False):
    for child in ast.iter_child_nodes(node):
        name, lock = inside, held
        if isinstance(child, ast.FunctionDef):
            name, lock = child.name, False
        elif isinstance(child, ast.With):
            lock = held or any(ast.unparse(item.context_expr).endswith(".lock") for item in child.items)
        elif isinstance(child, ast.Attribute) and child.attr.startswith("execute") and ast.unparse(child.value).endswith(".db") and not held and name not in ALONE:
            yield f"{name}, line {child.lineno}"
        yield from without_lock(child, name, lock)


class StoreLockTests(unittest.TestCase):
    def test_everyone_takes_it(self) -> None:
        found = {str(path.relative_to(PACKAGE)): rows for path in PACKAGE.rglob("*.py") if (rows := list(without_lock(ast.parse(path.read_text()))))}
        self.assertEqual(found, {})

    def test_read_while_it_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            local = LocalState(Path(folder) / "state.sqlite")
            local.put("return:wifi", 1)
            for number in range(200):
                local.put(f"apart:app:{number}", {"a": [1]})
            owners, failed, done = SimpleNamespace(local=local), [], threading.Event()

            def run(work) -> None:
                try:
                    while not done.is_set():
                        work()
                except Exception as error:  # noqa: BLE001
                    failed.append(repr(error))
            works = [lambda: self.assertEqual(len(Owners.local_rows(owners, "apart:app:")), 200), lambda: unanswered(local, "wifi", True),
                     lambda: local.put("other", 1), lambda: local.get("other")]
            threads = [threading.Thread(target=run, args=(work,)) for work in works * 2]
            for thread in threads:
                thread.start()
            done.wait(1.5)
            done.set()
            for thread in threads:
                thread.join()
            self.assertEqual(failed, [])


if __name__ == "__main__":
    unittest.main()
