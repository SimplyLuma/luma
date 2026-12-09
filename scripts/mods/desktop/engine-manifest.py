#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""engine-manifest.py MOD --tree DIR --image RAW --config DIR [--base DIR] [--out FILE]

The Mods engine's record of a desktop Mod (src/luma-mods/luma_mods/builtin_engine.py): written by the
desktop Mod build (scripts/mods/desktop/container.sh) beside MOD.raw, and delivered with it to
/var/lib/luma/mods/available/MOD.{raw,json}, where the engine and the Mods app find it.

DIR is the layer's tree (the build's tree, or the image mounted read-only); RAW the packed image, bound
by its sha256. The config dir's manifest.json gives the Mod's identity ("id", "title", "summary") and the
layer guard's declarations ("special_modes", "capabilities"). Everything else is read from the tree: the
file list (path, type, mode), the systemd units, the D-Bus services, and the session files with their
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


def files(tree: Path) -> list[dict]:
    entries = []
    for path in sorted(tree.rglob("*")):
        info = path.lstat()
        entry = {"path": "/" + str(path.relative_to(tree)), "mode": f"{stat.S_IMODE(info.st_mode):04o}"}
        if stat.S_ISLNK(info.st_mode):
            entry.update(type="symlink", target=os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            entry.update(type="directory")
        else:
            entry.update(type="file")
        entries.append(entry)
    return entries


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


def manifest(mod: str, tree: Path, image: Path, config: Path, base: Path | None = None) -> dict:
    declared = json.loads((config / "manifest.json").read_text(encoding="utf-8"))
    for key in ("id", "title", "summary"):
        if not isinstance(declared.get(key), str) or not declared[key]:
            raise SystemExit(f"{config}/manifest.json: \"{key}\" is missing")
    listing = files(tree)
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
    args = parser.parse_args(argv)
    if not args.mod or set(args.mod) - set("abcdefghijklmnopqrstuvwxyz0123456789-") or args.mod.startswith("-"):
        parser.error("bad Mod name")
    text = json.dumps(manifest(args.mod, args.tree, args.image, args.config, args.base), indent=1, sort_keys=True) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
