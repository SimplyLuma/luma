from __future__ import annotations

import hashlib
import json
import os
import stat
import struct
from dataclasses import asdict, dataclass
from pathlib import Path

from . import identify, msi
from .errors import RelayError


PE_MACHINES = {
    0x014C: "x86",
    0x8664: "x86_64",
    0x01C4: "armv7",
    0xAA64: "arm64",
}
OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
INSTALLER_WORDS = ("setup", "install", "installer", "bootstrap", "deploy")


@dataclass(frozen=True)
class WindowsPackage:
    path: str
    filename: str
    byte_size: int
    sha256: str
    package_format: str
    processor: str
    suggested_action: str
    authenticode_present: bool
    dotnet_metadata_present: bool
    kind: str = "program"
    console: bool = False
    name: str = ""
    version: str = ""
    publisher: str = ""
    blocked_by: str = ""
    maker: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


def _pe_metadata(fd: int, size: int) -> tuple[str, bool]:
    if size < 64 or os.pread(fd, 2, 0) != b"MZ":
        raise RelayError("This isn't a Windows program. It may be damaged or only partly downloaded.")
    pe_offset = struct.unpack("<I", os.pread(fd, 4, 0x3C))[0]
    if pe_offset < 64 or pe_offset + 24 > size:
        raise RelayError("This program is damaged. Download it again where you got it.")
    header = os.pread(fd, 24, pe_offset)
    if header[:4] != b"PE\0\0":
        raise RelayError("This program is damaged. Download it again where you got it.")
    machine = PE_MACHINES.get(struct.unpack("<H", header[4:6])[0], "unknown")
    optional_size = struct.unpack("<H", header[20:22])[0]
    optional = os.pread(fd, optional_size, pe_offset + 24)
    signed = False
    if len(optional) >= 136:
        magic = struct.unpack("<H", optional[:2])[0]
        directories = 96 if magic == 0x10B else 112 if magic == 0x20B else -1
        security = directories + 8 * 4
        if directories >= 0 and security + 8 <= len(optional):
            certificate_offset, certificate_size = struct.unpack(
                "<II", optional[security : security + 8]
            )
            signed = (
                certificate_offset > 0
                and certificate_size >= 8
                and certificate_offset + certificate_size <= size
            )
    return machine, signed


def inspect_windows_package(path: Path, max_bytes: int) -> WindowsPackage:
    path = path.expanduser().absolute()
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as error:
        raise RelayError(f"The package could not be opened safely: {error.strerror}.") from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise RelayError("The package must be a regular local file.")
        if info.st_size <= 0:
            raise RelayError("The package is empty.")
        if info.st_size > max_bytes:
            raise RelayError("The Windows package exceeds Relay's configured size limit.")

        first = os.pread(fd, 64, 0)
        suffix = path.suffix.lower()
        if first.startswith(OLE_MAGIC) and suffix == ".msi":
            package_format = "msi"
            name, version, maker = msi.describe(path)
            what = identify.Program(kind="installer", name=name or identify.name_from_file(path), version=version,
                                    publisher=maker)
            processor = "determined by Windows Installer"
            signed = False
        else:
            package_format = "exe"
            what = identify.look(path)
            if what.kind in {"dos", "windows16"}:
                processor, signed = "unknown", False
            else:
                processor, signed = _pe_metadata(fd, info.st_size)

        digest = hashlib.sha256()
        dotnet = False
        overlap = b""
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block:
                break
            digest.update(block)
            probe = (overlap + block).lower()
            if b"mscoree.dll" in probe or b"bsjb" in probe:
                dotnet = True
            overlap = block[-32:]

        action = "install" if what.kind == "installer" else "open"
        return WindowsPackage(
            path=str(path),
            filename=path.name,
            byte_size=info.st_size,
            sha256=digest.hexdigest(),
            package_format=package_format,
            processor=processor,
            suggested_action=action,
            authenticode_present=signed,
            dotnet_metadata_present=dotnet,
            kind=what.kind,
            console=what.console,
            name=what.name,
            version=what.version,
            publisher=what.publisher,
            blocked_by=what.blocked_by,
            maker="msi" if package_format == "msi" else what.maker,
        )
    finally:
        os.close(fd)


def cannot_run(package: WindowsPackage) -> str:
    """Why this kind of file can never run here, else nothing.

    The first sentence stands alone: Valet shows it as the heading.
    """
    if package.kind in {"dos", "windows16"}:
        return "This program is for DOS or Windows 3. Today's computers can't run it."
    if package.kind in {"driver", "library"}:
        return "This is a part of Windows, not a program. It can't be opened by itself."
    if package.blocked_by:
        return f"This game only works in Windows itself. It's protected by {package.blocked_by}, which runs nowhere else."
    return ""


def host_supports(package: WindowsPackage, host_machine: str, *, fex_available: bool = False) -> tuple[bool, str]:
    reason = cannot_run(package)
    if reason:
        return False, reason
    if package.package_format == "msi":
        return True, ""
    if host_machine == "x86_64":
        if package.processor in {"x86", "x86_64"}:
            return True, ""
        if package.processor in {"arm64", "armv7"}:
            return False, ("This program is for ARM computers. This one has an Intel or AMD processor. "
                           "Look for the version called x64 or 64-bit where you got it.")
    if host_machine in {"aarch64", "arm64"}:
        if package.processor == "arm64":
            return True, ""
        if package.processor in {"x86", "x86_64"} and fex_available:
            return True, ""
        if package.processor in {"x86", "x86_64"}:
            return False, ("This program is for Intel and AMD computers. This one has an ARM processor and can't "
                           "run it yet. Look for the version called ARM64 where you got it.")
    return False, "This program is for another kind of processor. This computer can't run it."
