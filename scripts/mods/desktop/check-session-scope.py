#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""check-session-scope.py TREE --mod NAME --desktop NAME --targets-re RE [--allow PATH ...]

A desktop Mod's layer may act only in its own sessions (mods-principles rule 9). The build
(scripts/mods/desktop/container.sh) refuses a layer when:

- an autostart entry outside the Mod's own config dir (/usr/share/luma/mods/NAME/xdg, read only by its
  sessions through the session wrapper) is not limited to the Mod's desktop names (OnlyShowIn=);
- a user unit whose [Install] names a target other than the Mod's session targets is not bound to the
  Mod's session: wanted by one of its targets, PartOf=/BindsTo=/Requisite= one, or
  ConditionEnvironment=XDG_CURRENT_DESKTOP=/XDG_SESSION_DESKTOP= one of its desktop names;
- a session D-Bus service makes a name a base session uses activatable: org.freedesktop.Notifications,
  org.freedesktop.secrets, org.gnome.*, org.projectluma.* (org.project_luma.*), or a portal backend
  (org.freedesktop.impl.portal.*) whose .portal file has no UseIn=;
- it carries another shell's session file: every wayland-sessions/xsessions file must run SESSION_EXEC.

A desktop name the base's own sessions also run under (BASE_DESKTOPS: Prairie's session is gnome-session's
gnome.desktop, DesktopNames=GNOME; GDM's greeter runs as GNOME-Greeter:GNOME) limits nothing: an autostart
entry shown only in GNOME, or a unit conditioned on XDG_CURRENT_DESKTOP=GNOME, runs in Prairie too. A Mod
whose sessions carry only such names (the gnome Mod, DesktopNames=GNOME) keeps its autostart in its own config
dir.

--allow PATH (desktop-mod.conf SESSION_CHECK_ALLOW, each with its reason beside it) accepts one path; an
allowance that matches nothing is printed, so stale ones are seen.
"""
from __future__ import annotations

import argparse
import configparser
import re
import sys
from pathlib import Path

# The desktop names of the base's own sessions (Prairie, the greeter), casefolded.
BASE_DESKTOPS = frozenset({"gnome", "gnome-greeter"})
FORBIDDEN_NAMES = ("org.freedesktop.Notifications", "org.freedesktop.secrets")
FORBIDDEN_PREFIXES = ("org.gnome.", "org.projectluma.", "org.project_luma.")
PORTAL_PREFIX = "org.freedesktop.impl.portal."
SESSION_DIRS = ("usr/share/wayland-sessions", "usr/share/xsessions")
UNIT_SUFFIXES = (".service", ".socket", ".timer", ".path")


def entries(path: Path) -> dict[str, dict[str, list[str]]]:
    """An INI-style file's sections, each key with every value it has (units repeat keys)."""
    found: dict[str, dict[str, list[str]]] = {}
    section = None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = found.setdefault(line[1:-1], {})
        elif section is not None and "=" in line:
            key, _sep, value = line.partition("=")
            section.setdefault(key.strip(), []).append(value.strip())
    return found


def words(values: list[str], separator: str) -> list[str]:
    return [item for value in values for item in re.split(separator, value) if item]


def desktop_names(tree: Path, desktop: str) -> set[str]:
    """The names only the Mod's sessions run under: its desktop and session files' DesktopNames= but the base's."""
    names = {desktop.casefold()}
    for directory in SESSION_DIRS:
        for path in sorted((tree / directory).glob("*.desktop")):
            names |= {name.casefold() for name in words(entries(path).get("Desktop Entry", {})
                                                         .get("DesktopNames", []), ";")}
    return names - BASE_DESKTOPS


def check(tree: Path, mod: str, desktop: str, targets_re: str, session_exec: str) -> list[str]:
    problems: list[str] = []
    names = desktop_names(tree, desktop)
    own_xdg = tree / "usr/share/luma/mods" / mod / "xdg"
    own_target = re.compile(rf"^(?:{targets_re})$")

    for path in sorted(tree.rglob("autostart/*.desktop")):
        if own_xdg in path.parents:
            continue
        entry = entries(path).get("Desktop Entry", {})
        if entry.get("Hidden", [""])[-1].casefold() == "true":
            continue
        shown = {name.casefold() for name in words(entry.get("OnlyShowIn", []), ";")}
        if not shown or shown - names:
            problems.append(f"/{path.relative_to(tree)}: autostart not limited to {mod}'s desktops (OnlyShowIn=)")

    user = tree / "usr/lib/systemd/user"
    wanted = {link.name for link in user.glob("*.wants/*") if own_target.match(link.parent.name.removesuffix(".wants"))} \
        if user.is_dir() else set()
    for path in sorted(user.glob("*")) if user.is_dir() else ():
        if not path.name.endswith(UNIT_SUFFIXES) or path.is_dir():
            continue
        unit = entries(path)
        targets = words(sum((unit.get("Install", {}).get(key, []) for key in ("WantedBy", "RequiredBy", "UpheldBy")), []),
                        r"\s+")
        if all(own_target.match(target) for target in targets):
            continue
        section = unit.get("Unit", {})
        bound = path.name in wanted or any(
            re.sub(r"@[^.]*\.", "@.", link) == path.name for link in wanted) or any(
            own_target.match(target) for key in ("PartOf", "BindsTo", "Requisite")
            for target in words(section.get(key, []), r"\s+"))
        conditioned = any(re.fullmatch(r"!?(XDG_CURRENT_DESKTOP|XDG_SESSION_DESKTOP)=(.+)", value)
                          and value.split("=", 1)[1].casefold() in names and not value.startswith("!")
                          for value in section.get("ConditionEnvironment", []))
        if not bound and not conditioned:
            problems.append(f"/{path.relative_to(tree)}: user unit installed for {' '.join(targets)}, "
                            f"not bound to {mod}'s session")

    portals = {}
    for path in sorted((tree / "usr/share/xdg-desktop-portal/portals").glob("*.portal")):
        portal = entries(path).get("portal", {})
        for bus in portal.get("DBusName", []):
            portals[bus] = bool(words(portal.get("UseIn", []), ";"))
    for path in sorted((tree / "usr/share/dbus-1/services").glob("*.service")):
        for name in entries(path).get("D-BUS Service", {}).get("Name", []):
            if name in FORBIDDEN_NAMES or name.startswith(FORBIDDEN_PREFIXES):
                problems.append(f"/{path.relative_to(tree)}: makes {name} activatable in every session")
            elif name.startswith(PORTAL_PREFIX) and not portals.get(name, False):
                problems.append(f"/{path.relative_to(tree)}: portal backend {name} without UseIn=")

    for directory in SESSION_DIRS:
        for path in sorted((tree / directory).glob("*.desktop")):
            run = " ".join(entries(path).get("Desktop Entry", {}).get("Exec", []))
            if session_exec not in run:
                problems.append(f"/{path.relative_to(tree)}: a session file that does not run {session_exec}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tree", type=Path)
    parser.add_argument("--mod", required=True)
    parser.add_argument("--desktop", required=True)
    parser.add_argument("--targets-re", required=True)
    parser.add_argument("--session-exec", required=True)
    parser.add_argument("--allow", action="append", default=[])
    args = parser.parse_args(argv)
    problems = check(args.tree, args.mod, args.desktop, args.targets_re, args.session_exec)
    allowed = set(args.allow)
    refused = [problem for problem in problems if problem.split(":", 1)[0] not in allowed]
    for path in sorted(allowed - {problem.split(":", 1)[0] for problem in problems}):
        print(f"session scope: allowance {path} matches nothing")
    for problem in problems:
        print(("session scope: allowed " if problem not in refused else "session scope: ") + problem)
    if refused:
        print(f"REFUSED: {len(refused)} path(s) of {args.mod} would act outside its sessions")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
