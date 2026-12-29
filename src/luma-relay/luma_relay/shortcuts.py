"""Read the Start menu an installer filled: which programs it brought, and their names."""
from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

LINK_MAGIC = b"L\0\0\0\x01\x14\x02\0\0\0\0\0\xc0\0\0\0\0\0\0F"
NOT_THE_PROGRAM = re.compile(
    r"\b(uninstall|uninst|unins\d*|remove|readme|read me|help|manual|documentation|release notes|"
    r"license|website|web site|home ?page|support|reset|repair|modify|changelog|what'?s new)\b", re.I)


def read_link(path: Path) -> dict[str, str] | None:
    """Target, arguments and icon of a Windows shortcut (MS-SHLLINK), or None."""
    try:
        data = path.read_bytes()[:65536]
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


def host_path(prefix: Path, windows: str) -> Path | None:
    """The file behind C:\\...; Windows does not care about upper and lower case."""
    if not windows.lower().startswith("c:\\"):
        return None
    path = prefix / "drive_c"
    for part in windows[3:].split("\\"):
        if not part or part in {".", ".."}:
            return None
        candidate = path / part
        if not candidate.exists():
            try:
                candidate = next(item for item in path.iterdir() if item.name.lower() == part.lower())
            except (OSError, StopIteration):
                return None
        path = candidate
    return path


def start_menu_programs(prefix: Path) -> list[dict[str, Any]]:
    """Programs with a Start menu or desktop entry, the likeliest first."""
    drive = prefix / "drive_c"
    menus = [drive / "ProgramData/Microsoft/Windows/Start Menu"]
    menus += sorted(drive.glob("users/*/AppData/Roaming/Microsoft/Windows/Start Menu"))
    menus.append(drive / "users/Public/Desktop")
    found: dict[str, dict[str, Any]] = {}
    for menu in menus:
        if not menu.is_dir():
            continue
        for path in sorted(menu.rglob("*"), key=lambda item: (len(item.parts), item.name.lower())):
            if path.suffix.lower() != ".lnk" or NOT_THE_PROGRAM.search(path.stem):
                continue
            link = read_link(path)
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
                "icon": link.get("icon", ""),
            })
    return list(found.values())
