"""A Windows program's own icon and window name, for the Dock and Applications."""
from __future__ import annotations

import os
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


def _icon(program: Path | inside.File) -> tuple[int, bytes] | None:
    """The program's icon, unless it is a picture no icon is: the desktop will open it."""
    found = identify.icon(program)
    if found is None or len(found[1]) > LARGEST or found[1][12:16] != b"IHDR":
        return None
    width, height = struct.unpack_from(">II", found[1], 16)
    return found if 0 < width <= 1024 and 0 < height <= 1024 else None


def save(app_id: str, program: Path | inside.File) -> str:
    """Take the icon out of the program; the name to use for it."""
    found = _icon(program)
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
