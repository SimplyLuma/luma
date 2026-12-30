"""x86 programs on ARM: which processors count, and how an environment is made."""
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_relay import base, display, dotnet, fex, look, prefix
from luma_relay.config import RelayConfig
from luma_relay.engine import WineEngine
from luma_relay.errors import CODES, RelayError
from luma_relay.package import WindowsPackage
from luma_relay.session import split_arguments
from luma_relay.shortcuts import read_link, start_menu_programs


def package(processor, name="a.exe"):
    return WindowsPackage(f"/tmp/{name}", name, 1024, "0" * 64, "exe", processor, "open", False, False)


class Processors(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "aarch64-windows").mkdir()
        for target in ("luma_relay.fex.platform.machine", "luma_relay.engine.platform.machine"):
            patch = mock.patch(target, return_value="aarch64")
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch("luma_relay.fex.wine_runtime_root", return_value=self.root)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch("luma_relay.engine.shutil.which", return_value="/usr/bin/true")
        patch.start()
        self.addCleanup(patch.stop)

    def test_each_translator_admits_its_own_processor(self):
        self.assertEqual(fex.translated_processors(), [])
        (self.root / "aarch64-windows/libwow64fex.dll").touch()
        self.assertEqual(fex.translated_processors(), ["x86"])
        self.assertFalse(fex.available())
        (self.root / "aarch64-windows/libarm64ecfex.dll").touch()
        self.assertTrue(fex.available())

    def test_arm_programs_run_beside_translated_ones(self):
        engine = WineEngine(RelayConfig())
        engine._supported(package("arm64"))
        with self.assertRaises(RelayError) as caught:
            engine._supported(package("x86_64"))
        self.assertEqual(caught.exception.code, "translator-missing")
        for library in fex.LIBRARIES.values():
            (self.root / "aarch64-windows" / library).touch()
        for processor in ("arm64", "x86", "x86_64"):
            engine._supported(package(processor))
        with self.assertRaises(RelayError) as caught:
            engine._supported(package("armv7"))
        self.assertEqual(caught.exception.code, "wrong-processor")

    def test_an_arm_program_on_x86_has_its_own_reason(self):
        with mock.patch("luma_relay.engine.platform.machine", return_value="x86_64"), \
             mock.patch("luma_relay.fex.platform.machine", return_value="x86_64"):
            with self.assertRaises(RelayError) as caught:
                WineEngine(RelayConfig())._supported(package("arm64"))
        self.assertEqual(caught.exception.code, "wrong-processor")
        self.assertIn(caught.exception.code, CODES)


class Scale(unittest.TestCase):
    def state(self, *scales):
        gio = mock.Mock()
        gio.bus_get_sync.return_value.call_sync.return_value.unpack.return_value = (
            1, [], [(0, 0, scale, 0, index == 0, [], {}) for index, scale in enumerate(scales)], {})
        repository = mock.Mock(Gio=gio)
        return mock.patch.dict("sys.modules", {"gi": mock.Mock(repository=repository), "gi.repository": repository})

    def test_programs_draw_at_the_largest_scale_rounded_up(self):
        with mock.patch.object(display, "_library", return_value=Path("/x/libluma-x11-scale.so")):
            for scales, expected in (((1.0,), 1), ((1.25,), 2), ((1.0, 2.0), 2), ((2.0104,), 2), ((2.5,), 3)):
                with self.state(*scales):
                    self.assertEqual(display.display_scale(), expected, scales)

    def test_without_the_desktops_part_everything_stays_as_it_was(self):
        with mock.patch.object(display, "_library", return_value=None), self.state(2.0):
            self.assertEqual(display.display_scale(), 1)
            self.assertEqual(display.environment(2), {})

    def test_a_program_is_told_the_scale_it_draws_at(self):
        with mock.patch.object(display, "_library", return_value=Path("/x/libluma-x11-scale.so")):
            self.assertEqual(display.environment(1), {})
            self.assertEqual(display.environment(2), {"LUMA_X11_SCALE": "2", "LD_PRELOAD": "/x/libluma-x11-scale.so"})


class Environments(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.template = self.root / "template"
        windows = self.template / "drive_c/windows/system32"
        windows.mkdir(parents=True)
        (windows / "ntdll.dll").symlink_to("/usr/lib64/wine-wow64/wine/aarch64-windows/ntdll.dll")
        (self.template / "drive_c/users/root/Documents").mkdir(parents=True)
        (self.template / ".luma-person").write_text("root\n")
        (self.template / "system.reg").write_text("WINE REGISTRY Version 2\n")
        (self.template / "user.reg").write_text(
            'WINE REGISTRY Version 2\n\n[Control Panel\\\\Desktop] 1\n#time=1\n"LogPixels"=dword:00000060\n\n'
            '[Volatile] 1\n"A"="C:\\\\users\\\\root\\\\Desktop"\n"B"="C:\\\\users\\\\rooted"\n')
        for path in self.template.rglob("*"):
            if not path.is_symlink():
                path.chmod(0o555 if path.is_dir() else 0o444)
        self.prefix = self.root / "prefix"
        self.prefix.mkdir()

    def make(self):
        making = self.root
        (self.template / base.SHORT_INF).touch()
        with mock.patch.object(prefix, "person_name", return_value="ada"), \
             mock.patch.object(base, "SHIPPED", self.template):
            base._take_shipped(making, "0" * 20)

    def set_up(self, documents, scale):
        grants = [{"path": str(documents), "mode": "read-write"}]
        with mock.patch.object(prefix, "person_name", return_value="ada"), \
             mock.patch.object(prefix, "person_folders", return_value={"Documents": documents}), \
             mock.patch.object(look, "display_scale", return_value=scale):
            look.set_up(self.prefix, grants)

    def test_a_program_gets_a_copy_in_its_persons_name(self):
        self.make()
        self.assertTrue((self.prefix / "drive_c/users/ada/Documents").is_dir())
        self.assertTrue((self.prefix / "drive_c/windows/system32/ntdll.dll").is_symlink())
        text = (self.prefix / "user.reg").read_text()
        self.assertIn('"A"="C:\\\\users\\\\ada\\\\Desktop"', text)
        self.assertIn('"B"="C:\\\\users\\\\rooted"', text)
        self.assertEqual((self.prefix / "dosdevices/c:").readlink(), Path("../drive_c"))
        self.assertEqual((self.prefix / ".update-timestamp").read_text().strip(),
                         str(int((self.root / "wine.inf").stat().st_mtime)))

    def test_folders_and_scale_follow_the_person(self):
        self.make()
        documents = self.root / "Dokumente"
        documents.mkdir()
        self.set_up(documents, 2.0)
        self.assertEqual((self.prefix / "drive_c/users/ada/Documents").readlink(), documents)
        text = (self.prefix / "user.reg").read_text()
        self.assertIn('"LogPixels"=dword:000000c0', text)
        self.assertIn('"Graphics"="x11"', text)
        self.assertFalse((self.prefix / "dosdevices/d:").is_symlink())

    def test_a_folder_with_files_is_never_replaced(self):
        self.make()
        kept = self.prefix / "drive_c/users/ada/Documents/save.dat"
        kept.write_text("mine")
        self.set_up(self.root, 1.0)
        self.assertEqual(kept.read_text(), "mine")


def link(target, *, arguments=""):
    data = bytearray(b"L\0\0\0\x01\x14\x02\0\0\0\0\0\xc0\0\0\0\0\0\0F")
    data += struct.pack("<I", 0x2 | (0x20 if arguments else 0) | 0x80) + bytes(76 - 24)
    local = target.encode("cp1252") + b"\0"
    data += struct.pack("<7I", 0x1C + len(local) + 1, 0x1C, 1, 0, 0x1C, 0, 0x1C + len(local)) + local + b"\0"
    if arguments:
        data += struct.pack("<H", len(arguments)) + arguments.encode("utf-16-le")
    return bytes(data)

    def test_an_environment_made_for_another_wine_is_not_taken(self):
        with mock.patch.object(base, "SHIPPED", self.template), mock.patch.object(base, "version", return_value="now"):
            self.assertTrue(base._shipped(), "luma-wine's says nothing, and belongs to it")
            self.template.chmod(0o755)
            (self.template / base.MADE_FOR).write_text("now\n")
            self.assertTrue(base._shipped())
            (self.template / base.MADE_FOR).write_text("earlier\n")
            self.assertFalse(base._shipped())

    def test_copies_of_the_systems_files_become_links(self):
        wine, data = self.root / "wine/x86_64-windows", self.root / "data"
        for folder in (wine, data / "nls"):
            folder.mkdir(parents=True)
        (wine / "comctl32_v6.dll").write_bytes(b"side by side")
        side = self.root / "drive_c/windows/winsxs/part"
        side.mkdir(parents=True)
        (side / "comctl32.dll").write_bytes(b"side by side")
        (side / "msvcr90.dll").write_bytes(b"a program's.")
        with mock.patch.object(base, "_wine_tree", return_value=self.root / "wine"), \
             mock.patch.object(base, "WINE_DATA", data):
            base.link_copies(self.root / "drive_c/windows")
        self.assertEqual((side / "comctl32.dll").readlink(), wine / "comctl32_v6.dll")
        self.assertFalse((side / "msvcr90.dll").is_symlink())


class StartMenu(unittest.TestCase):
    def test_programs_are_found_and_uninstallers_are_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            menu = root / "drive_c/ProgramData/Microsoft/Windows/Start Menu/Programs/Paint"
            program = root / "drive_c/Program Files/Paint"
            for folder in (menu, program):
                folder.mkdir(parents=True)
            for name in ("Paint.exe", "unins000.exe"):
                (program / name).touch()
            (menu / "Paint.lnk").write_bytes(link("C:\\Program Files\\PAINT\\paint.exe", arguments='-n "a b"'))
            (menu / "Uninstall Paint.lnk").write_bytes(link("C:\\Program Files\\Paint\\unins000.exe"))
            (menu / "Gone.lnk").write_bytes(link("C:\\Program Files\\Paint\\gone.exe"))
            (menu / "Broken.lnk").write_bytes(b"L\0\0\0")
            self.assertEqual(start_menu_programs(root), [{
                "name": "Paint", "executable": "C:\\Program Files\\PAINT\\paint.exe", "arguments": '-n "a b"', "icon": ""}])
            self.assertIsNone(read_link(menu / "Broken.lnk"))
        self.assertEqual(split_arguments('-n "a b" /x:"c d"'), ["-n", "a b", "/x:c d"])


class DotNet(unittest.TestCase):
    def test_only_a_clr_header_counts(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "a.exe"
            data = bytearray(1024)
            data[:2] = b"MZ"
            struct.pack_into("<I", data, 0x3C, 0x80)
            data[0x80:0x84] = b"PE\0\0"
            struct.pack_into("<H", data, 0x98, 0x10B)
            data[700:711] = b"mscoree.dll"
            path.write_bytes(data)
            self.assertFalse(dotnet.is_dotnet(path))
            struct.pack_into("<I", data, 0x98 + 96 + 14 * 8, 0x2000)
            path.write_bytes(data)
            self.assertTrue(dotnet.is_dotnet(path))


if __name__ == "__main__":
    unittest.main()

    def test_an_environment_made_for_another_wine_is_not_taken(self):
        with mock.patch.object(base, "SHIPPED", self.template), mock.patch.object(base, "version", return_value="now"):
            self.assertTrue(base._shipped(), "luma-wine's says nothing, and belongs to it")
            self.template.chmod(0o755)
            (self.template / base.MADE_FOR).write_text("now\n")
            self.assertTrue(base._shipped())
            (self.template / base.MADE_FOR).write_text("earlier\n")
            self.assertFalse(base._shipped())

    def test_copies_of_the_systems_files_become_links(self):
        wine, data = self.root / "wine/x86_64-windows", self.root / "data"
        for folder in (wine, data / "nls"):
            folder.mkdir(parents=True)
        (wine / "comctl32_v6.dll").write_bytes(b"side by side")
        side = self.root / "drive_c/windows/winsxs/part"
        side.mkdir(parents=True)
        (side / "comctl32.dll").write_bytes(b"side by side")
        (side / "msvcr90.dll").write_bytes(b"a program's.")
        with mock.patch.object(base, "_wine_tree", return_value=self.root / "wine"), \
             mock.patch.object(base, "WINE_DATA", data):
            base.link_copies(self.root / "drive_c/windows")
        self.assertEqual((side / "comctl32.dll").readlink(), wine / "comctl32_v6.dll")
        self.assertFalse((side / "msvcr90.dll").is_symlink())
