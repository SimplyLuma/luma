from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src/luma-relay"), str(ROOT)]

from luma_relay import engine as engines  # noqa: E402
from luma_relay.config import RelayConfig  # noqa: E402
from luma_relay.errors import RelayError  # noqa: E402
from luma_relay.package import inspect_windows_package  # noqa: E402
from tests.unit.test_luma_relay_needs import program  # noqa: E402

NSIS = b"\0\0\0\0\xef\xbe\xad\xdeNullsoftInst" + bytes(40)


class QuietInstallTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.folder / "data")}))
        self.engine = engines.WineEngine(RelayConfig())
        for name, value in {"available": property(lambda _self: True)}.items():
            self.enterContext(mock.patch.object(engines.WineEngine, name, value))
        for name in ("prepare", "_supported", "_start_settings", "_write_launcher"):
            self.enterContext(mock.patch.object(self.engine, name))
        self.enterContext(mock.patch.object(self.engine, "version", return_value="wine-test"))
        self.commands: list[list[str]] = []

    def install(self, content: bytes, answers: list[int], *, leaves: bool = True) -> dict[str, object]:
        # A real name without "setup" in it.
        path = self.folder / "vlc-3.0.24-win64.exe"
        path.write_bytes(content)
        package = inspect_windows_package(path, 1 << 20)
        self.assertEqual(package.suggested_action, "install")

        def run(_root: Path, command: list[str], **_more: object) -> subprocess.CompletedProcess[str]:
            self.commands.append(command)
            return subprocess.CompletedProcess(command, answers.pop(0), "", "")

        found = {"name": "VLC", "executable": "C:\\Program Files\\VLC\\vlc.exe"}
        nothing = RelayError("nothing", "installer-nothing")
        with mock.patch.object(self.engine, "_run", side_effect=run), \
                mock.patch.object(self.engine, "_find_program", side_effect=None if leaves else nothing, return_value=found):
            return self.engine.install(package)

    def test_installs_without_a_question(self) -> None:
        self.assertEqual(self.install(program(machine=0x14C, attached=NSIS), [0])["name"], "VLC")
        self.assertEqual([command[-1] for command in self.commands], ["/S"])

    def test_done_but_wants_a_restart_is_done(self) -> None:
        self.install(program(machine=0x14C, attached=NSIS), [3010 & 0xFF])
        self.assertEqual(len(self.commands), 1)

    def test_shows_the_installer_when_it_fails_without_its_window(self) -> None:
        self.install(program(machine=0x14C, attached=NSIS), [2, 0])
        self.assertEqual([command[-1] for command in self.commands], ["/S", "/source/vlc-3.0.24-win64.exe"])

    def test_says_so_when_both_ways_leave_nothing(self) -> None:
        with self.assertRaises(RelayError) as caught:
            self.install(program(machine=0x14C, attached=NSIS), [0, 0], leaves=False)
        self.assertEqual(caught.exception.code, "installer-nothing")

    def test_an_installer_without_a_quiet_way_opens_its_window_once(self) -> None:
        self.install(program(machine=0x14C, attached=b"InstallShield"), [0])
        self.assertEqual([command[-1] for command in self.commands], ["/source/vlc-3.0.24-win64.exe"])


if __name__ == "__main__":
    unittest.main()
