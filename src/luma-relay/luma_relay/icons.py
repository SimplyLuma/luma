"""A Windows program's own icon and window name, for the Dock and Applications."""
from __future__ import annotations

import os
import re
import struct
from pathlib import Path

from . import identify, inside
from .config import cache_home, data_home

GENERIC = "application-x-executable"
LARGEST = 8 * 1024 * 1024
SIZES = (512, 256, 128, 96, 64, 48, 32, 24, 16)


def icon_name(app_id: str) -> str:
    return f"org.projectluma.Relay.Windows.{app_id}"


def window_class(executable: str) -> str:
    """What Wine calls the program's windows: the file's name."""
    return executable.replace("\\", "/").rsplit("/", 1)[-1].lower()


def behind(root: Path, executable: str, installer: Path | inside.File) -> Path | inside.File:
    """The file on this computer behind the program's Windows path."""
    from .shortcuts import place
    if executable.lower().startswith("c:\\"):
        found = place(root / "prefix", executable)
        return inside.File(root / "prefix", found) if found else installer
    return installer


def places(prefix: Path, named: str, program: Path | inside.File) -> list[Path | inside.File]:
    """Where a program's icon may be: what its shortcut names, itself, or an .ico it brought, called like it."""
    from .shortcuts import place
    shortcut = place(prefix, re.sub(r",-?\d+$", "", named)) if named else None
    beside: list[inside.File] = []
    if isinstance(program, inside.File):
        try:
            with inside.enter(prefix, program.relative.parent) as folder:
                beside = [inside.File(prefix, program.relative.parent / name) for name in sorted(folder.names())
                          if name.lower().endswith(".ico") and name[:-4].lower() in (
                              program.stem.lower(), program.stem.lower().rstrip("0123456789"))]
        except OSError:
            pass
    return [*([inside.File(prefix, shortcut)] if shortcut else []), program, *beside[:1]]


def _icon(program: Path | inside.File) -> tuple[int, bytes] | None:
    """The program's icon, unless it is a picture no icon is: the desktop will open it."""
    found = identify.icon(program)
    if found is None or len(found[1]) > LARGEST or found[1][12:16] != b"IHDR":
        return None
    width, height = struct.unpack_from(">II", found[1], 16)
    return found if 0 < width <= 1024 and 0 < height <= 1024 else None


def save(app_id: str, *programs: Path | inside.File) -> str:
    """Take the icon out of the first of these that has one; the name to use for it."""
    found = next((icon for icon in map(_icon, programs) if icon), None)
    if found is None:
        return GENERIC
    size, picture = found
    size = next((known for known in SIZES if known <= size), SIZES[-1])
    folder = data_home() / "icons/hicolor" / f"{size}x{size}" / "apps"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        temporary = folder / f".{icon_name(app_id)}.partial"
        temporary.write_bytes(picture)
        os.replace(temporary, folder / f"{icon_name(app_id)}.png")
        # Running programs look again only when the theme's own folder has a new time.
        os.utime(folder.parents[1])
    except OSError:
        return GENERIC
    return icon_name(app_id)


def preview(program: Path, digest: str) -> str:
    """The program's own icon as a picture, for the sheet before it is installed."""
    found = _icon(program)
    if found is None:
        return GENERIC
    folder = cache_home() / "luma-relay/icons"
    picture = folder / f"{digest[:32]}.png"
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        picture.write_bytes(found[1])
    except OSError:
        return GENERIC
    return str(picture)


def remove(app_id: str) -> None:
    for size in SIZES:
        (data_home() / "icons/hicolor" / f"{size}x{size}" / "apps" / f"{icon_name(app_id)}.png").unlink(missing_ok=True)
