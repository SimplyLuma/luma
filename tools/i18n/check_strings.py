#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fail on user-facing strings that are not marked for translation.

Each component that has opted in lists itself in tools/i18n/components.json
with its gettext domain, its sources and a baseline file. The baseline holds
the strings the component deliberately leaves unmarked (proper names, names a
language gives itself, command words) and, while a component is being
converted, the ones still to mark. A string that is in neither the marked set
nor the baseline fails the check, so the count can only go down.

    check_strings.py                      check every listed component
    check_strings.py luma-setup           check one
    check_strings.py --update luma-setup  rewrite its baseline from the tree

Python sources are read with ast; GJS sources by pattern, and so are the lines
a .patch source adds to .js files (Luma's patches to GNOME Shell). Catalogs
listed under "catalogs" must pass msgfmt --check when gettext is installed. A line ending in
``# i18n: ignore`` (Python) or ``// i18n: ignore`` (JS) is skipped.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).with_name("components.json")

MARKERS = {"_", "N_", "C_", "NC_", "ngettext", "pgettext", "npgettext", "gettext", "dgettext"}
# Calls whose string arguments never reach a person's screen.
QUIET_CALLS = {
    "print", "debug", "info", "warning", "warn", "error", "exception", "critical", "log",
    "getLogger", "getenv", "get", "setdefault", "pop", "startswith", "endswith", "split", "rsplit",
    "join", "replace", "strip", "format_map", "encode", "decode", "open", "Path", "run", "Popen",
    "check_output", "check_call", "call", "require_version", "add_css_class", "remove_css_class",
    "set_css_classes", "set_name", "set_icon_name", "lookup_action", "activate_action", "add_action",
    "connect", "emit", "get_property", "set_property", "get_value", "get_string", "get_boolean",
    "set_string", "set_boolean", "set_enum", "get_enum", "set_value", "new_for_path", "load_from_path",
    "add_provider_for_display", "call_sync", "call", "get_object", "new_for_bus_sync", "Variant",
    "new_from_icon_name", "set_from_icon_name", "setattr", "getattr", "hasattr", "isinstance",
    "write", "match", "search", "fullmatch", "sub", "compile", "findall", "re", "environ",
    "set_accels_for_action", "set_visible_child_name", "get_child_by_name", "add_named",
    "add_titled", "set_key_capture_widget",
}
QUIET_KEYWORDS = {
    "css_classes", "css_name", "name", "icon_name", "action_name", "id", "application_id",
    "file", "path", "key", "schema", "orientation", "halign", "valign", "kind", "role", "mode",
    "state", "default", "format", "encoding", "errors", "dest", "metavar", "type", "file_name",
}
WORD = re.compile(r"[A-Za-z][a-z’']+")


def looks_human(text: str) -> bool:
    """Prose or a label a person reads: words, not identifiers, paths or markup."""
    s = text.strip()
    if len(s) < 2 or not re.search(r"[A-Za-z]", s):
        return False
    if re.search(r"[/\\_=<>{}|;#@$]|://|^\.|\.\w+$|^-", re.sub(r"\{[a-z_]*\}|%[sd]|%\([a-z_]+\)[sd]", "", s)):
        return False
    if re.match(r"[)\]},.?:+(]", s) or re.search(r"\?\?|&&|\)\s*[.,;:?]|\(\s*$|\b(?:rgba?|px)\b", s):
        return False                                # code between two literals on one line
    if re.fullmatch(r"[a-z0-9.\-:]+", s):        # ids, actions, key names
        return False
    if re.match(r"[a-z][\w-]*: ", s):               # "startup: style" trace tags
        return False
    if re.fullmatch(r"[A-Z0-9_]+", s):            # constants, env names
        return False
    words = WORD.findall(s)
    if not words:
        return False
    if " " in s:
        return len(words) >= 2 or s[0].isupper()
    return s[0].isupper() and s[1:].islower() and len(s) >= 3


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def python_strings(path: Path) -> list[tuple[int, str, bool]]:
    """(line, text, marked) for every human-looking string constant."""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, str(path))
    lines = source.splitlines()
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(body[0].value)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            # an f-string reads as one text: f"{n} app{s}" is "{n} app{n}", a count a person sees
            text = "".join(v.value if isinstance(v, ast.Constant) else "{n}" for v in node.values)
            if not (looks_human(text) or re.search(r"\{n\} [A-Za-z]{2,}", text)):
                continue
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docstrings
              and not isinstance(parents.get(node), ast.JoinedStr)):
            text = node.value
            if not looks_human(text):
                continue
        else:
            continue
        line = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
        if line.rstrip().endswith("# i18n: ignore"):
            continue
        marked = quiet = False
        child, parent = node, parents.get(node)
        while parent is not None:
            if isinstance(parent, ast.JoinedStr):
                pass
            elif isinstance(parent, ast.Call):
                name = _call_name(parent)
                if name in MARKERS:
                    marked = True
                    break
                if name in QUIET_CALLS or name.endswith(("Error", "Exception", "Warning")):
                    quiet = True
                    break
                if any(k.value is child and k.arg in QUIET_KEYWORDS for k in parent.keywords):
                    quiet = True
                    break
            elif isinstance(parent, (ast.Raise, ast.Assert, ast.Compare, ast.Subscript)):
                quiet = True
                break
            elif isinstance(parent, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "__all__" for t in parent.targets):
                quiet = True
                break
            elif isinstance(parent, ast.Dict) and child in parent.keys:
                quiet = True
                break
            elif isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
                break
            child, parent = parent, parents.get(parent)
        if not quiet:
            found.append((node.lineno, text, marked))
    return found


JS_MARKED = re.compile(r"""(?<![\w$])(?:_|N_|C_|ngettext|pgettext)\(\s*(?:(['"])(?:\\.|(?!\1).)*\1\s*,\s*)?(['"])((?:\\.|(?!\2).)*)\2""")
JS_LITERAL = re.compile(r"""(['"])((?:\\.|(?!\1).){2,})\1""")
JS_QUIET = re.compile(r"""\b(log|logError|console\.\w+|throw|Error|import|require|style_class|add_style_class_name|remove_style_class_name|connect|emit|get_\w+|set_style|Gio\.\w+|GLib\.\w+|imports|lookup|style|icon_name|gicon|name)\b""")


def js_line(number: int, line: str, found: list[tuple[int, str, bool]]) -> None:
    stripped = line.strip()
    if stripped.startswith(("//", "*", "/*")) or stripped.endswith("// i18n: ignore"):
        return
    for match in JS_MARKED.finditer(line):
        found.append((number, match.group(3), True))
    rest = JS_MARKED.sub("", line)
    if JS_QUIET.search(rest):
        return
    for match in JS_LITERAL.finditer(rest):
        if looks_human(match.group(2)):
            found.append((number, match.group(2), False))


def js_strings(path: Path) -> list[tuple[int, str, bool]]:
    found: list[tuple[int, str, bool]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        js_line(number, line, found)
    return found


JSX_TEXT = re.compile(r">([^<>{}`]*[A-Za-z][^<>{}`]*)<")
JSX_LINE = re.compile(r"[A-Z][^<>{}=;`]*")


def jsx_strings(path: Path) -> list[tuple[int, str, bool]]:
    """JS strings plus JSX text: >Text< on one line, or a line of bare text after a tag."""
    found: list[tuple[int, str, bool]] = []
    previous = ""
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        js_line(number, line, found)
        stripped = line.strip()
        if not stripped.endswith("// i18n: ignore") and not stripped.startswith(("//", "*", "/*")):
            for match in JSX_TEXT.finditer(stripped):
                if looks_human(match.group(1)):
                    found.append((number, match.group(1).strip(), False))
            if previous.endswith(">") and JSX_LINE.fullmatch(stripped) and looks_human(stripped):
                found.append((number, stripped, False))
        if stripped:
            previous = stripped
    return found


def patch_strings(path: Path) -> list[tuple[int, str, bool]]:
    """The lines a patch adds to .js files, read as GJS; line numbers are the patch's."""
    found: list[tuple[int, str, bool]] = []
    target = ""
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if line.startswith("+++ "):
            target = line[4:].split("\t")[0].strip()
        elif line.startswith("+") and target.endswith(".js"):
            js_line(number, line[1:], found)
    return found


READERS = {".py": python_strings, ".js": js_strings, ".jsx": jsx_strings, ".patch": patch_strings}


def check_catalogs(component: dict) -> list[str]:
    """msgfmt --check on the component's catalogs, when gettext is installed."""
    msgfmt = shutil.which("msgfmt")
    problems: list[str] = []
    if msgfmt is None:
        return problems
    for pattern in component.get("catalogs", []):
        for path in sorted(ROOT.glob(pattern)):
            run = subprocess.run([msgfmt, "--check", "-o", os.devnull, str(path)], capture_output=True, text=True)
            if run.returncode:
                problems += [line for line in run.stderr.splitlines() if line.strip()]
    return problems


def scan(component: dict) -> tuple[list[tuple[str, int, str]], set[str]]:
    unmarked, marked = [], set()
    component["_marked_files"] = set()
    for pattern in component["sources"]:
        for path in sorted(ROOT.glob(pattern)):
            if any(part in ("tests", "test", "__pycache__") for part in path.relative_to(ROOT).parts):
                continue
            reader = READERS.get(path.suffix)
            if reader is None:
                continue
            for line, text, is_marked in reader(path):
                if is_marked:
                    marked.add(text)
                    component["_marked_files"].add(path)
                else:
                    unmarked.append((str(path.relative_to(ROOT)), line, text))
    return unmarked, marked


def baseline_entries(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {line.rstrip("\n") for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="rewrite the baseline from the tree")
    parser.add_argument("components", nargs="*")
    args = parser.parse_args(argv)
    config = json.loads(CONFIG.read_text(encoding="utf-8"))["components"]
    names = args.components or sorted(config)
    failed = 0
    for name in names:
        component = config[name]
        unmarked, _marked = scan(component)
        baseline_path = ROOT / component["baseline"]
        if args.update:
            header = ("# Strings in %s left unmarked on purpose (names, a language's own name, command words).\n"
                      "# One per line; tools/i18n/check_strings.py fails on any other unmarked string.\n" % name)
            baseline_path.parent.mkdir(parents=True, exist_ok=True)
            baseline_path.write_text(header + "".join(t + "\n" for t in sorted({t for _, _, t in unmarked})),
                                     encoding="utf-8")
            print(f"{name}: baseline has {len({t for _, _, t in unmarked})} strings")
            continue
        allowed = baseline_entries(baseline_path)
        new = [(f, n, t) for f, n, t in unmarked if t not in allowed]
        for f, n, t in new:
            print(f"{f}:{n}: not marked for translation: {t!r}")
        stale = allowed - {t for _, _, t in unmarked}
        for t in sorted(stale):
            print(f"{component['baseline']}: no longer in the source, remove it: {t!r}")
        missing = []
        if component.get("potfiles"):
            potfiles = ROOT / component["potfiles"]
            base = potfiles.parent.parent
            listed = {base / line.strip() for line in potfiles.read_text(encoding="utf-8").splitlines()
                      if line.strip() and not line.startswith("#")}
            missing = sorted(component["_marked_files"] - listed)
            for path in missing:
                print(f"{component['potfiles']}: add {path.relative_to(base)} (it has translatable strings)")
        broken = check_catalogs(component)
        for line in broken:
            print(line)
        if new or stale or missing or broken:
            failed += 1
        else:
            print(f"{name}: every user-facing string is marked ({len(allowed)} left unmarked on purpose)")
    if failed:
        print("Mark new strings with _() (see docs/translation.md), or add a string the component must not "
              "translate to its baseline.", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
