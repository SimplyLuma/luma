"""Read the Start menu an installer filled: which programs it brought, and their names."""
from __future__ import annotations

import re
import struct
from pathlib import Path, PurePosixPath
from typing import Any

from . import inside

LINK_MAGIC = b"L\0\0\0\x01\x14\x02\0\0\0\0\0\xc0\0\0\0\0\0\0F"
NOT_THE_PROGRAM = re.compile(
    r"\b(uninstall|uninst|unins\d*|remove|readme|read me|help|manual|documentation|release notes|"
    r"license|website|web site|home ?page|support|reset|repair|modify|changelog|what'?s new)\b", re.I)


def read_link(path: Path | inside.File) -> dict[str, str] | None:
    """Target, arguments and icon of a Windows shortcut (MS-SHLLINK), or None."""
    try:
        with path.open("rb") as stream:
            data = stream.read(65536)
        if data[:20] != LINK_MAGIC:
            return None
        flags = struct.unpack_from("<I", data, 20)[0]
        offset = 76
        if flags & 0x1:
            offset += 2 + struct.unpack_from("<H", data, offset)[0]
        target = ""
        if flags & 0x2:
            size, header, info_flags, _volume, local, _network, suffix = struct.unpack_from("<7I", data, offset)
            if info_flags & 0x1:
                if header >= 0x24:
                    wide = struct.unpack_from("<I", data, offset + 0x1C)[0]
                    end = offset + wide
                    while data[end:end + 2] not in (b"\0\0", b""):
                        end += 2
                    target = data[offset + wide:end].decode("utf-16-le")
                else:
                    start = offset + local
                    target = data[start:data.index(b"\0", start)].decode("cp1252")
                    start = offset + suffix
                    target += data[start:data.index(b"\0", start)].decode("cp1252")
            offset += size
        texts = {}
        for bit, name in ((0x4, "comment"), (0x8, "relative"), (0x10, "folder"), (0x20, "arguments"), (0x40, "icon")):
            if flags & bit:
                count = struct.unpack_from("<H", data, offset)[0]
                width = 2 if flags & 0x80 else 1
                raw = data[offset + 2:offset + 2 + count * width]
                # Wine counts the closing zero as part of the text.
                texts[name] = raw.decode("utf-16-le" if width == 2 else "cp1252").split("\0", 1)[0]
                offset += 2 + count * width
        # An environment-variable target (%ProgramFiles%\\...) replaces the plain one.
        return {"target": target, **texts}
    except (OSError, ValueError, struct.error, UnicodeDecodeError):
        return None


def split_arguments(line: str) -> list[str]:
    """The arguments of a shortcut, split where Windows splits them."""
    return [part.replace('"', "") for part in re.findall(r'(?:[^\s"]|"[^"]*"?)+', line.split("\0", 1)[0])]


def place(prefix: Path, windows: str) -> PurePosixPath | None:
    """Where C:\\... is below ``prefix``; Windows does not care about upper and lower case."""
    if not windows.lower().startswith("c:\\") or not inside.one_line(windows):
        return None
    found = PurePosixPath("drive_c")
    parts = windows[3:].split("\\")
    if any(not part or part in {".", ".."} or "/" in part for part in parts):
        return None
    try:
        for part in parts:
            with inside.enter(prefix, found) as folder:
                if not folder.mode(part):
                    part = next(name for name in folder.names() if name.lower() == part.lower())
            found /= part
    except (OSError, StopIteration):
        return None
    return found


def host_path(prefix: Path, windows: str) -> Path | None:
    """The file behind C:\\..., for its name and place; to read it use ``inside``."""
    found = place(prefix, windows)
    return prefix / found if found else None


def people(prefix: Path) -> list[str]:
    try:
        with inside.enter(prefix, "drive_c/users") as folder:
            return sorted(folder.names())
    except OSError:
        return []


def start_menu_programs(prefix: Path) -> list[dict[str, Any]]:
    """Programs with a Start menu or desktop entry, the likeliest first."""
    menus = ["drive_c/ProgramData/Microsoft/Windows/Start Menu"]
    menus += [f"drive_c/users/{name}/AppData/Roaming/Microsoft/Windows/Start Menu" for name in people(prefix)]
    menus.append("drive_c/users/Public/Desktop")
    found: dict[str, dict[str, Any]] = {}
    for menu in menus:
        for path in sorted(inside.files(prefix, menu, ".lnk"), key=lambda item: (len(item.parts), item.name.lower())):
            if NOT_THE_PROGRAM.search(path.stem):
                continue
            link = read_link(inside.File(prefix, path))
            if link is None or not link["target"].lower().endswith(".exe"):
                continue
            program = host_path(prefix, link["target"])
            if program is None or NOT_THE_PROGRAM.search(program.stem):
                continue
            key = link["target"].lower() + "\0" + link.get("arguments", "")
            found.setdefault(key, {
                "name": path.stem,
                "executable": link["target"],
                "arguments": link.get("arguments", ""),
            })
    return list(found.values())
