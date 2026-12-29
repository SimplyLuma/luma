""".NET for the programs that are written in it.

Wine brings its own implementation (Wine Mono) as a separate file of about
50 MB. Most programs never need it, so it is fetched once per person when the
first one does, checked, and shared by all of them.
"""
from __future__ import annotations

import hashlib
import os
import struct
import tempfile
import urllib.request
from pathlib import Path

from .config import cache_home
from .errors import RelayError

VERSION = "11.3.0"
NAME = f"wine-mono-{VERSION}-x86.msi"
URL = f"https://dl.winehq.org/wine/wine-mono/{VERSION}/{NAME}"
#: From dlls/appwiz.cpl/addons.c of the Wine this belongs to.
SHA256 = "df2dfc1665c2511882e7cabd56eafd0c0a3d94e5a7e86f969277f6c189d418d3"
LIMIT = 256 * 1024 * 1024


def is_dotnet(path: Path) -> bool:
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


def shared_folder() -> Path:
    """Downloads of Wine's extra parts, one folder for every program."""
    return cache_home() / "luma-relay" / "wine"


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch() -> Path:
    target = shared_folder() / NAME
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_file() and _digest(target) == SHA256:
        return target
    descriptor, name = tempfile.mkstemp(prefix=".partial-", dir=target.parent)
    partial = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output, urllib.request.urlopen(URL, timeout=20) as answer:
            while block := answer.read(1024 * 1024):
                output.write(block)
                if output.tell() > LIMIT:
                    raise OSError("unexpected size")
        if _digest(partial) != SHA256:
            raise OSError("checksum mismatch")
        os.replace(partial, target)
        return target
    except OSError as error:
        raise RelayError(
            "This program needs .NET, which is downloaded once. Connect to the internet and open it again.",
            "dotnet-offline",
        ) from error
    finally:
        partial.unlink(missing_ok=True)


def installed(prefix: Path) -> bool:
    """In the environment, or in the image, where Wine looks for it too."""
    return (prefix / "drive_c/windows/mono/mono-2.0").is_dir() or any(
        Path("/usr/share/wine/mono").glob("wine-mono-*"))
