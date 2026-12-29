"""What a Windows file is and what a double click does with it. Nothing is run."""
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_relay import base, icons, identify, open as opening, package, prefix_registry


def program(machine=0x8664, subsystem=2, body=b"", overlay=b"", characteristics=0x22, start=0x80):
    data = bytearray(1024)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, start)
    data[start:start + 4] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", data, start + 4, machine, 1, 0, 0, 0, 240, characteristics)
    struct.pack_into("<H", data, start + 24, 0x20B)
    struct.pack_into("<H", data, start + 24 + 68, subsystem)
    struct.pack_into("<I", data, start + 24 + 108, 16)
    struct.pack_into("<8sIIII", data, start + 24 + 240, b".text", len(body), 0x1000, len(body), 1024)
    return bytes(data) + body + overlay


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def make(self, name, content):
        path = self.folder / name
        path.write_bytes(content)
        return path


class Kinds(Files):
    def kind(self, name, content):
        return identify.look(self.make(name, content))

    def test_programs_open(self):
        for name in ("tool.exe", "TOOL.EXE", "my tool (1).exe", "setuptools.exe", "installed-fonts-viewer.exe"):
            with self.subTest(name=name):
                self.assertEqual(self.kind(name, program()).kind, "program")

    def test_installers_by_their_makers(self):
        for mark, maker in ((b"\xef\xbe\xad\xdeNullsoftInst", "nsis"), (b"Inno Setup Setup Data (6.4)", "inno"),
                            (b";!@Install@!UTF-8!", "sfx-installer")):
            with self.subTest(maker=maker):
                self.assertEqual(self.kind("tool-1.0.exe", program(overlay=mark)).maker, maker)

    def test_installers_by_name(self):
        for name in ("tool-setup.exe", "Tool Installer.exe", "tool_1.0_setup.exe", "ToolSetup-x64.exe".replace("ToolS", "Tool-S")):
            with self.subTest(name=name):
                self.assertEqual(self.kind(name, program()).kind, "installer")

    def test_a_portable_one_packed_like_an_installer_opens(self):
        self.assertEqual(self.kind("tool-portable.exe", program(overlay=b"\xef\xbe\xad\xdeNullsoftInst")).kind, "program")
        self.assertEqual(self.kind("tool-no-installer.exe", program(overlay=b"\xef\xbe\xad\xdeNullsoftInst")).kind, "program")

    def test_what_can_never_run_is_said_in_one_sentence(self):
        old = bytearray(256); old[:2] = b"MZ"; old[0x3C] = 0x80; old[0x80:0x82] = b"NE"
        for name, content in (("old.exe", bytes(old)), ("dos.exe", b"MZ" + bytes(200)),
                              ("driver.exe", program(subsystem=1)), ("part.exe", program(characteristics=0x2022))):
            with self.subTest(name=name):
                found = package.inspect_windows_package(self.make(name, content), 1 << 20)
                supported, words = package.host_supports(found, "x86_64")
                self.assertFalse(supported)
                self.assertIn(name, words)

    def test_console_programs_are_known(self):
        self.assertTrue(self.kind("tool.exe", program(subsystem=3)).console)

    def test_broken_files_never_raise(self):
        whole = program(body=b"x" * 300)
        for length in range(0, len(whole), 7):
            identify.look(self.make("cut.exe", whole[:length] or b"M"))
            identify.icon(self.folder / "cut.exe")


class Words(Files):
    FORBIDDEN = ("relay", "runtime", "wine", "capsule", "prefix", "sandbox", "fex")

    def test_every_answer_is_plain(self):
        for machine in (0x14C, 0x8664, 0xAA64, 0x1C4, 0x200):
            found = package.inspect_windows_package(self.make("tool.exe", program(machine)), 1 << 20)
            for host in ("x86_64", "aarch64", "riscv64"):
                for translated in (False, True):
                    supported, words = package.host_supports(found, host, fex_available=translated)
                    with self.subTest(machine=hex(machine), host=host, translated=translated):
                        self.assertEqual(supported, not words)
                        for word in self.FORBIDDEN:
                            self.assertNotIn(word, words.lower())

    def test_arm_on_intel_says_what_to_look_for(self):
        found = package.inspect_windows_package(self.make("tool.exe", program(0xAA64)), 1 << 20)
        self.assertIn("x64", package.host_supports(found, "x86_64")[1])


class DoubleClick(Files):
    def click(self, name, content, available=True):
        engine = mock.Mock(available=available)
        engine.open_program.return_value = ({"app_id": "a", "name": "A"}, mock.Mock())
        path = self.make(name, content)
        with mock.patch("luma_relay.engine.WineEngine", return_value=engine), mock.patch.object(opening, "_stay"):
            return opening.main_for_open([str(path)]), engine

    def test_a_program_opens_without_a_window_of_ours(self):
        for mode in (0o644, 0o755):
            answer, engine = self.click("My Tool (1).EXE", program())
            (self.folder / "My Tool (1).EXE").chmod(mode)
            self.assertEqual(answer, 0)
            engine.open_program.assert_called_once()

    def test_everything_else_is_valets(self):
        for name, content in (("tool-setup.exe", program()), ("tool.msi", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600)),
                              ("photo.jpg", b"\xff\xd8\xff"), ("start.bat", b"@echo off\r\n")):
            with self.subTest(name=name):
                answer, engine = self.click(name, content)
                self.assertIsNone(answer)
                engine.open_program.assert_not_called()
        self.assertIsNone(self.click("tool.exe", program(), available=False)[0])


class Base(Files):
    def test_the_short_inf_leaves_out_only_the_libraries(self):
        text = "[FakeDllsWin64]\n10,,explorer.exe\n11,,*.msstyles,-\n11,,*\n[Version]\nx=1\n"
        self.make("wine.inf", text.encode())
        with mock.patch.object(base, "WINE_DATA", self.folder):
            base._short_inf(self.folder / "out.inf", "0" * 20, ["comctl32_v6.dll"])
        self.assertEqual((self.folder / "out.inf").read_text(),
                         "[FakeDllsWin64]\n10,,explorer.exe\n11,,comctl32_v6.dll\n[Version]\nx=1\n")

    def test_links_and_what_a_program_brought(self):
        tree, own = self.folder / "wine/x86_64-windows", self.folder / "system32"
        tree.mkdir(parents=True); own.mkdir()
        builtin = bytes(64) + base.BUILTIN + bytes(16)
        (tree / "a.dll").write_bytes(builtin + b"new"); (tree / "msvcp140.dll").write_bytes(builtin)
        (own / "a.dll").write_bytes(builtin + b"old"); (own / "msvcp140.dll").write_bytes(b"brought along")
        with mock.patch.object(base, "wine_runtime_root", return_value=self.folder / "wine"), \
                mock.patch.object(base, "WINE_DATA", self.folder / "none"):
            base._link_unchanged(own, "system32", builtin=True)
            base._link_all(own, "system32")
        self.assertEqual(os.readlink(own / "a.dll"), str(tree / "a.dll"))
        self.assertEqual((own / "msvcp140.dll").read_bytes(), b"brought along")

    def test_registry_values(self):
        text = '[Control Panel\\\\Desktop] 1\n#time=1\n"FontSmoothing"="0"\n\n[Other] 1\n'
        new = prefix_registry.set_values(text, "Control Panel\\Desktop", {"FontSmoothing": '"2"', "New": "dword:00000001"})
        self.assertIn('"FontSmoothing"="2"', new); self.assertIn('"New"=dword:00000001', new)
        self.assertLess(new.index('"New"'), new.index("[Other]"))

    def test_window_name(self):
        self.assertEqual(icons.window_class("C:\\Program Files\\Tool\\Tool.exe"), "tool.exe")
        self.assertEqual(icons.window_class("/shared/1/My Tool.EXE"), "my tool.exe")


if __name__ == "__main__":
    unittest.main()
