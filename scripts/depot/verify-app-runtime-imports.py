#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Refuse an app that imports luma_appkit names its runtime does not have,
or its own modules it does not ship.

An app is built against the published Luma Platform, but Python resolves
`from luma_appkit import restore` only when that line runs, often in a
method, so a build and a smoke import pass and the app fails at start on
every device. This reads every Python file the app installs, finds what it
takes from luma_appkit, and checks each name against the runtime's
luma_appkit sources: a submodule, a top-level name, or a name its lazy
`__getattr__` serves. An import inside `try` that handles ImportError is
optional (the app has a fallback) and is not required.

The same holds for the app's own packages: a recipe that installs a
package's modules one by one can miss one, and the app then fails at start
with ModuleNotFoundError. Every import of a package the app ships (relative
imports, and absolute ones whose top-level package is in the app's
site-packages), in its site-packages and its Python launchers in bin/, must
resolve to a module the app or its runtime ships.

    verify-app-runtime-imports.py --app BUILD/files --runtime PLATFORM/files

Prints a JSON report; exits 1 when a required name or module is missing.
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
    """Inside a `try` body whose handlers take ImportError (or wider), or `if TYPE_CHECKING`."""
    for parent, child in zip(stack, stack[1:]):
        if isinstance(parent, ast.If) and child in parent.body and (
                (isinstance(parent.test, ast.Name) and parent.test.id == "TYPE_CHECKING") or
                (isinstance(parent.test, ast.Attribute) and parent.test.attr == "TYPE_CHECKING")):
            return True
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


def own_wanted(tree: ast.AST, package: list[str], own: set[str]):
    """(module, name or None, line, optional) for each import of a package the app ships.

    PACKAGE is the importing module's package (["a", "b"] for a/b/c.py and a/b/__init__.py)."""
    stack: list[ast.AST] = []

    def visit(node: ast.AST):
        stack.append(node)
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[:len(package) - node.level + 1] if node.level <= len(package) else None
                module = ".".join((base or []) + ([node.module] if node.module else []))
                if base is not None and module:
                    for alias in node.names:
                        yield module, None if alias.name == "*" else alias.name, node.lineno, guarded(stack)
            elif node.module and node.module.split(".")[0] in own:
                for alias in node.names:
                    yield node.module, None if alias.name == "*" else alias.name, node.lineno, guarded(stack)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in own:
                    yield alias.name, None, node.lineno, guarded(stack)
        for child in ast.iter_child_nodes(node):
            yield from visit(child)
        stack.pop()

    yield from visit(tree)


HOST_ONLY_FILE = "packaging/flatpak/host-only-imports.json"


def host_only_modules(app_id: str | None, repo: Path = Path(__file__).resolve().parents[2]) -> dict[str, str]:
    """{module: reason} the app imports only outside its sandbox and does not ship."""
    path = repo / HOST_ONLY_FILE
    if not app_id or not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get(app_id, {})


def python_launcher(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            first = stream.readline(200)
    except OSError:
        return False
    return first.startswith(b"#!") and b"python" in first


def check_own(app: Path, runtime: Path, host_only: dict[str, str] | None = None) -> dict:
    """Imports of the app's own packages that resolve to no module it or its runtime ships.

    `from package import name` needs NAME in the package or a NAME submodule;
    `from package.module import name` needs the module only (its names are the
    module's own business). HOST_ONLY names modules the app imports only
    outside its sandbox, which it does not ship on purpose."""
    app_sites = site_packages(app)
    sites = app_sites + site_packages(runtime)
    own = {path.stem if path.suffix == ".py" else path.name
           for site in app_sites for path in site.iterdir()
           if path.name != "__pycache__" and (path.suffix == ".py" or path.is_dir())}
    host_only = host_only or {}
    cache: dict[str, tuple[Path, set[str]] | None] = {}

    def found(dotted: str) -> tuple[Path, set[str]] | None:
        if dotted not in cache:
            source = module_source(sites, dotted)
            cache[dotted] = (source, provided(source)) if source else None
        return cache[dotted]

    def resolves(module: str, name: str | None) -> bool:
        if module in host_only or (name and f"{module}.{name}" in host_only):
            return True
        hit = found(module)
        if hit is None:
            return False
        source, names = hit
        return name is None or source.name != "__init__.py" or name in names or found(f"{module}.{name}") is not None

    files: list[tuple[Path, list[str]]] = []
    for site in app_sites:
        for path in sorted(site.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            parts = list(path.relative_to(site).with_suffix("").parts)
            files.append((path, parts[:-1]))
    bin_dir = app / "bin"
    if bin_dir.is_dir():
        files.extend((path, []) for path in sorted(bin_dir.iterdir()) if path.is_file() and python_launcher(path))

    missing, checked = [], 0
    for path, package in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        except (SyntaxError, UnicodeDecodeError, ValueError):
            continue
        for module, name, line, optional in own_wanted(tree, package, own):
            if optional:
                continue
            checked += 1
            if not resolves(module, name):
                what = f"{module}.{name}" if name else module
                missing.append({"file": str(path.relative_to(app)), "line": line, "import": what})
    return {"checked": checked, "missing": missing}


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
    parser.add_argument("--app-id", help="read this app's host-only modules from " + HOST_ONLY_FILE)
    args = parser.parse_args(argv)
    report = check(args.app, args.runtime)
    report["own"] = check_own(args.app, args.runtime, host_only_modules(args.app_id))
    print(json.dumps(report, indent=2))
    for entry in report["missing"]:
        print(f"{entry['file']}:{entry['line']}: {entry['import']} is not in the published runtime; "
              "publish the runtime first, or import it inside try/except ImportError with a fallback",
              file=sys.stderr)
    for entry in report["own"]["missing"]:
        print(f"{entry['file']}:{entry['line']}: {entry['import']} is not installed in the app; "
              "add it to the recipe's build-commands", file=sys.stderr)
    return 1 if report["missing"] or report["own"]["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
