"""The Windows environment that comes with the system, for the Wine that comes with it.

Made while an image is put together (image/luma-desktop/scripts/configure-system.sh),
when Wine is installed. A person's first program then starts from a copy of it
instead of waiting for Wine to compute its registry. On ARM luma-wine brings one;
what it lacks is added here.
"""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import base
from .errors import RelayError
from .prefix import PERSON, person_name


NOBODY = 65534


def _state() -> list[tuple[str, int, int, int]]:
    """What the system's Wine is made of; making an environment must leave it as it is."""
    found = []
    for place in (base._wine_tree(), base.WINE_DATA):
        for path in sorted(place.rglob("*")) if place else ():
            status = path.lstat()
            found.append((str(path), status.st_ino, status.st_size, status.st_mtime_ns))
    return found


def _wine_beside(inf: Path, folder: Path) -> Path:
    """The system's Wine with this inf in place of its own.

    Wine looks for its data relative to where its loader really is, so that
    one file is a copy and everything else a link.
    """
    tree = base._wine_tree()
    share = folder / "share/wine"
    share.mkdir(parents=True)
    for item in base.WINE_DATA.iterdir():
        if item.name != "wine.inf":
            (share / item.name).symlink_to(item)
    (share / "wine.inf").symlink_to(inf)
    libraries = folder / tree.relative_to("/usr")
    libraries.mkdir(parents=True)
    for item in tree.iterdir():
        if item.name != "x86_64-unix":
            (libraries / item.name).symlink_to(item)
    unix = libraries / "x86_64-unix"
    unix.mkdir()
    for item in (tree / "x86_64-unix").iterdir():
        if item.name in ("ntdll.so", "wine", "wine-preloader"):
            shutil.copy2(item, unix / item.name)
        else:
            (unix / item.name).symlink_to(item)
    return unix / "wine"


def _add_short_inf(destination: Path) -> bool:
    """Beside luma-wine's environment: its first program would otherwise read all of Wine to write this."""
    if not base.available() or not (destination / "system.reg").is_file():
        return False
    fresh = destination / (base.SHORT_INF + ".new")
    base._short_inf(fresh, base.version(), base._registered())
    fresh.chmod(0o644)
    os.replace(fresh, destination / base.SHORT_INF)
    return True


def make(destination: Path | None = None) -> bool:
    """Make it anew where the system keeps it; False when there is nothing to do here."""
    destination = destination or base.SHIPPED
    if platform.machine() == "aarch64":
        return _add_short_inf(destination)
    if platform.machine() != "x86_64" or not base.available():
        return False
    stamp, before = base.version(), _state()
    with tempfile.TemporaryDirectory(prefix="luma-relay-", dir="/var/tmp" if Path("/var/tmp").is_dir() else None) as name:
        work = Path(name)
        prefix, home = work / "prefix", work / "home"
        windows = prefix / "drive_c/windows"
        home.mkdir()
        copied = base._registered()
        base._short_inf(work / "wine.inf", stamp, copied)
        for folder, own in base._system_folders(work, make=True):
            base._link_all(own, folder, leave=copied)
        wine = _wine_beside(work / "wine.inf", work / "wine")
        # Not as root: Wine deletes and writes through links, and these lead to its own files in the system.
        nobody: dict[str, Any] = {}
        if os.getuid() == 0:
            for path in (work, *work.rglob("*")):
                os.chown(path, NOBODY, NOBODY, follow_symlinks=False)
            nobody = {"user": NOBODY, "group": NOBODY, "extra_groups": []}
        result = subprocess.run(
            ["/bin/sh", "-c", '"$0" cmd.exe /c exit; status=$?; /usr/bin/wineserver -w; exit $status', str(wine)],
            env={"HOME": str(home), "USER": person_name(), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                 "WINEPREFIX": str(prefix), "WINEARCH": "win64", "WINEDEBUG": "-all",
                 "WINEDLLOVERRIDES": "winemenubuilder.exe=d", "XDG_RUNTIME_DIR": str(home)},
            check=False, capture_output=True, text=True, timeout=600, **nobody)
        if _state() != before:
            raise RelayError("Wine changed its own files in the system. This image can't be used.")
        if result.returncode or not (prefix / "system.reg").is_file():
            raise RelayError(f"The Windows environment could not be made. {result.stderr[-400:]}".strip())
        for folder, own in base._system_folders(work):
            base._link_unchanged(own, folder)
            base._link_all(own, folder)
        base.link_copies(windows)
        # Links into this home folder become plain ones; each person's own are made later.
        for path in (prefix / "drive_c/users").rglob("*"):
            if path.is_symlink():
                path.unlink()
                path.mkdir()
        shutil.rmtree(prefix / "dosdevices")
        for path in prefix.glob("*.reg"):
            if name in path.read_text(encoding="utf-8", errors="surrogateescape"):
                raise RelayError(f"{path.name} names the folder it was made in.")
        (prefix / PERSON).write_text(person_name() + "\n", encoding="utf-8")
        (prefix / base.MADE_FOR).write_text(stamp + "\n", encoding="utf-8")
        shutil.copyfile(work / "wine.inf", prefix / base.SHORT_INF)
        for path in (prefix, *prefix.rglob("*")):
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() else 0o644)
        # Beside it first: whoever starts a program meanwhile sees one or the other.
        fresh = destination.with_name(destination.name + ".new")
        shutil.rmtree(fresh, ignore_errors=True)
        fresh.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(prefix, fresh, symlinks=True)
        shutil.rmtree(destination, ignore_errors=True)
        os.replace(fresh, destination)
    return True
