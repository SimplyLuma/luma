"""What a Windows file is and what it needs, read from the file itself.

Nothing is started and nobody is asked: installers carry the mark of the tool
that made them, and a program names its libraries and its .NET in its headers.
Reads headers, resources and the start of attached data, never a whole
installer, so it is as fast for a file of 2 GB as for one of 2 MB.
"""
from __future__ import annotations

import json
import mmap
import re
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

OLE = bytes.fromhex("d0cf11e0a1b11ae1")
MACHINES = {0x014C: "x86", 0x8664: "x86_64", 0x01C4: "armv7", 0xAA64: "arm64"}
#: How far to look into resources, attached data and .NET code.
WINDOW = 8 * 1024 * 1024
#: Microsoft's C++ library of 2015 and later, one product for all these names.
VC14 = re.compile(r"(?:msvcp140|vcruntime140|concrt140|mfc140|vcomp140|vcamp140|vccorlib140)[a-z0-9_]*\.dll$")
#: Under this name Microsoft's web part is registered, and looked for.
WEBVIEW = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
#: The table of contents of an installer made with Inno Setup, and what its description says.
INNO = (b"rDlPtS\xcd\xe6\xd7\x7b\x0b\x2a", "This installation was built with Inno Setup".encode("utf-16-le"),
        b"JR.Inno.Setup")
SETUP_WORDS = re.compile(r"\b(?:setup|install(?:er|ation|shield)?|bootstrapper)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Needs:
    #: x86, x86_64, arm64, armv7, "any" (.NET for every processor) or "" (not said).
    processor: str = ""
    #: The tool that made this installer, "" when the file is a program.
    installer: str = ""
    #: "2" or "4": the .NET that is part of Windows. Wine's own one serves both.
    framework: str = ""
    #: The newer .NET the program expects on the computer: (name, "10.0").
    dotnet: tuple[tuple[str, str], ...] = ()
    #: Libraries the program names, lower case.
    libraries: frozenset[str] = field(default_factory=frozenset)
    #: Of those, Microsoft's C++ library is named and not beside the program.
    vc14: bool = False
    #: Can show pages with the web part of Microsoft's browser; some only for one of their functions.
    webview: bool = False
    #: Parts of Windows that work inside its kernel, in the program's folder.
    drivers: tuple[str, ...] = ()
    console: bool = False


class _Image:
    """The few parts of a PE file that are of interest."""

    def __init__(self, data: mmap.mmap | bytes) -> None:
        self.data = data
        start = struct.unpack_from("<I", data, 0x3C)[0]
        if data[:2] != b"MZ" or data[start:start + 4] != b"PE\0\0":
            raise ValueError("not a Windows program")
        machine, count, _time, _symbols, _number, size = struct.unpack_from("<HHIIIH", data, start + 4)
        self.machine = MACHINES.get(machine, "")
        optional = start + 24
        magic = struct.unpack_from("<H", data, optional)[0]
        self.wide = magic == 0x20B
        self.console = struct.unpack_from("<H", data, optional + 68)[0] == 3
        directories = optional + (112 if self.wide else 96)
        number = min(16, struct.unpack_from("<I", data, directories - 4)[0])
        self.directories = [struct.unpack_from("<II", data, directories + 8 * index) for index in range(number)]
        self.directories += [(0, 0)] * (16 - number)
        self.sections: list[tuple[str, int, int, int, int]] = []
        for index in range(min(count, 96)):
            at = optional + size + 40 * index
            name = bytes(data[at:at + 8]).rstrip(b"\0").decode("latin-1")
            virtual_size, virtual, raw_size, raw = struct.unpack_from("<IIII", data, at + 8)
            self.sections.append((name, virtual, max(virtual_size, raw_size), raw, raw_size))
        self.end = max((raw + size for *_rest, raw, size in self.sections), default=0)

    def offset(self, address: int) -> int:
        for _name, virtual, size, raw, _raw_size in self.sections:
            if virtual <= address < virtual + size:
                return raw + address - virtual
        raise ValueError("address outside the file")

    def text(self, address: int, limit: int = 256) -> str:
        at = self.offset(address)
        return bytes(self.data[at:at + limit]).split(b"\0", 1)[0].decode("latin-1").lower()

    def libraries(self) -> frozenset[str]:
        found = set()
        # Imports (20 bytes each, name at 12), then those loaded at first use (32, name at 4).
        for directory, step, place in ((1, 20, 12), (13, 32, 4)):
            address, _size = self.directories[directory]
            if not address:
                continue
            try:
                at = self.offset(address)
                for index in range(1024):
                    name = struct.unpack_from("<I", self.data, at + step * index + place)[0]
                    if not name:
                        break
                    found.add(self.text(name))
            except (ValueError, struct.error):
                continue
        return frozenset(found)

    def resources(self) -> bytes:
        for name, _virtual, _size, raw, raw_size in self.sections:
            if name == ".rsrc":
                # Icons come first, the version and the manifest last.
                return bytes(self.data[raw + max(0, raw_size - WINDOW):raw + raw_size])
        return b""


def _version_text(resources: bytes, name: str) -> str:
    """A line of the file's description, as Windows shows it in Properties."""
    key = name.encode("utf-16-le") + b"\0\0"
    at = resources.find(key)
    if at < 0:
        return ""
    value = resources[at + len(key):at + len(key) + 260].decode("utf-16-le", "ignore").lstrip("\0")
    return value.split("\0", 1)[0]


def _installer(image: _Image, resources: bytes) -> str:
    data = image.data
    if any(section[0].startswith(".wixburn") for section in image.sections):
        return "burn"
    attached = bytes(data[image.end:image.end + WINDOW])
    if b"\xef\xbe\xad\xdeNullsoftInst" in attached[:65536]:
        return "nsis"
    if any(mark in resources for mark in INNO):
        return "inno"
    if b"SquirrelTemp" in data[:image.end] or "SquirrelTemp".encode("utf-16-le") in data[:image.end]:
        return "squirrel"
    if b"InstallShield" in attached[:65536] or "InstallShield".encode("utf-16-le") in resources:
        return "installshield"
    described = " ".join(_version_text(resources, name) for name in ("FileDescription", "ProductName", "OriginalFilename"))
    if SETUP_WORDS.search(re.sub(r"[_\-.]", " ", described)):
        return "other"
    if attached[:6] == b"7z\xbc\xaf\x27\x1c" or b"7z\xbc\xaf\x27\x1c" in attached[:65536]:
        return "archive"
    return ""


def _frameworks(text: str | bytes) -> tuple[tuple[str, str], ...]:
    """The shared .NET a runtimeconfig.json asks for; none when the program brings its own."""
    try:
        options = json.loads(text)["runtimeOptions"]
        wanted = list(options.get("frameworks", []))
        if "framework" in options:
            wanted.append(options["framework"])
        return tuple(sorted({
            (str(item["name"]), ".".join(str(item["version"]).split(".")[:2])) for item in wanted}))
    except (ValueError, KeyError, TypeError, AttributeError):
        return ()


def _new_dotnet(path: Path, data: mmap.mmap | bytes) -> tuple[tuple[str, str], ...]:
    """A small starter that looks for .NET on the computer, with its wishes beside or inside it."""
    beside = path.with_suffix(".runtimeconfig.json")
    if beside.is_file():
        return _frameworks(beside.read_text(encoding="utf-8-sig", errors="replace"))
    # One file with everything inside: the list of wishes lies in it as plain text.
    at = data.rfind(b'"runtimeOptions"')
    if at < 0:
        return ()
    start = data.rfind(b"{", max(0, at - 64), at)
    depth = 0
    for index in range(start, min(len(data), start + 65536)):
        depth += {0x7B: 1, 0x7D: -1}.get(data[index], 0)
        if depth == 0:
            return _frameworks(bytes(data[start:index + 1]))
    return ()


def _program(path: Path, data: mmap.mmap | bytes) -> Needs:
    image = _Image(data)
    resources = image.resources()
    installer = _installer(image, resources)
    libraries = image.libraries()
    folder = path.parent
    processor, framework = image.machine, ""
    header, _size = image.directories[14]
    if header:
        at = image.offset(header)
        flags = struct.unpack_from("<I", data, at + 16)[0]
        # Code for every processor, not bound to 32 bits.
        if image.machine == "x86" and flags & 1 and not flags & 2:
            processor = "any"
        metadata = image.offset(struct.unpack_from("<I", data, at + 8)[0])
        length = struct.unpack_from("<I", data, metadata + 12)[0]
        version = bytes(data[metadata + 16:metadata + 16 + min(length, 64)])
        framework = "2" if version.startswith((b"v1.", b"v2.")) else "4"
    dotnet: tuple[tuple[str, str], ...] = ()
    if not framework and not installer:
        dotnet = _new_dotnet(path, data)
    beside = {item.name.lower() for item in folder.iterdir()} if not installer else set()
    return Needs(
        processor=processor,
        installer=installer,
        framework=framework,
        dotnet=dotnet,
        libraries=libraries,
        vc14=any(VC14.fullmatch(name) and name not in beside for name in libraries),
        webview="webview2loader.dll" in beside or any(
            data.find(name) >= 0 for name in (WEBVIEW.encode(), WEBVIEW.encode("utf-16-le"))),
        drivers=tuple(sorted(name for name in beside if name.endswith(".sys"))),
        console=image.console,
    )


def read(path: Path) -> Needs:
    """What this file is and needs. A file that cannot be read says nothing about itself."""
    try:
        with path.open("rb") as stream:
            head = stream.read(8)
            if head == OLE:
                return Needs(installer="msi")
            if head[:4] == b"PK\3\4":
                with zipfile.ZipFile(path) as archive:
                    names = archive.namelist()
                if "AppxManifest.xml" in names or "AppxMetadata/AppxBundleManifest.xml" in names:
                    return Needs(installer="msix")
                return Needs()
            with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
                return _program(path, data)
    except (OSError, ValueError, struct.error, IndexError, zipfile.BadZipFile):
        return Needs()
