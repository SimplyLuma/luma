#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""engine-manifest.py MOD --tree DIR --image RAW --config DIR [--base DIR] [--out FILE]

The Mods engine's record of a desktop Mod (src/luma-mods/luma_mods/builtin_engine.py): written by the
desktop Mod build (scripts/mods/desktop/container.sh) beside MOD.raw, and delivered with it to
/var/lib/luma/mods/available/MOD.{raw,json}, where the engine and the Mods app find it.

DIR is the layer's tree (the build's tree, or the image mounted read-only); RAW the packed image, bound
by its sha256. The config dir's manifest.json gives the Mod's identity ("id", "title", "summary") and the
layer guard's declarations ("special_modes", "capabilities"). Everything else is read from the tree: the
file list (path, type, mode, owner, sha256, and the package build that ships it, --owners: rpm's
"PATH<TAB>NEVRA" lines), the systemd units, the D-Bus services, and the session files with their
DesktopNames, which tell the engine which sign-in sessions are the Mod's. --base is build.sh's base dir: its
os-release and commit say which OS build the layer was made for ("built_for"); the engine holds a layer
built for another one.
"""
from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import platform
import stat
import sys
from pathlib import Path

SCHEMA = "org.projectluma.builtin-mod-manifest/v1"
DELIVERED = "/var/lib/luma/mods/available"
SESSION_DIRS = ("/usr/share/wayland-sessions", "/usr/share/xsessions")


PRESENTATIONS = ("desktop", "tablet", "mobile")
#: dconf paths a Mod's session may never scope: Prairie's own shell and Luma's settings (design rule 9).
UNSCOPABLE = ("/org/gnome/shell/", "/org/project-luma/")


def owners(path: Path | None) -> dict[str, str]:
    """rpm's file list of the Mod's packages: path -> the package builds (NEVRA) that ship it."""
    found: dict[str, set[str]] = {}
    if path is None:
        return {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, nevra = line.partition("\t")
        if sep and name.startswith("/") and nevra:
            found.setdefault(name, set()).add(nevra)
    return {name: " ".join(sorted(nevras)) for name, nevras in found.items()}


def files(tree: Path, owned: dict[str, str] | None = None) -> list[dict]:
    """Each path with its type, mode and owner; a file's sha256, a link's target; the package build that
    ships it, when one does. Two Mods may ship the same path only as the same file of the same build
    (the engine's plan check, builtin_engine.layer_conflicts)."""
    entries, owned = [], owned or {}
    for path in sorted(tree.rglob("*")):
        info = path.lstat()
        name = "/" + str(path.relative_to(tree))
        entry = {"path": name, "mode": f"{stat.S_IMODE(info.st_mode):04o}", "uid": info.st_uid, "gid": info.st_gid}
        if stat.S_ISLNK(info.st_mode):
            entry.update(type="symlink", target=os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            entry.update(type="directory")
        else:
            entry.update(type="file", sha256=sha256(path))
        if name in owned and entry["type"] != "directory":
            entry["package"] = owned[name]
        entries.append(entry)
    return entries


def scoped_settings(declared: dict, config: Path) -> list[str]:
    """manifest.json "session_scoped_settings": the dconf paths ("/sm/puri/phosh/", a directory, or one
    key) the Mod's shell may change in its own sessions. The session wrapper saves Prairie's values of
    them when the Mod's session starts and puts them back when it ends (luma_mods/session_scope.py).
    Prairie's own shell and Luma's settings are never scoped."""
    value = declared.get("session_scoped_settings", [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise SystemExit(f"{config}/manifest.json: session_scoped_settings is a list of dconf paths")
    for item in value:
        parts = item.strip("/").split("/")
        if not item.startswith("/") or "//" in item or len(parts) < 2 \
                or any(not part or not all(c.isalnum() or c in "-_." for c in part) for part in parts):
            raise SystemExit(f"{config}/manifest.json: session_scoped_settings: {item!r} is not a dconf path "
                             "below a vendor (\"/sm/puri/phosh/\")")
        directory = item if item.endswith("/") else item + "/"
        if any(directory.startswith(path) or path.startswith(directory) for path in UNSCOPABLE):
            raise SystemExit(f"{config}/manifest.json: session_scoped_settings: {item} holds Prairie's or "
                             "Luma's own settings, which no Mod may scope")
    return sorted(set(value))


def sessions(tree: Path) -> tuple[list[str], list[str]]:
    found, names = [], []
    for directory in SESSION_DIRS:
        for path in sorted((tree / directory.lstrip("/")).glob("*.desktop")):
            entry = configparser.ConfigParser(interpolation=None, strict=False)
            entry.optionxform = str
            entry.read_string(path.read_text(encoding="utf-8"))
            section = entry["Desktop Entry"] if entry.has_section("Desktop Entry") else {}
            found.append(f"{directory}/{path.name}")
            names += [name for name in section.get("DesktopNames", "").split(";") if name]
    return found, sorted(set(names))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def built_for(base: Path | None) -> dict:
    if base is None:
        return {}
    release = {}
    for line in (base / "os-release").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            release[key.strip()] = value.strip().strip('"')
    commit = (base / "commit").read_text(encoding="utf-8").split()
    return {"commit": commit[0] if commit else "", "image_version": release.get("IMAGE_VERSION", ""),
            "sysext_level": release.get("SYSEXT_LEVEL", "")}


def manifest(mod: str, tree: Path, image: Path, config: Path, base: Path | None = None,
             presentations: list[str] | None = None, owned: dict[str, str] | None = None) -> dict:
    declared = json.loads((config / "manifest.json").read_text(encoding="utf-8"))
    for key in ("id", "title", "summary"):
        if not isinstance(declared.get(key), str) or not declared[key]:
            raise SystemExit(f"{config}/manifest.json: \"{key}\" is missing")
    listing = files(tree, owned)
    presentations = presentations or ["desktop", "tablet"]
    if any(item not in PRESENTATIONS for item in presentations) or len(set(presentations)) != len(presentations):
        raise SystemExit(f"{mod}: presentations must name some of {', '.join(PRESENTATIONS)}, each once")
    units = [entry["path"] for entry in listing if entry["type"] != "directory"
             and entry["path"].startswith(("/usr/lib/systemd/system/", "/usr/lib/systemd/user/"))]
    dbus_names = sorted({Path(entry["path"]).stem for entry in listing
                         if entry["path"].startswith("/usr/share/dbus-1/") and entry["path"].endswith(".service")})
    session_files, desktop_names = sessions(tree)
    if not session_files:
        raise SystemExit(f"{mod}: the layer has no session file")
    return {
        "schema": SCHEMA, "id": declared["id"], "name": mod, "kind": "desktop",
        "title": declared["title"], "summary": declared["summary"],
        "architecture": platform.machine(), "default_enabled": False,
        "layers": {"sysext": {"path": f"{DELIVERED}/{mod}.raw", "enable": f"/etc/extensions/{mod}.raw",
                              "sha256": sha256(image), "size": image.stat().st_size, "files": listing}},
        "units": sorted(units), "dbus_names": dbus_names,
        "desktop": {"sessions": session_files, "desktop_names": desktop_names},
        # A desktop's settings are the person's: kept when it is turned off, never deleted by the engine.
        "user_data": [], "user_launchers": [], "state_directories": [], "data": [], "shared_with_base": [],
        "special_modes": declared.get("special_modes", {}), "capabilities": declared.get("capabilities", {}),
        "presentations": presentations, "session_scoped_settings": scoped_settings(declared, config),
        **({"built_for": built_for(base)} if base is not None else {}),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mod")
    parser.add_argument("--tree", type=Path, required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--base", type=Path, help="build.sh's base dir (os-release, commit)")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--presentations", default="desktop tablet",
                        help="desktop-mod.conf PRESENTATIONS, space-separated")
    parser.add_argument("--owners", type=Path, help="rpm's PATH<TAB>NEVRA list of the Mod's packages")
    args = parser.parse_args(argv)
    if not args.mod or set(args.mod) - set("abcdefghijklmnopqrstuvwxyz0123456789-") or args.mod.startswith("-"):
        parser.error("bad Mod name")
    text = json.dumps(manifest(args.mod, args.tree, args.image, args.config, args.base,
                               args.presentations.split(), owners(args.owners)), indent=1, sort_keys=True) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
