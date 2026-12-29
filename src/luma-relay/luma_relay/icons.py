"""A Windows program's own icon and window name, for the Dock and Applications."""
from __future__ import annotations

import os
from pathlib import Path

from . import identify
from .config import data_home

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
    except OSError:
        return GENERIC
    return icon_name(app_id)


def remove(app_id: str) -> None:
    for size in SIZES:
        (data_home() / "icons/hicolor" / f"{size}x{size}" / "apps" / f"{icon_name(app_id)}.png").unlink(missing_ok=True)
