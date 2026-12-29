""".NET for the programs that are written in it.

Wine's own implementation (Wine Mono) is part of the image, on x86 and on ARM.
Nothing is downloaded: without it a program that needs it says so.
"""
from __future__ import annotations

import struct
from pathlib import Path

from . import inside

SHIPPED = Path("/usr/share/wine/mono")


def is_dotnet(path: Path | inside.File) -> bool:
    """Is the program itself .NET code (a CLR header in its PE data directory)?"""
    try:
        with path.open("rb") as stream:
            head = stream.read(4096)
        start = struct.unpack_from("<I", head, 0x3C)[0]
        if head[:2] != b"MZ" or head[start:start + 4] != b"PE\0\0":
            return False
        magic = struct.unpack_from("<H", head, start + 24)[0]
        directories = start + 24 + (96 if magic == 0x10B else 112)
        return struct.unpack_from("<I", head, directories + 14 * 8)[0] != 0
    except (OSError, struct.error):
        return False


def installed(prefix: Path) -> bool:
    """In the image, where Wine looks for it, or in the environment."""
    if any(SHIPPED.glob("wine-mono-*")):
        return True
    try:
        inside.enter(prefix, "drive_c/windows/mono/mono-2.0").close()
    except OSError:
        return False
    return True
