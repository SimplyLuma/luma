"""What a Windows file is, read from the file itself; nothing is run.

A person double-clicks and expects the right thing: a program that runs as it
is opens, an installer installs. The makers of installers leave clear marks, a
program says its name, version and icon in its resources. When nothing says
"installer", the file is opened as a program.
"""
from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

#: Marks of installer makers. The bytes are looked for in the start of the file
#: and where the program part ends and the packed part begins.
MARKS = (
    ("inno", b"Inno Setup Setup Data"),
    ("inno", b"JR.Inno.Setup"),
    ("nsis", b"\xef\xbe\xad\xdeNullsoftInst"),
    ("installshield", b"InstallShield"),
    ("squirrel", b"SquirrelTemp"),
    ("advanced-installer", b"Advanced Installer"),
    ("wise", b"WiseMain"),
    ("sfx-installer", b";!@Install@!UTF-8!"),
    ("installaware", b"InstallAware"),
    ("installanywhere", b"InstallAnywhere"),
    ("bitrock", b"BitRock"),
    ("qt-installer", b"QtInstallerFramework"),
)
INSTALLER_NAME = re.compile(
    r"(?<![a-z])(setup|install|installer|installation|bootstrapper|bootstrap|websetup)(?![a-z])", re.I)
#: Says of itself that it runs as it is, also when it is packed like an installer.
PORTABLE_NAME = re.compile(r"(?<![a-z])(portable|no[-_ .]?install(er)?|standalone|uninstall\w*|unins\d+)(?![a-z])", re.I)
CONSOLE, WINDOWS, NATIVE = 3, 2, 1
READ = 4 * 1024 * 1024


@dataclass(frozen=True)
class Program:
    kind: str = "program"  # program, installer, dos, windows16, driver, library
    maker: str = ""  # which mark said "installer"
    console: bool = False
    dotnet: bool = False
    name: str = ""
    version: str = ""
    publisher: str = ""
    administrator: bool = False
    blocked_by: str = ""  # a protection that needs a driver of its own
    details: dict = field(default_factory=dict, compare=False)


class _Image:
    """The few parts of a PE file that are needed, with every size checked."""

    def __init__(self, stream: BinaryIO, size: int) -> None:
        self.stream, self.size = stream, size
        start = struct.unpack("<I", self.at(0x3C, 4))[0]
        header = self.at(start, 24)
        if header[:4] != b"PE\0\0":
            raise ValueError("not a PE file")
        count, optional = struct.unpack("<H", header[6:8])[0], struct.unpack("<H", header[20:22])[0]
        self.characteristics = struct.unpack("<H", header[22:24])[0]
        fields = self.at(start + 24, optional)
        wide = struct.unpack("<H", fields[:2])[0] == 0x20B
        self.subsystem = struct.unpack("<H", fields[68:70])[0]
        table = fields[112 if wide else 96:]
        self.directories = [struct.unpack("<II", table[i:i + 8]) for i in range(0, min(len(table), 128) - 7, 8)]
        self.sections = []
        raw = self.at(start + 24 + optional, 40 * min(count, 96))
        for i in range(0, len(raw) - 39, 40):
            _vsize, address, length, offset = struct.unpack("<4I", raw[i + 8:i + 24])
            self.sections.append((raw[i:i + 8].rstrip(b"\0"), address, length, offset))
        self.end = max((offset + length for _n, _a, length, offset in self.sections), default=0)

    def at(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset > self.size:
            raise ValueError("outside the file")
        self.stream.seek(offset)
        return self.stream.read(min(length, READ))

    def memory(self, address: int, length: int) -> bytes:
        for _name, start, size, offset in self.sections:
            if start <= address < start + size:
                return self.at(offset + address - start, min(length, start + size - address))
        raise ValueError("outside every section")

    def resources(self, kind: int) -> list[tuple[int, bytes]]:
        """(id, content) of each resource of one kind, first language only."""
        if len(self.directories) < 3 or not self.directories[2][0]:
            return []
        root, length = self.directories[2]
        tree = self.memory(root, length)

        def entries(offset: int) -> list[tuple[int, int]]:
            named, plain = struct.unpack_from("<HH", tree, offset + 12)
            return [struct.unpack_from("<II", tree, offset + 16 + 8 * i) for i in range(min(named + plain, 4096))]

        found = []
        try:
            for number, child in entries(0):
                if number != kind or not child & 0x80000000:
                    continue
                for identity, languages in entries(child & 0x7FFFFFFF):
                    if languages & 0x80000000:
                        languages = entries(languages & 0x7FFFFFFF)[0][1]
                    address, size = struct.unpack_from("<II", tree, languages)
                    found.append((identity, self.memory(address, size)))
        except (struct.error, IndexError, ValueError):
            pass
        return found


def section(path: Path, name: bytes) -> bytes:
    """One section of a PE file, empty when there is none."""
    try:
        with path.open("rb") as stream:
            image = _Image(stream, path.stat().st_size)
            return next((image.at(offset, length) for own, _a, length, offset in image.sections if own == name), b"")
    except (OSError, ValueError, struct.error, IndexError):
        return b""


def _strings(data: bytes) -> dict[str, str]:
    """The StringFileInfo of a version resource."""
    text = data.decode("utf-16-le", errors="replace")
    result = {}
    for key in ("ProductName", "FileDescription", "CompanyName", "ProductVersion", "FileVersion",
                "OriginalFilename", "InternalName", "Comments"):
        at = text.find(key + "\0")
        if at >= 0:
            value = text[at + len(key):].lstrip("\0")[:256].split("\0")[0].strip()
            # An empty value is followed by the header of the next one.
            if value and value.isprintable() and "�" not in value:
                result[key] = value
    return result


def look(path: Path) -> Program:
    """What the file is. Anything that cannot be read is left out, never guessed."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        head = stream.read(64)
        if head[:2] != b"MZ":
            return Program()
        start = struct.unpack("<I", head[0x3C:0x40])[0] if len(head) == 64 else 0
        stream.seek(start if 0 < start < size else 0)
        magic = stream.read(4)
        if magic[:2] == b"NE":
            return Program(kind="windows16")
        if magic != b"PE\0\0":
            return Program(kind="dos")
        try:
            image = _Image(stream, size)
        except (ValueError, struct.error, IndexError):
            return Program()
        if image.subsystem == NATIVE:
            return Program(kind="driver")
        if image.characteristics & 0x2000:
            return Program(kind="library")
        try:
            version = next((_strings(data) for _id, data in image.resources(16)), {})
        except ValueError:
            version = {}
        try:
            manifest = b"".join(data for _id, data in image.resources(24))
        except ValueError:
            manifest = b""
        maker = ""
        names = [name for name, *_rest in image.sections]
        if b".wixburn" in names:
            maker = "wix"
        else:
            areas = image.at(0, 512 * 1024) + manifest
            if image.end < size:
                areas += image.at(image.end, 1024 * 1024)
            maker = next((name for name, mark in MARKS if mark in areas), "")
        said = " ".join(version.get(key, "") for key in ("FileDescription", "ProductName", "OriginalFilename",
                                                         "InternalName", "Comments"))
        if not maker and re.search(r"wextract", said, re.I):
            maker = "iexpress"
        if not maker and (INSTALLER_NAME.search(said) or INSTALLER_NAME.search(path.stem)):
            maker = "name"
        if PORTABLE_NAME.search(path.stem) or PORTABLE_NAME.search(said):
            maker = ""
        dotnet = len(image.directories) > 14 and image.directories[14][0] != 0
        return Program(
            kind="installer" if maker else "program", maker=maker,
            console=image.subsystem == CONSOLE, dotnet=dotnet,
            name=_name(version, path), version=version.get("ProductVersion") or version.get("FileVersion", ""),
            publisher=re.sub(r"\s*[(<]?\S+@\S+[)>]?", "", version.get("CompanyName", "")).strip(), administrator=b"requireAdministrator" in manifest,
            blocked_by=_protection(path, said), details=version)


def _name(version: dict[str, str], path: Path) -> str:
    name = version.get("ProductName") or version.get("FileDescription") or ""
    own = version.get("InternalName", "")
    origin = version.get("OriginalFilename", "").rsplit(".", 1)[0]
    if own and own.lower() == origin.lower() and re.search(r"\b(suite|tools|collection|utilities)$", name, re.I):
        name = own  # one of several programs of a product: PuTTY of the "PuTTY suite"
    name = re.sub(r"\s+v?\d+(\.\d+)+$", "", name)
    name = re.sub(r"\b(setup|installer|bootstrapper)\b", "", name, flags=re.I)
    name = re.sub(r"\s+\(?(x64|x86|64[- ]?bit|32[- ]?bit)\)?$", "", re.sub(r"\s+", " ", name).strip(), flags=re.I)
    if 1 < len(name) <= 60:
        return name.strip(" -")
    return name_from_file(path)


def name_from_file(path: Path) -> str:
    words = re.sub(r"[-_]+", " ", path.stem)
    words = re.sub(r"(?i)\b(setup|installer|install|portable|x64|x86|win64|win32|windows)\b", "", words)
    return re.sub(r"\s+", " ", words).strip(" -.") or path.stem


def _protection(path: Path, said: str) -> str:
    """Cheat protections load a driver into Windows; there is none here to load it into."""
    known = {"EasyAntiCheat": "Easy Anti-Cheat", "BattlEye": "BattlEye", "Vanguard": "Riot Vanguard"}
    if re.search(r"easyanticheat|easy anti-cheat", said, re.I):
        return "Easy Anti-Cheat"
    for folder, name in known.items():
        if folder != "Vanguard" and (path.parent / folder).is_dir():
            return name
    return ""


# -- the icon ------------------------------------------------------------------

def _png(width: int, height: int, rows: list[bytes]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in rows), 9)) + chunk(b"IEND", b""))


def _bitmap(data: bytes) -> bytes:
    """An icon bitmap (1 to 32 bits per pixel, with its mask) as PNG."""
    head, width, height, _planes, bits, packed = struct.unpack_from("<IiiHHI", data)
    height //= 2
    if packed or not 0 < width <= 1024 or not 0 < height <= 1024 or bits not in {1, 4, 8, 24, 32}:
        raise ValueError("unknown icon")
    colours = struct.unpack_from("<I", data, 32)[0] or (1 << bits if bits <= 8 else 0)
    palette = data[head:head + 4 * colours]
    pixels = head + 4 * colours
    stride, mask_stride = (width * bits + 31) // 32 * 4, (width + 31) // 32 * 4
    mask = pixels + stride * height
    if len(data) < mask:
        raise ValueError("short icon")
    rows, solid = [], False
    for y in range(height - 1, -1, -1):
        line = data[pixels + y * stride:pixels + (y + 1) * stride]
        cover = data[mask + y * mask_stride:mask + (y + 1) * mask_stride].ljust(mask_stride, b"\0")
        row = bytearray(4 * width)
        for x in range(width):
            alpha = 0 if cover[x >> 3] & (0x80 >> (x & 7)) else 255
            if bits == 32:
                blue, green, red, own = line[4 * x:4 * x + 4]
                solid = solid or own != 0
                row[4 * x:4 * x + 4] = red, green, blue, own
                continue
            if bits == 24:
                blue, green, red = line[3 * x:3 * x + 3]
            else:
                index = (line[x * bits >> 3] >> (8 - bits - (x * bits & 7))) & ((1 << bits) - 1)
                blue, green, red = palette[4 * index:4 * index + 3]
            row[4 * x:4 * x + 4] = red, green, blue, alpha
        rows.append(bytes(row))
    if bits == 32 and not solid:  # old icons leave the fourth byte empty and mean their mask
        for y, row in enumerate(rows):
            source = height - 1 - y
            cover = data[mask + source * mask_stride:mask + (source + 1) * mask_stride].ljust(mask_stride, b"\0")
            changed = bytearray(row)
            for x in range(width):
                changed[4 * x + 3] = 0 if cover[x >> 3] & (0x80 >> (x & 7)) else 255
            rows[y] = bytes(changed)
    return _png(width, height, rows)


def _icon_file(path: Path) -> tuple[int, bytes] | None:
    """The largest picture of an .ico, whose entries are those of a program with an offset for a number."""
    with path.open("rb") as stream:
        data = stream.read(4 << 20)
    if data[:4] != b"\0\0\1\0":
        return None
    entries = []
    for i in range(min(struct.unpack_from("<H", data, 4)[0], 64)):
        width, _h, _c, _r, _p, bits, size, start = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        entries.append((width or 256, bits, data[start:start + size]))
    for size, _bits, picture in sorted(entries, key=lambda entry: entry[:2], reverse=True):
        try:
            if picture.startswith(b"\x89PNG"):
                return struct.unpack(">I", picture[16:20])[0], picture
            return size, _bitmap(picture)
        except (ValueError, struct.error, IndexError):
            continue
    return None


def icon(path: Path) -> tuple[int, bytes] | None:
    """The program's largest icon as (size, PNG), or None."""
    try:
        if path.suffix.lower() == ".ico":
            return _icon_file(path)
        with path.open("rb") as stream:
            image = _Image(stream, path.stat().st_size)
            groups = image.resources(14)
            pictures = dict(image.resources(3))
            if not groups:
                return None
            data = groups[0][1]
            best = []
            for i in range(min(struct.unpack_from("<H", data, 4)[0], 64)):
                width, _h, _c, _r, _p, bits, _size, identity = struct.unpack_from("<BBBBHHIH", data, 6 + 14 * i)
                best.append((width or 256, bits, identity))
            for size, _bits, identity in sorted(best, reverse=True):
                picture = pictures.get(identity, b"")
                try:
                    if picture.startswith(b"\x89PNG"):
                        return struct.unpack(">I", picture[16:20])[0], picture
                    return size, _bitmap(picture)
                except (ValueError, struct.error, IndexError):
                    continue
    except (OSError, ValueError, struct.error, IndexError):
        pass
    return None


def main(arguments: list[str]) -> int:
    """For a file manager: write the program's own icon to a PNG file."""
    found = icon(Path(arguments[0]))
    if found is None:
        return 1
    Path(arguments[1]).write_bytes(found[1])
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv[1:]))
