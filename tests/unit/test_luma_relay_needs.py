from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/luma-relay"))

from luma_relay import needs  # noqa: E402

BASE = 0x1000
RAW = 0x200


def program(
    *, machine: int = 0x8664, libraries: tuple[str, ...] = (), late: tuple[str, ...] = (), clr: str = "",
    clr_flags: int = 1, section: str = ".text", resources: bytes = b"", attached: bytes = b"", inside: bytes = b"",
    subsystem: int = 2,
) -> bytes:
    """A Windows file with just the headers a reader looks at."""
    wide = machine != 0x14C
    body = bytearray(0x1000)
    directories = [(0, 0)] * 16
    text = 0x800

    def put(value: bytes) -> int:
        nonlocal text
        address = BASE + text
        body[text:text + len(value)] = value
        text += len(value)
        return address

    for index, (names, at, step, place) in enumerate(((libraries, 0x100, 20, 12), (late, 0x300, 32, 4))):
        if names:
            directories[(1, 13)[index]] = (BASE + at, step * (len(names) + 1))
            for number, name in enumerate(names):
                struct.pack_into("<I", body, at + step * number + place, put(name.encode() + b"\0"))
    if clr:
        metadata = put(struct.pack("<IHHII", 0x424A5342, 1, 1, 0, 12) + clr.encode().ljust(12, b"\0"))
        directories[14] = (BASE + 0x500, 72)
        struct.pack_into("<IHHIII", body, 0x500, 72, 2, 5, metadata, 64, clr_flags)
    body[0xE00:0xE00 + len(inside)] = inside
    optional = bytearray((112 if wide else 96) + 128)
    struct.pack_into("<H", optional, 0, 0x20B if wide else 0x10B)
    struct.pack_into("<H", optional, 68, subsystem)
    start = len(optional) - 128
    struct.pack_into("<I", optional, start - 4, 16)
    for index, pair in enumerate(directories):
        struct.pack_into("<II", optional, start + 8 * index, *pair)
    parts = [(section, BASE, bytes(body))]
    if resources:
        parts.append((".rsrc", 0x4000, resources))
    header = bytearray(b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x40))
    header += b"PE\0\0" + struct.pack("<HHIIIHH", machine, len(parts), 0, 0, 0, len(optional), 0) + optional
    raw = RAW
    for name, address, content in parts:
        header += name.encode().ljust(8, b"\0") + struct.pack("<IIII", len(content), address, len(content), raw) + bytes(16)
        raw += len(content)
    return bytes(header.ljust(RAW, b"\0")) + b"".join(content for _n, _a, content in parts) + attached


def described(name: str, value: str) -> bytes:
    return b"\0" * 64 + name.encode("utf-16-le") + b"\0\0\0\0" + value.encode("utf-16-le") + b"\0\0"


class NeedsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def read(self, content: bytes, name: str = "app.exe") -> needs.Needs:
        path = self.folder / name
        path.write_bytes(content)
        return needs.read(path)

    def test_installers_are_known_by_the_tool_that_made_them(self) -> None:
        # None of these names says "setup"; one third of all real ones do not either.
        inno = "This installation was built with Inno Setup.".encode("utf-16-le")
        for kind, content in {
            "nsis": program(machine=0x14C, attached=b"\0\0\0\0\xef\xbe\xad\xdeNullsoftInst" + bytes(40)),
            "inno": program(machine=0x14C, resources=described("Comments", "") + inno),
            "burn": program(machine=0x14C, section=".wixburn"),
            "other": program(resources=described("FileDescription", "7-Zip Installer")),
            "archive": program(attached=b"7z\xbc\xaf\x27\x1c" + bytes(40)),
            "msi": needs.OLE + bytes(100),
        }.items():
            with self.subTest(kind):
                self.assertEqual(self.read(content, "vlc-3.0.24-win64.exe").installer, kind)

    def test_a_program_that_speaks_of_installers_is_none(self) -> None:
        # Notepad++ colours Inno Setup scripts, a menu says "Install".
        content = program(resources=described("FileDescription", "Notepad++") + "Inno Setup".encode("utf-16-le"),
                          attached=b"certificate NullsoftInst")
        self.assertEqual(self.read(content).installer, "")

    def test_old_dotnet_and_its_processor(self) -> None:
        old = self.read(program(machine=0x14C, clr="v2.0.50727", libraries=("mscoree.dll",)))
        self.assertEqual((old.framework, old.processor, old.dotnet), ("2", "any", ()))
        bound = self.read(program(machine=0x14C, clr="v4.0.30319", clr_flags=3))
        self.assertEqual((bound.framework, bound.processor), ("4", "x86"))

    def test_new_dotnet_beside_and_inside_the_program(self) -> None:
        wishes = {"runtimeOptions": {"tfm": "net10.0", "frameworks": [
            {"name": "Microsoft.NETCore.App", "version": "10.0.0"},
            {"name": "Microsoft.WindowsDesktop.App", "version": "10.0.0"}]}}
        expected = (("Microsoft.NETCore.App", "10.0"), ("Microsoft.WindowsDesktop.App", "10.0"))
        inside = self.read(program(attached=b"bundle\0" + json.dumps(wishes).encode() + b"\0rest }"))
        self.assertEqual(inside.dotnet, expected)
        (self.folder / "app.runtimeconfig.json").write_text(json.dumps(wishes), encoding="utf-8-sig")
        self.assertEqual(self.read(program()).dotnet, expected)

    def test_a_program_that_brings_its_dotnet_needs_none(self) -> None:
        own = {"runtimeOptions": {"includedFrameworks": [{"name": "Microsoft.NETCore.App", "version": "9.0.1"}]}}
        (self.folder / "app.runtimeconfig.json").write_text(json.dumps(own))
        self.assertEqual(self.read(program()).dotnet, ())

    def test_cpp_library_unless_it_lies_beside_the_program(self) -> None:
        content = program(libraries=("KERNEL32.dll", "VCRUNTIME140_1.dll"), late=("MSVCP140.dll",))
        found = self.read(content)
        self.assertEqual(found.libraries, {"kernel32.dll", "vcruntime140_1.dll", "msvcp140.dll"})
        self.assertTrue(found.vc14)
        for name in ("vcruntime140_1.dll", "MSVCP140.dll"):
            (self.folder / name).touch()
        self.assertFalse(self.read(content).vc14)
        self.assertFalse(self.read(program(libraries=("msvcrt.dll",))).vc14)

    def test_drivers_and_web_pages(self) -> None:
        (self.folder / "Shield.SYS").touch()
        found = self.read(program(inside=needs.WEBVIEW.encode("utf-16-le")))
        self.assertEqual(found.drivers, ("shield.sys",))
        self.assertTrue(found.webview)

    def test_store_package(self) -> None:
        path = self.folder / "app.msixbundle"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("AppxMetadata/AppxBundleManifest.xml", "")
        self.assertEqual(needs.read(path).installer, "msix")

    def test_damaged_files_say_nothing(self) -> None:
        whole = program(libraries=("a.dll",), clr="v4.0.30319", resources=described("FileDescription", "x"))
        for length in (0, 1, 2, 63, 64, 70, 100, 300, 400, 600, 0x900, 0x1300):
            with self.subTest(length):
                self.assertIsInstance(self.read(whole[:length]), needs.Needs)
        self.assertEqual(self.read(b"MZ" + b"\xff" * 4000), needs.Needs())


if __name__ == "__main__":
    unittest.main()
