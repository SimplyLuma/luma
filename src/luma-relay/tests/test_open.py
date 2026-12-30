"""What a Windows file is and what a double click does with it. Nothing is run."""
import os
import re
import struct
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from luma_relay import (base, commands, engine, fonts, icons, identify, inside, look, msi, open as opening, package, prefix, registry,
                        sandbox, session, shortcuts)
from luma_relay.config import load_config
from luma_relay.errors import RelayError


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
                heading, _, rest = words.partition(". ")  # Valet shows the first sentence as its heading
                self.assertLess(len(heading), 50)
                self.assertTrue(rest.endswith("."))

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
    def click(self, name, content, available=True, longer=""):
        relay = mock.Mock(available=available)
        relay.takes_longer.return_value = longer
        relay.open_program.return_value = ({"app_id": "a", "name": "A"}, mock.Mock())
        path = self.make(name, content)
        with mock.patch("luma_relay.engine.WineEngine", return_value=relay), \
                mock.patch.object(opening, "stay"), mock.patch.object(opening.subprocess, "Popen"):
            return opening.main_for_open([str(path)]), relay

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


    def test_the_first_time_is_said_at_once_and_only_then(self):
        for longer, said in (("minute", 1), ("seconds", 1), ("", 0)):
            with mock.patch.object(opening, "say_it_takes_longer", return_value=7) as first:
                self.click("tool.exe", program(), longer=longer)
                self.assertEqual(first.call_count, said)

    def test_the_first_time_says_so_until_there_is_a_window(self):
        with mock.patch.object(opening.on_screen, "windows", return_value={1}):
            now = opening.time.monotonic()
            self.assertTrue(opening._still_opening({1}, now))
            self.assertFalse(opening._still_opening({1}, now - opening.LONGEST_WAIT - 1), "not for ever")
            self.assertFalse(opening._still_opening({2}, now), "a new one is there")
            self.assertTrue(opening._still_opening(None, now), "nobody can tell: some seconds")

    def test_an_error_takes_the_note_away(self):
        with mock.patch.object(opening, "say_it_takes_longer", return_value=7), \
                mock.patch.object(opening, "close_note") as close:
            relay = mock.Mock(available=True); relay.open_program.side_effect = RelayError("no")
            with mock.patch("luma_relay.engine.WineEngine", return_value=relay):
                self.assertIsNone(opening.main_for_open([str(self.make("tool.exe", program()))]))
            close.assert_called_once_with(7)

    def test_cancel_ends_what_is_only_just_starting_and_starts_nothing_more(self):
        import subprocess, threading, time
        relay, noted, starting = mock.Mock(), [], threading.Event()
        relay.takes_longer.return_value = "minute"

        def launch(_app_id):
            process = subprocess.Popen(["/bin/sh", "-c", "sleep 60 & wait"], start_new_session=True)
            starting.set()
            time.sleep(0.3)  # it runs, and nobody has been told yet
            noted.append(process)
            return process
        relay.launch.side_effect = launch
        relay.open_program.side_effect = lambda _package, start: ({}, start("a"))
        with mock.patch.object(opening, "say_it_takes_longer") as said:
            opened = threading.Thread(target=opening.open_and_say, args=(relay, mock.Mock()), daemon=True)
            opened.start()
            starting.wait(5)
            said.call_args.args[2]()
        self.assertEqual(noted[0].wait(5), -9)
        with self.assertRaises(ProcessLookupError):  # what it started too
            for _attempt in range(50):
                os.killpg(noted[0].pid, 0)
                time.sleep(0.1)

        relay.launch.reset_mock()
        relay.open_program.side_effect = lambda _package, start: (said.call_args.args[2](), start("a"))
        with mock.patch.object(opening, "say_it_takes_longer") as said:
            threading.Thread(target=opening.open_and_say, args=(relay, mock.Mock()), daemon=True).start()
            time.sleep(0.3)
        relay.launch.assert_not_called()

    def test_an_installer_gets_the_account_ready_while_its_sheet_is_read(self):
        for ready, begun in ((False, 1), (True, 0)):
            with mock.patch.object(base, "ready", return_value=ready), \
                    mock.patch.object(opening, "_prepare_meanwhile") as meanwhile:
                self.assertIsNone(self.click("tool-setup.exe", program())[0])
                self.assertEqual(meanwhile.call_count, begun)


class Downloads(Files):
    """The folder a Windows program is downloaded to, in the account's language."""
    GENERATOR = Path(__file__).resolve().parents[1] / "systemd/luma-windows-ready-downloads"

    def watched(self, line):
        import subprocess, tempfile
        (self.folder / "user-dirs.dirs").write_text(f'XDG_DESKTOP_DIR="$HOME/Desktop"\n{line}\n')
        out = Path(tempfile.mkdtemp(dir=self.folder))
        subprocess.run(["/bin/sh", str(self.GENERATOR), str(out)], check=True,
                       env={"HOME": "/home/ann", "XDG_CONFIG_HOME": str(self.folder), "PATH": "/usr/bin:/bin"})
        made = out / "luma-windows-ready.path.d/downloads.conf"
        return made.read_text().splitlines() if made.is_file() else []

    def test_each_language(self):
        self.assertEqual(self.watched('XDG_DOWNLOAD_DIR="$HOME/Pobrane rzeczy"'), [
            "[Path]", "PathExistsGlob=%h/Pobrane rzeczy/*.[eE][xX][eE]", "PathExistsGlob=%h/Pobrane rzeczy/*.[mM][sS][iI]"])
        self.assertIn("PathExistsGlob=/data/new/*.[eE][xX][eE]", self.watched('XDG_DOWNLOAD_DIR="/data/new/"'))

    def test_what_is_watched_already_or_cannot_be(self):
        for value in ("$HOME/Downloads", "$HOME/", "$HOME/a*b", "$HOME/50%", "relative"):
            self.assertEqual(self.watched(f'XDG_DOWNLOAD_DIR="{value}"'), [], value)


class Reach(Files):
    """A program sees its own files and the usual folders; never the home folder and never what is hidden."""

    def setUp(self):
        super().setUp()
        self.folder = self.folder.resolve()
        self.home = self.folder / "home/ann"
        for name in ("Downloads", "Documents/.private", ".ssh", ".local/x", ".config", "tools/.git", "Apps"):
            (self.home / name).mkdir(parents=True)
        (self.home / "Documents/.netrc").write_text("secret")
        (self.home / "Documents/link").symlink_to(self.home / ".ssh")
        (self.home / "Documents/.link").symlink_to(self.home / ".ssh")
        self.stick = self.folder / "media/STICK"; self.stick.mkdir(parents=True)
        self.enterContext(mock.patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_DATA_HOME": str(self.folder / "data"), "XDG_RUNTIME_DIR": str(self.folder)}))
        self.enterContext(mock.patch.object(prefix, "person_folders", return_value={
            "Documents": self.home / "Documents", "Downloads": self.home / "Downloads"}))
        real = Path.is_mount
        self.enterContext(mock.patch.object(Path, "is_mount", lambda path: path == self.stick or real(path)))
        self.relay = engine.WineEngine(load_config(self.folder / "none"))
        for name in ("prepare", "launch"):
            self.enterContext(mock.patch.object(engine.WineEngine, name))
        self.enterContext(mock.patch.object(engine.platform, "machine", return_value="x86_64"))
        self.enterContext(mock.patch.object(sandbox.shutil, "which", side_effect=lambda name: "/usr/bin/" + name))

    def open(self, folder, name="tool.exe", body=b""):
        path = folder / name
        path.write_bytes(program(body=body))
        found = package.inspect_windows_package(path, 1 << 20)
        return self.relay.open_program(found)[0]

    def shared(self, manifest):
        """What the sandbox really shows of the computer, besides the system."""
        held = []
        arguments, _environment = sandbox.sandbox_command(
            self.folder / "capsule", ["x"], grants=manifest["grants"], held=held)
        places = [self.really(int(arguments[at + 1])) for at, word in enumerate(arguments) if word == "--bind-fd"]
        self.assertEqual([str(path) for path in places],
                         [arguments[at + 2] for at, word in enumerate(arguments) if word == "--bind-fd"])
        for descriptor in held:
            os.close(descriptor)
        return arguments, places

    @staticmethod
    def really(descriptor):
        """Where an open folder is."""
        if sys.platform == "linux":
            return Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        import fcntl
        return Path(fcntl.fcntl(descriptor, 50, bytes(1024)).split(b"\0", 1)[0].decode())  # F_GETPATH

    def safe(self, manifest):
        arguments, folders = self.shared(manifest)
        for folder in folders:
            self.assertFalse(self.home.is_relative_to(folder), folder)
            self.assertFalse([part for part in folder.parts if part.startswith(".")], folder)
        self.assertNotIn(str(self.home), arguments)
        return arguments, folders

    def test_loose_in_a_place_that_is_not_its_own(self):
        away = self.folder / "elsewhere"; away.mkdir(); away.chmod(0o1777)
        link = self.folder / "link"; link.symlink_to(self.home)
        hidden = self.folder / "hidden-link"; hidden.symlink_to(self.home / ".local/x")
        for body, folder in enumerate((
                self.home, self.home.parent, self.folder, self.home / ".local/x", self.home / "tools/.git", self.stick,
                away, link, hidden, self.home / "Downloads/..", self.home / "Documents/../.local/x")):
            with self.subTest(folder=folder):
                manifest = self.open(folder, body=bytes([body]) * 9)
                _arguments, folders = self.safe(manifest)
                self.assertEqual(folders, [self.home / "Documents", self.home / "Downloads"])
                own = registry.capsule_root(manifest["app_id"]) / "payload"
                self.assertEqual(manifest["executable"], "/relay/payload/tool.exe")
                self.assertEqual([item.name for item in own.iterdir()], ["tool.exe"])
                (folder / "tool.exe").unlink()

    def test_opening_the_file_again_gives_it_its_own_folder_again(self):
        apps = self.home / "Apps"
        manifest = self.open(apps)
        manifest["grants"] = [grant for grant in manifest["grants"] if grant["path"] != str(apps)]
        registry.write_manifest(manifest["app_id"], manifest)  # taken over while its stick was away
        self.assertIn(apps, self.safe(self.open(apps))[1])

    def test_beside_its_own_files(self):
        for body, folder in enumerate((self.home / "Downloads", self.home / "Apps", self.stick / "Tool",
                                       self.home / "Apps/../Apps")):
            folder.mkdir(exist_ok=True)
            manifest = self.open(folder, body=bytes([body + 50]) * 9)
            self.assertEqual(manifest["executable"], str(folder.resolve() / "tool.exe"))
            self.assertIn(folder.resolve(), self.safe(manifest)[1])

    def test_a_folder_inside_a_shared_one_keeps_its_cover(self):
        inside = self.home / "Documents/tool"; (inside / ".git").mkdir(parents=True)
        arguments, folders = self.safe(self.open(inside))
        self.assertEqual(folders, [self.home / "Documents", self.home / "Downloads", inside])
        self.assertGreater(arguments.index(str(inside / ".git")), arguments.index(str(self.home / "Documents")))

    def test_the_folders_of_the_last_nightly_are_still_found(self):
        manifest = self.open(self.home / "Apps")
        registry.write_manifest(manifest["app_id"], {**manifest, "executable": "/shared/1/tool.exe"})
        self.assertEqual(engine.program_place(registry.read_manifest(manifest["app_id"])),
                         str(self.home / "Apps/tool.exe"))
        self.assertEqual(self.open(self.home / "Apps")["executable"], str(self.home / "Apps/tool.exe"))

    def test_hidden_things_in_a_shared_folder_are_covered(self):
        arguments, _folders = self.safe(self.open(self.home / "Downloads"))
        text = " ".join(arguments)
        self.assertIn(f"--tmpfs {self.home}/Documents/.private", text)
        self.assertIn(f"--ro-bind /dev/null {self.home}/Documents/.netrc", text)
        self.assertNotIn(".link", text)

    def test_an_old_or_wrong_grant_is_never_followed(self):
        for path in (self.home, self.home.parent, Path("/"), self.home / ".ssh", self.home / "Documents/link",
                     self.home / "Documents/.."):
            self.assertEqual(self.safe({"grants": [{"path": str(path), "mode": "read-write"}]})[1], [], path)

    def test_nobody_can_share_the_home_folder_by_hand(self):
        manifest = self.open(self.home / "Downloads")
        for path in (self.home, self.home / ".ssh"):
            with self.assertRaises(RelayError):
                self.relay.grant(manifest["app_id"], path, "read-only")

    def test_kept_in_applications(self):
        alone = self.open(self.home / "Apps")
        kept = self.relay.keep(alone["app_id"])
        self.assertEqual(kept["executable"], "/relay/payload/tool.exe")
        self.assertEqual(self.safe(kept)[1], [self.home / "Documents", self.home / "Downloads"])
        (self.home / "Apps/tool.exe").unlink()
        self.assertTrue(self.open(self.home)["kept"])

    def test_kept_from_the_home_folder_after_the_file_is_gone(self):
        manifest = self.open(self.home)
        (self.home / "tool.exe").unlink()
        self.assertTrue(self.relay.keep(manifest["app_id"])["kept"])

    def test_opened_from_another_folder_it_stays_in_applications(self):
        (self.home / "Apps/tool.dll").write_bytes(b"x")
        self.assertEqual(self.relay.keep(self.open(self.home / "Apps")["app_id"])["executable"],
                         str(self.home / "Apps/tool.exe"))
        again = self.open(self.home / "Downloads")
        self.assertTrue(again["kept"])
        self.assertNotIn("NoDisplay", (registry.applications_directory() /
                                       f"org.projectluma.Relay.Windows.{again['app_id']}.desktop").read_text())

    def test_an_installer_sees_only_itself(self):
        arguments, _environment = sandbox.sandbox_command(self.folder / "capsule", ["x"], source=self.home / "s.exe")
        self.assertEqual([word for word in arguments if str(self.home) in word], [str(self.home / "s.exe")])
        self.assertEqual(arguments[arguments.index(str(self.home / "s.exe")) - 1], "--ro-bind")


class Commands(Files):
    def test_a_list_of_commands_runs_in_a_window_that_waits(self):
        path = self.folder / "start here.BAT"; path.write_bytes(b"@echo hi\r\n")
        found = commands.read_commands(path)
        self.assertEqual((found.name, found.console, found.suggested_action), ("start here.BAT", True, "open"))
        self.assertTrue(session._console_script(self.folder, str(path), found.name))
        self.assertIn(b'@call "Z:', (self.folder / "console.cmd").read_bytes())
        session._console_script(self.folder, "/relay/payload/tool.exe", "tool")
        self.assertNotIn(b"call", (self.folder / "console.cmd").read_bytes())
        other = self.folder / "a.txt"; other.write_text("x")
        self.assertRaises(RelayError, commands.read_commands, other)


class Install(Files):
    """Without questions where it works, else the installer's own window."""
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.folder), "XDG_DATA_HOME": str(self.folder / "data")}))
        self.relay = engine.WineEngine(load_config(self.folder / "none"))
        for name in ("prepare", "_supported", "_write_launcher"):
            self.enterContext(mock.patch.object(engine.WineEngine, name))
        self.enterContext(mock.patch.object(engine.WineEngine, "version", return_value="x"))
        self.enterContext(mock.patch.object(engine, "set_up"))
        self.enterContext(mock.patch.object(engine.base, "person_grants", return_value=[]))

    def install(self, answers, *, quiet=("/S",), found=True, **more):
        path = self.folder / "setup.exe"; path.write_bytes(program())
        package_ = replace(package.inspect_windows_package(path, 1 << 20), suggested_action="install")
        commands = []

        def run(_self, _root, command, *_more):
            commands.append(command[-1])
            return answers.pop(0)
        result = {"name": "Ink", "executable": "C:\\ink.exe"} if found else RelayError("nothing", "installer-nothing")
        with mock.patch.object(engine.WineEngine, "_run_installer", run), \
             mock.patch.object(engine.WineEngine, "_find_program", side_effect=[result, result]), \
             mock.patch.object(engine.known, "plan", return_value=engine.known.Plan(quiet, "https://ink.example")):
            try:
                self.relay.install(package_, **more)
            except RelayError as error:
                commands.append(error.code)
        return commands

    def test_ways_to_install(self):
        self.assertEqual(self.install([0]), ["/S"])
        self.assertEqual(self.install([3010 & 0xFF]), ["/S"])
        self.assertEqual(self.install([2, 0]), ["/S", "/source/setup.exe"])
        self.assertEqual(self.install([0], choose=True), ["/source/setup.exe"])
        self.assertEqual(self.install([0], quiet=()), ["/source/setup.exe"])
        self.assertEqual(self.install([0, 0], found=False), ["/S", "/source/setup.exe", "installer-nothing"])
        self.assertEqual(self.install([1, 1]), ["/S", "/source/setup.exe", "installer-stopped"])


class IconFiles(Files):
    def test_an_icon_beside_the_program_or_named_by_its_shortcut(self):
        picture = identify._png(32, 32, [bytes(4 * 32)] * 32)
        ico = b"\0\0\1\0\1\0" + struct.pack("<BBBBHHII", 32, 32, 0, 0, 1, 32, len(picture), 22) + picture
        folder = self.folder / "prefix/drive_c/Ink"; folder.mkdir(parents=True)
        (folder / "ink.exe").write_bytes(program()); (folder / "inkscape.ico").write_bytes(ico)
        (folder / "other.ico").write_bytes(ico)
        ink = inside.File(self.folder / "prefix", "drive_c/Ink/ink.exe")
        places = icons.places(self.folder / "prefix", "", ink)
        self.assertEqual([path.name for path in places], ["ink.exe"])
        (folder / "ink.ico").write_bytes(ico)
        places = icons.places(self.folder / "prefix", "C:\\Ink\\other.ico,0", ink)
        self.assertEqual([path.name for path in places], ["other.ico", "ink.exe", "ink.ico"])
        self.assertEqual(identify.icon(places[0]), (32, picture))


class Versions(Files):
    """One program in Applications, however many versions of it come after each other."""
    MENU = "ProgramData/Microsoft/Windows/Start Menu/Programs/"

    def setUp(self):
        super().setUp()
        self.folder = self.folder.resolve()
        self.enterContext(mock.patch.dict(os.environ, {
            "HOME": str(self.folder), "XDG_DATA_HOME": str(self.folder / "data"), "XDG_CACHE_HOME": str(self.folder / "cache")}))
        self.enterContext(mock.patch.object(engine.WineEngine, "version", return_value="x"))
        self.enterContext(mock.patch.object(engine.WineEngine, "_supported"))
        self.enterContext(mock.patch.object(engine.WineEngine, "prepare"))
        self.enterContext(mock.patch.object(engine, "set_up"))
        self.enterContext(mock.patch.object(engine.base, "person_grants", return_value=[]))
        self.enterContext(mock.patch.object(engine.known, "plan", return_value=engine.known.Plan(("/S",), "https://ink.example")))
        self.relay = engine.WineEngine(load_config(self.folder / "none"))

    def install(self, version, programs, name="Ink", publisher="Ada Ltd"):
        path = self.folder / f"ink-{version}-setup.exe"; path.write_bytes(program(body=version.encode()))
        found = replace(package.inspect_windows_package(path, 1 << 20), suggested_action="install", name=name, publisher=publisher)

        def run(_self, app_id, _command, *_more):
            for title, file in programs.items():
                for place, content in (("Program Files/Ink/" + file, program(subsystem=3 if file == "cli.exe" else 2)),
                                       (self.MENU + title + ".lnk", shortcut("C:\\Program Files\\Ink\\" + file))):
                    target = engine.capsule_root(app_id) / "prefix/drive_c" / place
                    target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(content)
            return 0
        with mock.patch.object(engine.WineEngine, "_run_installer", run):
            return self.relay.install(found)

    def launchers(self):
        return {re.search("^Name=(.*)$", text, re.M)[1]: re.search("^Exec=(.*)$", text, re.M)[1]
                for text in (path.read_text() for path in (self.folder / "data/applications").glob("*.desktop"))}

    def test_every_program_of_an_office_suite_is_there(self):
        app = self.install("1", {"Ink": "ink.exe", "Ink Draw": "draw.exe", "Ink Shell": "cli.exe", "Uninstall Ink": "un.exe"})
        launch = f"/usr/bin/luma-relay launch {app['app_id']}"
        self.assertEqual(self.launchers(), {"Ink": launch, "Ink Draw": launch + " --entry 1"})
        draw = session._entry(app, "1")
        session._write_start(app["app_id"], draw, "entry1")
        self.assertIn("draw.exe", (registry.state_root(app["app_id"]) / "run/start-entry1").read_text())
        with self.assertRaises(RelayError):
            session._entry(app, "7")
        self.relay.remove(app["app_id"])
        self.assertEqual(self.launchers(), {})

    def test_a_new_version_takes_the_place_of_the_old(self):
        old = self.install("1", {"Ink": "ink.exe", "Ink Draw": "draw.exe"})
        self.relay.set_network(old["app_id"], False)
        root = engine.capsule_root(old["app_id"])
        (root / "prefix/drive_c" / (self.MENU + "Ink Draw.lnk")).unlink()
        new = self.install("2", {"Ink": "ink.exe"})
        self.assertEqual(new["app_id"], old["app_id"])
        self.assertFalse(new["network"], "what the person set stays")
        self.assertEqual(list(self.launchers()), ["Ink"])
        self.assertNotEqual(self.install("3", {"Pen": "pen.exe"}, name="Pen")["app_id"], old["app_id"])

    def test_a_maker_who_gives_no_name_is_nobody_else(self):
        one, two = (self.install(version, {"Ink": "ink.exe"}, publisher="") for version in "12")
        self.assertEqual(one["app_id"], two["app_id"])
        self.assertNotEqual(self.install("3", {"Ink": "ink.exe"})["app_id"], one["app_id"])

    def test_not_while_the_old_version_is_open(self):
        old = self.install("1", {"Ink": "ink.exe"})
        lock = session._claim(old["app_id"])
        with self.assertRaisesRegex(RelayError, "Ink is open"):
            self.install("2", {"Ink": "ink.exe"})
        lock.close()
        self.install("2", {"Ink": "ink.exe"})


def msi_file(subject, author):
    """The smallest .msi with a summary: header, table, directory, small table, small streams."""
    texts = {3: subject.encode() + b"\0", 4: author.encode() + b"\0"}
    body, index = b"", b""
    for key, text in texts.items():
        index += struct.pack("<II", key, 8 + 8 * len(texts) + len(body))
        value = struct.pack("<II", 30, len(text)) + text
        body += value + bytes(-len(value) % 4)
    section = struct.pack("<II", 8 + len(index) + len(body), len(texts)) + index + body
    stream = struct.pack("<HHI16sI16sI", 0xFFFE, 0, 2, bytes(16), 1, bytes(16), 48) + section
    small = -(-len(stream) // 64)

    def entry(name, kind, start, size):
        raw = name.encode("utf-16-le") + b"\0\0"
        return raw.ljust(64, b"\0") + struct.pack("<HBB", len(raw), kind, 1) + bytes(48) + struct.pack("<III", start, size, 0)
    end, free = 0xFFFFFFFE, 0xFFFFFFFF
    head = msi.MAGIC + bytes(16) + struct.pack("<HHHHH", 62, 3, 0xFFFE, 9, 6) + bytes(10)
    head += struct.pack("<8I", 1, 1, 0, 4096, 2, 1, end, 0) + struct.pack("<109I", 0, *[free] * 108)
    table = struct.pack("<128I", 0xFFFFFFFD, end, end, end, *[free] * 124)
    folder = entry("Root Entry", 5, 3, small * 64) + entry(msi.SUMMARY, 2, 0, len(stream)) + bytes(256)
    chain = struct.pack("<128I", *range(1, small), end, *[free] * (128 - small))
    return head + table + folder + chain + stream.ljust(512, b"\0")


class Msi(Files):
    def test_name_version_and_maker(self):
        for subject, expected in (("7-Zip (x64 edition) Package", ("7-Zip", "")), ("Tool release 0.85 installer", ("Tool", "0.85")),
                                  ("Blank Project Template", ("7z2606", "")), ("Setup", ("7z2606", ""))):
            found = package.inspect_windows_package(self.make("7z2606-x64.msi", msi_file(subject, "Ann (MSI installer)")), 1 << 20)
            self.assertEqual(((found.name, found.version), found.publisher), (expected, "Ann"))
            self.assertEqual(found.suggested_action, "install")

    def test_a_damaged_one_never_raises(self):
        whole = msi_file("Tool", "Ann")
        for at in range(24, len(whole), 5):
            broken = bytearray(whole)
            broken[at:at + 4] = b"\xf0\xff\xff\x7f"
            msi.describe(self.make("broken.msi", bytes(broken)))
            msi.describe(self.make("short.msi", whole[:at]))


def shortcut(target, arguments=""):
    """A Windows shortcut as installers write them."""
    path = target.encode("cp1252") + b"\0"
    info = struct.pack("<7I", 0x1C + len(path) + 1, 0x1C, 1, 0, 0x1C, 0, 0x1C + len(path)) + path + b"\0"
    texts = struct.pack("<H", len(arguments)) + arguments.encode("utf-16-le") if arguments else b""
    flags = 0x2 | 0x80 | (0x20 if arguments else 0)
    return shortcuts.LINK_MAGIC + struct.pack("<I", flags) + bytes(52) + info + texts


class Installed(Files):
    """What an installer left becomes one app, with the name it gave itself."""

    def found(self, filename="7z2606-x64.exe", name="7-Zip"):
        wanted = mock.Mock(suggested_action="install", filename=filename)
        wanted.name = name
        return engine.WineEngine(mock.Mock())._find_program(self.folder, wanted)

    def put(self, path, content):
        path = self.folder / "prefix/drive_c" / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def test_the_start_menu_names_it(self):
        menu = "ProgramData/Microsoft/Windows/Start Menu/Programs/7-Zip/"
        self.put("Program Files/7-Zip/7zFM.exe", program()); self.put("Program Files/7-Zip/Uninstall.exe", program())
        self.put(menu + "7-Zip File Manager.lnk", shortcut("C:\\Program Files\\7-Zip\\7zFM.exe", '-a "b c"'))
        self.put(menu + "7-Zip Help.lnk", shortcut("C:\\Program Files\\7-Zip\\7-zip.chm"))
        self.put(menu + "Uninstall.lnk", shortcut("C:\\Program Files\\7-Zip\\Uninstall.exe"))
        self.assertEqual(self.found(), {"name": "7-Zip File Manager", "arguments": '-a "b c"',
                                        "executable": "C:\\Program Files\\7-Zip\\7zFM.exe", "icon": "", "others": []})
        self.assertEqual(session.split_arguments('-a "b c"'), ["-a", "b c"])
        # Wine writes the zero at the end of a shortcut's text as part of it; a command line can't have one.
        self.assertEqual(session.split_arguments("\0"), [])
        self.assertEqual(session._working_folder(self.folder, "C:\\Program Files\\7-Zip\\7zFM.exe"),
                         "/relay/prefix/drive_c/Program Files/7-Zip")

    def test_without_one_the_program_with_a_window_is_meant(self):
        self.put("Program Files/7-Zip/7z.exe", program(subsystem=3)); self.put("Program Files/7-Zip/7zFM.exe", program())
        self.put("Program Files/Internet Explorer/iexplore.exe", program())
        self.assertEqual(self.found()["executable"], "C:\\Program Files\\7-Zip\\7zFM.exe")

    def test_nothing_left_is_said(self):
        with self.assertRaises(RelayError):
            self.found()

    def test_a_second_start_goes_to_the_first(self):
        self.enterContext(mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.folder)}))
        name = "tool-123456789abc"
        lock = session._claim(name)
        reader = os.open(registry.state_root(name) / "run/again", os.O_RDONLY | os.O_NONBLOCK)
        self.assertIsNone(session._claim(name))
        self.assertEqual(os.read(reader, 9), b"main\n")
        self.assertIsNone(session._claim(name, "entry2"), "another program of the same application")
        self.assertEqual(os.read(reader, 9), b"entry2\n")
        os.close(reader); lock.close()
        session._claim(name).close()


class Fonts(Files):
    def test_only_the_sizes_for_smoothing_change(self):
        font = b"\0\1\0\0" + struct.pack(">HHHH", 1, 0, 0, 0) + struct.pack(">4sIII", b"gasp", 0, 28, 16) + \
            struct.pack(">HH6H", 0, 3, 8, 2, 17, 1, 65535, 3) + b"glyphs"
        smooth = fonts.smoothed(font)
        self.assertEqual(struct.unpack_from(">HH6H", smooth, 28), (0, 3, 8, 3, 17, 3, 65535, 3))
        self.assertEqual((smooth[:28], smooth[44:]), (font[:28], font[44:]))
        self.assertIsNone(fonts.smoothed(smooth))
        for length in range(len(font)):
            fonts.smoothed(font[:length])

    def test_the_typeface_and_what_stands_behind_it(self):
        font = b"\0\1\0\0" + struct.pack(">H", 1) + bytes(6) + struct.pack(">4sIII", b"name", 0, 28, 18)
        names = "Tahoma".encode("utf-16-be") + b"Tahoma"
        self.assertEqual(fonts.renamed(font + names + b"Tahoma", "Tahoma", fonts.BEHIND),
                         font + fonts.BEHIND.encode("utf-16-be") + fonts.BEHIND.encode() + b"Tahoma")
        self.assertEqual(len(fonts.BEHIND), len("Tahoma"))
        value = bytes(int(part, 16) for part in fonts.links()[fonts.TYPEFACE].removeprefix("hex(7):").split(","))
        self.assertEqual(value.decode("utf-16-le").split("\0")[:2],
                         ["tahoma.ttf,LumaFb", "LiberationSans-Regular.ttf,Liberation Sans"])

    def test_directwrite_finds_the_typeface_by_every_name_programs_ask_for(self):
        faces, prefix_ = self.folder / "faces", self.folder / "prefix"
        faces.mkdir(); prefix_.mkdir()
        for name in ("user.reg", "system.reg"):
            (prefix_ / name).write_text("WINE REGISTRY Version 2\n", encoding="utf-8")
        (faces / "FigtreeUI-Regular.ttf").touch()
        with mock.patch.object(fonts, "FACES", faces), mock.patch.object(look, "display_scale", return_value=1.0):
            look.set_up(prefix_, [])
        fonts_list = (prefix_ / "system.reg").read_text(encoding="utf-8")
        self.assertIn('"Figtree UI (TrueType)"="FigtreeUI-Regular.ttf"', fonts_list)
        self.assertIn('"Figtree UI Bold Italic (TrueType)"="FigtreeUI-BoldItalic.ttf"', fonts_list)
        replaced = (prefix_ / "user.reg").read_text(encoding="utf-8").split(r"[Software\\Wine\\Fonts\\Replacements]")[1]
        for name in ("Tahoma", "Arial", "Segoe UI"):
            self.assertIn(f'"{name}"="{fonts.SUBSTITUTES[name]}"', replaced)
        # Squirrel, which installs Discord and Slack, reads a value of this key without asking whether it is there.
        self.assertIn(r"\\CurrentVersion\\TrayNotify]", (prefix_ / "user.reg").read_text(encoding="utf-8"))

    def test_a_program_sees_the_copies_and_nothing_else_changes(self):
        wine, liberation = self.folder / "wine", self.folder / "fonts"
        (liberation / "liberation-sans-fonts").mkdir(parents=True); wine.mkdir()
        font = b"\0\1\0\0" + struct.pack(">HHHH", 1, 0, 0, 0) + struct.pack(">4sIII", b"gasp", 0, 28, 8) + \
            struct.pack(">HHHH", 0, 1, 65535, 1)
        for path in (wine / "tahoma.ttf", wine / "arial.ttf", wine / "marlett.ttf", wine / "sserife.fon",
                     liberation / "liberation-sans-fonts/LiberationSans-Regular.ttf"):
            path.write_bytes(font)
        with mock.patch.object(fonts, "WINE_FONTS", wine), mock.patch.object(fonts, "LIBERATION", liberation), \
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.folder / "data")}):
            words, again = fonts.mounts(), fonts.mounts()
        self.assertEqual(words, again)
        shown = dict(zip(words[2::3], words[1::3]))
        self.assertEqual(shown[str(wine / "arial.ttf")], "/dev/null")
        self.assertEqual(shown[str(wine / "sserife.fon")], "/dev/null")
        self.assertNotIn(str(wine / "marlett.ttf"), shown)
        self.assertEqual(Path(shown[str(wine / "tahoma.ttf")]).read_bytes()[-2:], b"\0\3")
        self.assertEqual((wine / "tahoma.ttf").read_bytes(), font)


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
            with inside.enter(self.folder, "system32") as folder:
                base._link_unchanged(folder, "system32", builtin=True)
                base._link_all(folder, "system32")
        self.assertEqual(os.readlink(own / "a.dll"), str(tree / "a.dll"))
        self.assertEqual((own / "msvcp140.dll").read_bytes(), b"brought along")

    def test_an_environment_of_another_wine_is_brought_up_to_date_out_of_sight(self):
        root, stamp = self.folder / "app", self.folder / "base/one"
        (root / "prefix").mkdir(parents=True); stamp.mkdir(parents=True)
        (stamp / "wine.inf").write_text("x"); os.utime(stamp / "wine.inf", (1234, 1234))
        with mock.patch.object(base, "_bases", return_value=self.folder / "base"), \
                mock.patch.object(base, "version", return_value="one"), mock.patch.object(base, "available", return_value=True), \
                mock.patch.object(base, "_settle") as settle:
            self.assertFalse(base.outdated(root))  # nothing there yet
            (root / "prefix/system.reg").write_text(""); (root / "prefix/.luma-base").write_text("one\n")
            self.assertTrue(base.outdated(root))
            base.update(root); settle.assert_called_once()
            (root / "prefix/.update-timestamp").write_text("1234\n")
            self.assertFalse(base.outdated(root))
            base.update(root); settle.assert_called_once()

    def test_side_by_side_links_of_another_wine_are_replaced(self):
        new = self.folder / "base/new/prefix/drive_c/windows/winsxs/arm64_msxml3"
        prefix_ = self.folder / "app/prefix"
        old = prefix_ / "drive_c/windows/winsxs/arm64_msxml3"
        new.mkdir(parents=True); old.mkdir(parents=True)
        (new / "msxml3.dll").symlink_to("/usr/new"); (old / "msxml3.dll").symlink_to("/usr/old")
        (prefix_ / "system.reg").write_text(""); (prefix_ / ".luma-base").write_text("old\n")
        with mock.patch.object(base, "ensure", return_value=self.folder / "base/new"), \
                mock.patch.object(base, "wine_runtime_root", return_value=None):
            base.refresh(self.folder / "app")
        self.assertEqual(os.readlink(old / "msxml3.dll"), "/usr/new")

    def test_registry_values(self):
        text = '[Control Panel\\\\Desktop] 1\n#time=1\n"FontSmoothing"="0"\n\n[Other] 1\n'
        new = prefix.set_values(text, "Control Panel\\Desktop", {"FontSmoothing": '"2"', "New": "dword:00000001"})
        self.assertIn('"FontSmoothing"="2"', new); self.assertIn('"New"=dword:00000001', new)
        self.assertLess(new.index('"New"'), new.index("[Other]"))

    def test_window_name(self):
        self.assertEqual(icons.window_class("C:\\Program Files\\Tool\\Tool.exe"), "tool.exe")
        self.assertEqual(icons.window_class("/shared/1/My Tool.EXE"), "my tool.exe")


if __name__ == "__main__":
    unittest.main()
