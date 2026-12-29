#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Make the prepared Windows environment that luma-relay copies for a program.

    make-template.py BUILDROOT TEMPLATE WINE_LIBRARIES

wineboot needs 10 to 30 seconds and leaves about 800 MB of copies of Wine's own
libraries. It runs once here, at build time; each copied library becomes a link
to the installed one, so an environment is a few MB and follows Wine's updates.
Valve's Proton prepares its environments the same way.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

# Installers write their own copy of these over the existing file. A link would
# lead them into /usr, which nobody can write: they stay files.
COPIED = (
    "atl1*.dll", "concrt1*.dll", "d3dcompiler_*.dll", "d3dcsx_*.dll", "d3dx*.dll",
    "gdiplus.dll", "mfc*.dll", "msvcp1*.dll", "msvcp7*.dll", "msvcp9*.dll",
    "msvcp_win.dll", "msvcr1*.dll", "msvcr7*.dll", "msvcr8*.dll", "msvcr9*.dll",
    "openal32.dll", "openvr_api.dll", "ucrtbase.dll", "vcamp1*.dll",
    "vccorlib1*.dll", "vcomp*.dll", "vcruntime1*.dll", "wrap_oal.dll",
    "x3daudio*.dll", "xapofx*.dll", "xaudio2_*.dll", "xactengine*.dll", "xinput*.dll",
)
# The first line of defence against a window nobody can explain: a program that
# crashes is reported by Luma Relay.
SETTINGS = (
    (r"HKCU\Software\Wine\WineDbg", "ShowCrashDialog", "REG_DWORD", "0"),
)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def link_builtins(windows: Path, libraries: Path, installed: Path) -> tuple[int, int]:
    """Replace each copy of a Wine library below `windows` by a link."""
    known: dict[str, list[tuple[str, Path]]] = {}
    for folder in ("aarch64-windows", "i386-windows"):
        for source in (libraries / folder).iterdir():
            known.setdefault(source.name.lower(), []).append((folder, source))
    linked = kept = 0
    for path in sorted(windows.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        name = path.name.lower()
        if name not in known or any(fnmatch.fnmatch(name, item) for item in COPIED):
            continue
        for folder, source in known[name]:
            if source.stat().st_size == path.stat().st_size and digest(source) == digest(path):
                path.unlink()
                path.symlink_to(installed / folder / source.name)
                linked += 1
                break
        else:
            kept += 1
    return linked, kept


def main() -> int:
    buildroot, template, installed = (Path(item) for item in sys.argv[1:4])
    work = Path(os.environ.get("TMPDIR", "/var/tmp")) / f"luma-template-{os.getpid()}"
    prefix, home = work / "prefix", work / "home"
    home.mkdir(parents=True)
    environment = {
        "HOME": str(home), "WINEPREFIX": str(prefix), "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8", "WINEDEBUG": "-all", "WINEARCH": "win64",
        # No menu entries, and no question about .NET or the web part (appwiz.cpl
        # asks it): both are added when a program needs them.
        "WINEDLLOVERRIDES": "winemenubuilder.exe=d;appwiz.cpl=d",
        "XDG_RUNTIME_DIR": str(home),
    }
    wine = buildroot / "usr/bin/wine"
    server = buildroot / "usr/bin/wineserver"

    def run(*command: str) -> None:
        subprocess.run(command, env=environment, check=True, timeout=900)

    try:
        # The translator belongs to its own package: put it beside Wine for this run.
        borrowed = []
        for folder in ("aarch64-windows", "aarch64-unix"):
            for source in (installed / folder).glob("*fex.*"):
                target = buildroot / installed.relative_to("/") / folder / source.name
                if not target.exists():
                    shutil.copy2(source, target)
                    borrowed.append(target)
        run(str(wine), "wineboot", "--init")
        for key, name, kind, value in SETTINGS:
            run(str(wine), "reg", "add", key, "/v", name, "/t", kind, "/d", value, "/f")
        run(str(server), "-w")
        for path in borrowed:
            path.unlink()

        for name in ("system.reg", "user.reg", "userdef.reg"):
            if not (prefix / name).stat().st_size:
                raise SystemExit(f"error: wineboot left no {name}")
        for name in ("system32", "syswow64"):
            if not (prefix / "drive_c/windows" / name / "ntdll.dll").exists():
                raise SystemExit(f"error: wineboot left no {name}/ntdll.dll")
        users = [p.name for p in (prefix / "drive_c/users").iterdir() if p.name != "Public"]
        if len(users) != 1:
            raise SystemExit(f"error: one person expected in the environment, found {users}")
        person = prefix / "drive_c/users" / users[0]
        # Links into the builder's home folder become plain folders; luma-relay
        # links them to the person's own.
        for path in person.rglob("*"):
            if path.is_symlink():
                path.unlink()
                path.mkdir()

        linked, kept = link_builtins(
            prefix / "drive_c/windows", buildroot / installed.relative_to("/"), installed)
        shutil.rmtree(prefix / "dosdevices")
        # wineboot would compare this with the date of wine.inf, which is the
        # same for every image; luma-relay updates environments by version.
        (prefix / ".update-timestamp").write_text("disable\n")
        (prefix / ".luma-person").write_text(users[0] + "\n")

        target = buildroot / template.relative_to("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(prefix, target, symlinks=True)
        for path in target.rglob("*"):
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() else 0o644)
        target.chmod(0o755)
        size = sum(p.lstat().st_size for p in target.rglob("*") if not p.is_symlink())
        print(f"environment: {linked} links, {kept} own copies differ, {size / 1e6:.1f} MB")
        if linked < 1000 or size > 200e6:
            raise SystemExit("error: the environment holds copies where links were expected")
    finally:
        subprocess.run([str(server), "-k"], env=environment, check=False)
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
