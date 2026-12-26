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
a .patch source adds to .js files (Luma's patches to GNOME Shell). C is read
from .c files and from what a patch series leaves in them: a line that a later
patch replaces doesn't count. "unconverted" lists the C files that aren't
marked yet; one that has nothing left to mark must leave the list.
Catalogs listed under "catalogs" must pass msgfmt --check when gettext is
installed. A line ending in ``# i18n: ignore`` (Python), ``// i18n: ignore``
(JS) or ``/* i18n: ignore */`` (C) is skipped.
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


# C calls whose string arguments never reach a person's screen: names, keys, traces, tests.
C_QUIET = re.compile(
    r"\w+_set_static_name|g_(?:warning|debug|message|critical|error|info|print|printerr|assert\w*|return_\w+|test_\w+|log\w*|quark_\w+|"
    r"str_equal|strcmp0|str_has_\w+|ascii_\w+|strsplit\w*|strjoin\w*|strstr_len|build_\w+|getenv|setenv|"
    r"signal_\w+|settings_\w+|variant_\w+|dbus_\w+|file_\w+|app_info_\w+|key_file_\w+|hash_table_\w+|"
    r"object_(?:get|get_data|set_data|set_data_full|bind_property|class_\w+)|regex_\w+|date_time_new\w*|"
    r"param_spec_\w+|type_\w+|resource\w*|spawn_\w+|subprocess_\w+|find_program_in_path|menu_\w+_action\w*|"
    r"simple_action_\w+|action_\w+|themed_icon_new\w*)"
    r"|prop_double"  # Numeric D-Bus property names in Settings, e.g. UPower Energy.
    r"|G_(?:DEFINE|DECLARE|STRINGIFY|LOG|IMPLEMENT)\w*|json_\w+|str\w*cmp|str(?:str|chr|spn)|\w*getenv"
    r"|\w*_(?:css_class|css_classes|css_name|icon|icon_name|icon_new|get|flag|lookup|report_error|asset_path)"
    r"|gtk_(?:widget_(?:set_name|activate_action|class_\w+|action_\w+)|css_provider_\w+|builder_\w+|image_\w+|"
    r"stack_(?:set_visible_child_name|get_child_by_name|add_named)|icon_theme_\w+|shortcut\w*)"
    r"|(?:nm|udisks|polkit|pa|meta|xkb|xdp|cairo|gst)_\w+")
C_TOKEN = re.compile(r"""(?P<comment>/\*.*?\*/|//[^\n]*)|(?P<include>^[ \t]*\#[ \t]*include[^\n]*)|(?P<char>'(?:\\.|[^'\\\n])+')"""
                     r"""|(?P<string>"(?:\\.|[^"\\\n])*")|(?P<name>[A-Za-z_]\w*)|(?P<punct>[(){}\[\];,])|(?P<line>\n)|(?P<other>[^\s])""",
                     re.S | re.M)
C_FORMAT = re.compile(r"G_\w+_(?:FORMAT|MODIFIER)|PRI\w+")
C_ESCAPE = re.compile(r"\\(?:x[0-9A-Fa-f]{2}|[0-7]{1,3}|u[0-9A-Fa-f]{4}|.)")
C_COUNT = re.compile(r"%(?:l*[diu]|\{n\}) [A-Za-z]{3,}")


def c_text(literal: str) -> str:
    known = {'\\"': '"', "\\'": "'", "\\n": " ", "\\t": " ", "\\\\": "\\"}
    return C_ESCAPE.sub(lambda m: known.get(m.group(0), "…"), literal[1:-1])


def c_strings(source: str) -> list[tuple[int, int, str, bool]]:
    """(first line, last line, text, marked) for the human-looking strings in C; the source may start inside a comment."""
    end, start = source.find("*/"), source.find("/*")
    if end >= 0 and (start < 0 or end < start):
        source = "\n" * source.count("\n", 0, end) + source[end + 2:]
    lines = source.splitlines()
    found: list[tuple[int, int, str, bool]] = []
    calls: list[str] = []                             # what each open bracket belongs to
    number, name, pending = 1, "", None               # pending: [first line, last line, text]

    def finish() -> None:
        nonlocal pending
        if pending is None:
            return
        first, last, text = pending
        pending = None
        if not (looks_human(text) or C_COUNT.search(text)):
            return
        if any(lines[n - 1].rstrip().endswith("/* i18n: ignore */") for n in range(first, last + 1)):
            return
        marked = any(call in MARKERS for call in calls)
        if marked or not any(C_QUIET.fullmatch(call) for call in calls):
            found.append((first, last, text, marked))

    for token in C_TOKEN.finditer(source):
        kind, value = token.lastgroup, token.group(0)
        if kind == "string":
            if pending is None:
                pending = [number, number, ""]
            pending[1], pending[2] = number, pending[2] + c_text(value)
            continue
        if kind == "name" and pending is not None and C_FORMAT.fullmatch(value):
            pending[2] += "d"                         # "%" G_GINT64_FORMAT " items" is "%d items"
            continue
        if kind in ("line", "comment", "include"):
            number += value.count("\n")
            continue
        finish()
        if value in ("(", "{", "["):
            calls.append(name if value == "(" else "")
        elif value in (")", "}", "]") and calls:
            calls.pop()
        name = value if kind == "name" else ""
    finish()
    return found


def c_file_strings(path: Path) -> list[tuple[int, str, bool]]:
    return [(first, text, marked) for first, _last, text, marked in c_strings(path.read_text(encoding="utf-8"))]


HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def series_c_strings(patches: list[Path]) -> list[tuple[Path, int, str, str, bool]]:
    """(patch, its line, C file, text, marked) for the strings a patch series leaves in C files, in series order."""
    kept: dict[str, list[tuple[tuple[str, ...], Path, int, str, bool]]] = {}
    for path in patches:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        source, target, index = "", "", 0
        while index < len(lines):
            line, index = lines[index], index + 1
            if line.startswith("--- "):
                source = line[4:].split("\t")[0].strip().removeprefix("a/")
            if line.startswith("+++ "):
                target = line[4:].split("\t")[0].strip().removeprefix("b/")
                if target == "/dev/null":             # the file is gone
                    kept.pop(source, None)
            hunk = HUNK.match(line)
            if not hunk or not target.endswith(".c") or re.search(r"(?:^|/)tests?[-/]", target):
                continue
            old, new = int(hunk.group(1) or 1), int(hunk.group(2) or 1)
            result: list[tuple[int, str, bool]] = []  # the hunk's new side: (patch line, text, added)
            removed: list[str] = []
            while index < len(lines) and (old > 0 or new > 0):
                line, index = lines[index], index + 1
                if line.startswith("\\"):
                    continue
                if line.startswith("-"):
                    removed.append(line[1:])
                    old -= 1
                    continue
                new -= 1
                old -= not line.startswith("+")
                result.append((index, line[1:], line.startswith("+")))
            strings = kept.setdefault(target, [])
            for text in removed:
                gone = next((entry for entry in strings if text in entry[0]), None)
                if gone:                              # and any other string of that place
                    strings[:] = [entry for entry in strings if entry[:3] != gone[:3]]
            for first, last, text, marked in c_strings("\n".join(text for _n, text, _a in result)):
                span = result[first - 1:last]
                if any(added for _n, _t, added in span):
                    strings.append((tuple(t for _n, t, _a in span), path, span[0][0], text, marked))
    return [(path, number, target, text, marked) for target, strings in sorted(kept.items())
            for _span, path, number, text, marked in strings]


READERS = {".c": c_file_strings, ".py": python_strings, ".js": js_strings, ".jsx": jsx_strings, ".patch": patch_strings}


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
    component["_waiting"] = set()                     # listed C files that do have text to mark
    unconverted = set(component.get("unconverted", []))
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
        patches = [path for path in sorted(ROOT.glob(pattern)) if path.suffix == ".patch"]
        for path, line, target, text, is_marked in series_c_strings(patches):
            if is_marked:
                marked.add(text)
            elif target in unconverted:
                component["_waiting"].add(target)
            else:
                unmarked.append((f"{path.relative_to(ROOT)} ({target})", line, text))
    component["_converted"] = sorted(unconverted - component["_waiting"])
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
        for target in component["_converted"]:
            print(f"{CONFIG.relative_to(ROOT)}: {name}: nothing left to mark, remove it from unconverted: {target}")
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
        if new or stale or missing or broken or component["_converted"]:
            failed += 1
        else:
            waiting = f"; {len(component['_waiting'])} files not marked yet" if component["_waiting"] else ""
            print(f"{name}: every user-facing string is marked ({len(allowed)} left unmarked on purpose{waiting})")
    if failed:
        print("Mark new strings with _() (see docs/translation.md), or add a string the component must not "
              "translate to its baseline.", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
