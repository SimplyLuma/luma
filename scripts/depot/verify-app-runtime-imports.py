#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Refuse an app that imports luma_appkit names its runtime does not have.

An app is built against the published Luma Platform, but Python resolves
`from luma_appkit import restore` only when that line runs, often in a
method, so a build and a smoke import pass and the app fails at start on
every device. This reads every Python file the app installs, finds what it
takes from luma_appkit, and checks each name against the runtime's
luma_appkit sources: a submodule, a top-level name, or a name its lazy
`__getattr__` serves. An import inside `try` that handles ImportError is
optional (the app has a fallback) and is not required.

    verify-app-runtime-imports.py --app BUILD/files --runtime PLATFORM/files

Prints a JSON report; exits 1 when a required name is missing.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import sys

PACKAGE = "luma_appkit"
OPTIONAL = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def site_packages(root: Path) -> list[Path]:
    return sorted(path for path in root.glob("lib/python3*/site-packages") if path.is_dir())


def module_source(sites: list[Path], dotted: str) -> Path | None:
    parts = dotted.split(".")
    for site in sites:
        base = site.joinpath(*parts)
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.is_file():
                return candidate
    return None


def provided(path: Path) -> set[str]:
    """Top-level names a module defines, lists in __all__, or serves lazily."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            if node.name == "__getattr__":
                names.update(value.value for value in ast.walk(node)
                             if isinstance(value, ast.Constant) and isinstance(value.value, str))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                names.update(name.id for name in ast.walk(target) if isinstance(name, ast.Name))
            if any(isinstance(target, ast.Name) and target.id == "__all__" for target in targets) and node.value:
                names.update(value.value for value in ast.walk(node.value)
                             if isinstance(value, ast.Constant) and isinstance(value.value, str))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, (ast.If, ast.Try)):
            for child in ast.walk(node):
                if isinstance(child, (ast.Import, ast.ImportFrom)):
                    names.update((alias.asname or alias.name).split(".")[0] for alias in child.names)
                elif isinstance(child, (ast.FunctionDef, ast.ClassDef)):
                    names.add(child.name)
                elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                    names.add(child.id)
    return names


def guarded(stack: list[ast.AST]) -> bool:
    """Inside a `try` body whose handlers take ImportError (or wider)."""
    for parent, child in zip(stack, stack[1:]):
        if isinstance(parent, ast.Try) and child in parent.body:
            for handler in parent.handlers:
                if handler.type is None:
                    return True
                kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
                if any(isinstance(kind, ast.Name) and kind.id in OPTIONAL for kind in kinds):
                    return True
    return False


def wanted(tree: ast.AST):
    """(module, name or None, line, optional) for each luma_appkit import."""
    stack: list[ast.AST] = []

    def visit(node: ast.AST):
        stack.append(node)
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and (
                node.module == PACKAGE or node.module.startswith(PACKAGE + ".")):
            for alias in node.names:
                if alias.name != "*":
                    yield node.module, alias.name, node.lineno, guarded(stack)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(PACKAGE + "."):
                    yield alias.name, None, node.lineno, guarded(stack)
        for child in ast.iter_child_nodes(node):
            yield from visit(child)
        stack.pop()

    yield from visit(tree)


def check(app: Path, runtime: Path) -> dict:
    sites = site_packages(runtime)
    cache: dict[str, set[str] | None] = {}

    def names_of(dotted: str) -> set[str] | None:
        if dotted not in cache:
            source = module_source(sites, dotted)
            cache[dotted] = provided(source) if source else None
        return cache[dotted]

    missing, checked = [], 0
    for path in sorted(app.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        except (SyntaxError, UnicodeDecodeError, ValueError):
            continue
        for module, name, line, optional in wanted(tree):
            if optional:
                continue
            checked += 1
            exports = names_of(module)
            if exports is None:
                ok = False
            elif name is None:
                ok = True
            else:
                ok = name in exports or names_of(f"{module}.{name}") is not None
            if not ok:
                what = f"{module}.{name}" if name else module
                missing.append({"file": str(path.relative_to(app)), "line": line, "import": what})
    return {"runtime_kit": bool(names_of(PACKAGE) is not None), "checked": checked, "missing": missing}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", type=Path, required=True, help="the app's installed files (/app)")
    parser.add_argument("--runtime", type=Path, required=True, help="the runtime's files (/usr)")
    args = parser.parse_args(argv)
    report = check(args.app, args.runtime)
    print(json.dumps(report, indent=2))
    for entry in report["missing"]:
        print(f"{entry['file']}:{entry['line']}: {entry['import']} is not in the published runtime; "
              "publish the runtime first, or import it inside try/except ImportError with a fallback",
              file=sys.stderr)
    return 1 if report["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
