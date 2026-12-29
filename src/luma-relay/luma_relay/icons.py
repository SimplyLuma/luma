"""A Windows program's own icon and window name, for the Dock and Applications."""
from __future__ import annotations

import os
from pathlib import Path

from . import identify
from .config import cache_home, data_home

GENERIC = "application-x-executable"
SIZES = (512, 256, 128, 96, 64, 48, 32, 24, 16)


def icon_name(app_id: str) -> str:
    return f"org.projectluma.Relay.Windows.{app_id}"


def window_class(executable: str) -> str:
    """What Wine calls the program's windows: the file's name."""
    return executable.replace("\\", "/").rsplit("/", 1)[-1].lower()


def behind(root: Path, executable: str, installer: Path) -> Path:
    """The file on this computer behind the program's Windows path."""
    if executable.lower().startswith("c:\\"):
        return root / "prefix/drive_c" / Path(*executable[3:].split("\\"))
    return installer


def save(app_id: str, program: Path) -> str:
    """Take the icon out of the program; the name to use for it."""
    found = identify.icon(program)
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
    found = identify.icon(program)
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
