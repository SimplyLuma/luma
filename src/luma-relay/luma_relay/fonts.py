"""Smooth text in Windows programs.

A font says in its "gasp" table at which sizes it wants to be smoothed. The
fonts Windows programs ask for by name come from a time of coarse screens and
say "never" for every size people read. Programs see copies here that say "always";
everything else in the font is as it was, and only that program's view changes.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import tempfile
from pathlib import Path

from .config import relay_root

WINE_FONTS = Path("/usr/share/wine/fonts")
LIBERATION = Path("/usr/share/fonts")
TYPEFACE = "Tahoma"
#: What programs ask for -> what they get; the widths are the originals', letter by letter.
SUBSTITUTES = {
    **dict.fromkeys(("MS Shell Dlg", "MS Shell Dlg 2", "MS Sans Serif", "Microsoft Sans Serif", "Helv", "Segoe UI",
                     "Segoe UI Variable", "MS UI Gothic"), TYPEFACE),
    **dict.fromkeys(("Arial", "Helvetica"), "Liberation Sans"),
    **dict.fromkeys(("Times New Roman", "Times", "Tms Rmn"), "Liberation Serif"),
    **dict.fromkeys(("Courier New", "Courier"), "Liberation Mono"),
}
#: A font that is there goes before its substitute, so Wine's own drawings of these are left out.
LEFT_OUT = re.compile(r"(arial|times|cour)\.ttf$|(sse[ref]|sserif|cou[er])[0-9a-z]*\.fon$")
FORMAT = b"1"
SMOOTH = 0x0003  # fit to the grid, and smooth
LARGEST = 8 * 1024 * 1024


def _tables(head: bytes) -> dict[bytes, tuple[int, int]]:
    if head[:4] not in (b"\0\1\0\0", b"true"):
        return {}
    count = struct.unpack_from(">H", head, 4)[0]
    found = {}
    for index in range(count):
        name, _check, offset, length = struct.unpack_from(">4sIII", head, 12 + 16 * index)
        found[name] = (offset, length)
    return found


def smoothed(font: bytes) -> bytes | None:
    """The font with smoothing at every size; None when it says so already or can't be read."""
    try:
        offset, length = _tables(font)[b"gasp"]
        count = struct.unpack_from(">H", font, offset + 2)[0]
        if length < 4 + 4 * count or offset + length > len(font):
            return None
        result = bytearray(font)
        for index in range(count):
            struct.pack_into(">H", result, offset + 6 + 4 * index, SMOOTH)
    except (KeyError, struct.error):
        return None
    return bytes(result) if result != font else None


def _wanted() -> list[Path]:
    found = [WINE_FONTS / name for name in ("tahoma.ttf", "tahomabd.ttf")]
    for family in ("sans", "serif", "mono"):
        found += sorted((LIBERATION / f"liberation-{family}-fonts").glob("Liberation*.ttf"))
    return [path for path in found if path.is_file() and path.stat().st_size < LARGEST]


def _stamp(fonts: list[Path]) -> str:
    """Another font, another stamp: every font's header carries a checksum of all of it."""
    digest = hashlib.sha256(FORMAT)
    for path in fonts:
        with path.open("rb") as stream:
            head = stream.read(4096)
            offset = _tables(head).get(b"head", (0, 0))[0]
            stream.seek(offset)
            digest.update(str(path).encode() + stream.read(54))
    return digest.hexdigest()[:20]


def _copies() -> tuple[Path, list[Path]]:
    fonts = _wanted()
    root = relay_root() / "windows/fonts"
    folder = root / _stamp(fonts)
    if not folder.is_dir():
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        making = Path(tempfile.mkdtemp(prefix=".making-", dir=root))
        try:
            for path in fonts:
                content = smoothed(path.read_bytes())
                if content is not None:
                    (making / path.name).write_bytes(content)
            try:
                making.rename(folder)
            except OSError:  # another program made them at the same moment
                pass
        finally:
            shutil.rmtree(making, ignore_errors=True)
    return folder, fonts


def mounts() -> list[str]:
    """bwrap arguments that give one program the smooth fonts."""
    words: list[str] = []
    try:
        for name in sorted(os.listdir(WINE_FONTS)):
            if LEFT_OUT.match(name):
                words += ["--ro-bind", "/dev/null", str(WINE_FONTS / name)]
        folder, fonts = _copies()
        for path in fonts:
            if (folder / path.name).is_file():
                words += ["--ro-bind", str(folder / path.name), str(path)]
    except (OSError, struct.error):
        return []  # rough text is better than no program
    return words
