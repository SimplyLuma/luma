# SPDX-License-Identifier: Apache-2.0
"""What the Notes window's base class calls on itself, the window that ships takes too: a method that replaces one of
NotesWindow's accepts every call that one accepts. Read from the source, so it needs no display."""
import ast
from pathlib import Path
import unittest

APPS = Path(__file__).resolve().parents[1] / "prairie_apps"
REPLACING = {"notes_lumaui.py": "NotesLumaWindow", "notes_phone.py": "NotesPhone", "notes_deleted_view.py": "NotesDeleted"}


def methods(file, name):
    tree = ast.parse((APPS / file).read_text())
    found = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == name)
    return [node for node in found.body if isinstance(node, ast.FunctionDef)
            and not any(isinstance(each, ast.Name) and each.id == "staticmethod" for each in node.decorator_list)]


def refused(before: ast.arguments, after: ast.arguments) -> str:
    places, taken = [*before.posonlyargs, *before.args], [*after.posonlyargs, *after.args]
    needed = len(places) - len(before.defaults)
    if len(taken) < len(places) and after.vararg is None:
        return f"takes {len(taken)} arguments, not {len(places)}"
    if len(taken) - len(after.defaults) > needed:
        return f"asks for more than {needed} arguments"
    names = {arg.arg for arg in [*taken, *after.kwonlyargs]}
    by_name = [arg.arg for arg in [*places[needed:], *before.kwonlyargs]]
    if after.kwarg is None and (missing := [name for name in by_name if name not in names]):
        return f"has no {', '.join(missing)}"
    given = {arg.arg for arg in before.kwonlyargs}
    if missing := [arg.arg for arg, default in zip(after.kwonlyargs, after.kw_defaults)
                   if default is None and arg.arg not in given]:
        return f"asks for {', '.join(missing)}"
    return ""


class Overrides(unittest.TestCase):
    def test_every_replaced_method_takes_the_same_calls(self):
        base = {method.name: method.args for method in methods("notes.py", "NotesWindow")}
        replaced = 0
        for file, name in REPLACING.items():
            for method in methods(file, name):
                if method.name in base and method.name != "__init__":
                    replaced += 1
                    self.assertEqual(refused(base[method.name], method.args), "", f"{name}.{method.name}")
        self.assertGreater(replaced, 20)

    def test_a_missing_argument_is_found(self):
        one, two = (ast.parse(text).body[0].args for text in (
            "def show(self, stored, shown=None): pass", "def show(self, stored): pass"))
        self.assertTrue(refused(one, two))
        self.assertFalse(refused(two, one))


if __name__ == "__main__":
    unittest.main()
