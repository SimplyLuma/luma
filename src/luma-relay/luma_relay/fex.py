"""The translator for programs made for x86 processors, on ARM devices.

Wine for ARM runs natively and loads one of FEX's two libraries into the
process of a program that needs it, so only the program's own code is
translated. There is no second file system, no daemon and no binfmt rule.
"""
from __future__ import annotations

import platform
from pathlib import Path

from .wine_integration import wine_runtime_root

LIBRARIES = {"x86_64": "libarm64ecfex.dll", "x86": "libwow64fex.dll"}


def translated_processors(root: Path | None = None) -> list[str]:
    """The foreign processors whose programs this device can run."""
    if platform.machine().lower() not in {"aarch64", "arm64"}:
        return []
    root = root or wine_runtime_root()
    if root is None:
        return []
    folder = root / "aarch64-windows"
    return [name for name, library in LIBRARIES.items() if (folder / library).is_file()]


def available() -> bool:
    return len(translated_processors()) == len(LIBRARIES)
