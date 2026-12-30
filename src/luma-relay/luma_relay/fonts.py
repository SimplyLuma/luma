"""The text of Windows programs: the desktop's typeface, and smooth.

Programs ask for "Segoe UI", "Tahoma" or the "MS Shell Dlg" of their dialogs
and get Figtree, in files made for them (fonts/windows-faces.py). Letters
Figtree doesn't have come from Wine's Tahoma, which goes by another name here
so that Figtree can have its own.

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

from . import inside
from .config import relay_root

WINE_FONTS = Path("/usr/share/wine/fonts")
LIBERATION = Path("/usr/share/fonts")
FACES = Path("/usr/share/luma-relay/fonts")
TYPEFACE = "Figtree UI"
#: Wine's Tahoma under a name of the same length: what is left of it is the letters Figtree lacks.
BEHIND = "LumaFb"
#: What programs ask for -> what they get. Figtree is as wide as Segoe UI; the
#: Liberation fonts have the widths of the originals, so documents keep their lines.
SUBSTITUTES = {
    **dict.fromkeys(("MS Shell Dlg", "MS Shell Dlg 2", "MS Sans Serif", "Microsoft Sans Serif", "Helv", "Segoe UI",
                     "Segoe UI Variable", "Segoe UI Semibold", "Tahoma", "MS UI Gothic"), TYPEFACE),
    **dict.fromkeys(("Arial", "Helvetica"), "Liberation Sans"),
    **dict.fromkeys(("Times New Roman", "Times", "Tms Rmn"), "Liberation Serif"),
    **dict.fromkeys(("Courier New", "Courier"), "Liberation Mono"),
}
#: A font that is there goes before its substitute, so Wine's own drawings of these are left out.
LEFT_OUT = re.compile(r"(arial|times|cour)\.ttf$|(sse[ref]|sserif|cou[er])[0-9a-z]*\.fon$")
FORMAT = b"2"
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


def renamed(font: bytes, old: str, new: str) -> bytes:
    """Another family name of the same length, changed in place."""
    try:
        offset, length = _tables(font)[b"name"]
    except KeyError:
        return font
    names = font[offset:offset + length]
    for encoding in ("utf-16-be", "latin-1"):
        names = names.replace(old.encode(encoding), new.encode(encoding))
    return font[:offset] + names + font[offset + length:]


def link_faces(prefix: Path) -> None:
    """The faces are in the program's own font folder, as links."""
    if not FACES.is_dir():
        return
    with inside.enter(prefix, "drive_c/windows/Fonts", make=True) as folder:
        for face in FACES.glob("*.ttf"):
            if folder.link_target(face.name) != str(face):
                folder.link(face.name, face)


#: Families made from Figtree -> how their files are called.
FAMILIES = {TYPEFACE: "FigtreeUI", "Segoe UI": "LumaSegoeUI"}


def installed() -> dict[str, str]:
    """The registry's list of the faces: DirectWrite knows no font that isn't in it."""
    return {f"{family}{style} (TrueType)": f'"{file_name}-{style.strip().replace(" ", "") or "Regular"}.ttf"'
            for family, file_name in FAMILIES.items() for style in ("", " Bold", " Italic", " Bold Italic")
            } if FACES.is_dir() else {}


#: Where to look for a letter or sign that a typeface doesn't have, in this order.
LINKED = (
    f"tahoma.ttf,{BEHIND}", "LiberationSans-Regular.ttf,Liberation Sans", "DroidSansFallbackFull.ttf,Droid Sans Fallback",
    "DroidSansHebrew-Regular.ttf,Droid Sans Hebrew", "DroidKufi-Regular.ttf,Droid Arabic Kufi",
    "DroidSansThai.ttf,Droid Sans Thai", "DroidSansDevanagari-Regular.ttf,Droid Sans Devanagari",
    "Symbola.ttf,Symbola",
)


def links() -> dict[str, str]:
    """The registry's lists for the typefaces programs get."""
    data = "".join(f"{font}\0" for font in LINKED) + "\0"
    value = "hex(7):" + ",".join(f"{byte:02x}" for byte in data.encode("utf-16-le"))
    return dict.fromkeys((*FAMILIES, "Liberation Sans", "Liberation Serif", "Liberation Mono"), value)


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
                original = path.read_bytes()
                content = smoothed(original) or original
                if path.parent == WINE_FONTS and FACES.is_dir():
                    content = renamed(content, "Tahoma", BEHIND)
                if content == original:
                    content = None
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
