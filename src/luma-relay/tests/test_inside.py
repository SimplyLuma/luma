"""What a program leaves in its own folder reaches nothing outside of it. Nothing of Windows is run."""
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
from test_open import program, shortcut

from luma_relay import base, engine, fonts, icons, identify, inside, look, package, prefix, registry, sandbox, session, shortcuts
from luma_relay.config import RelayConfig
from luma_relay.errors import RelayError

ID = "tool-123456789abc"
WHICH = shutil.which


def can_sandbox():
    if not WHICH("bwrap"):
        return False
    return subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink",
                           "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "/bin/true"],
                          capture_output=True, check=False).returncode == 0


class Home(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.top = Path(temporary.name).resolve()
        self.home = self.top / "home/ann"
        for name in ("Documents", "Downloads", "Projects", ".ssh"):
            (self.home / name).mkdir(parents=True)
        self.secret = self.home / ".ssh/key"; self.secret.write_text("SECRET")
        (self.home / "Projects/plan.txt").write_text("SECRET")
        self.data = self.top / "data"
        self.enterContext(mock.patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_DATA_HOME": str(self.data), "XDG_RUNTIME_DIR": str(self.top / "none"),
            "XDG_CACHE_HOME": str(self.top / "cache")}))
        self.enterContext(mock.patch.object(base, "usual_folders", return_value=[
            self.home / "Documents", self.home / "Downloads"]))
        self.enterContext(mock.patch.object(sandbox.shutil, "which", side_effect=lambda name: "/usr/bin/" + name))
        self.enterContext(mock.patch.object(engine.platform, "machine", return_value="x86_64"))
        self.enterContext(mock.patch.object(look, "display_scale", return_value=1.0))
        self.relay = engine.WineEngine(RelayConfig(notifications_default=False))
        self.root = registry.capsule_root(ID)
        for name in ("prefix/dosdevices", "prefix/drive_c/windows/system32", "payload", "cache"):
            (self.root / name).mkdir(parents=True)
        for name in ("user.reg", "system.reg"):
            (self.root / "prefix" / name).write_text("WINE REGISTRY Version 2\n")
        (self.root / "prefix/.luma-initialized").write_text("schema=1\n")

    def record(self, **values):
        record = {"name": "Tool", "engine": "wine", "platform": "windows", "executable": "C:\\Tool\\tool.exe",
                  "grants": base.person_grants(), "notifications": False, "network": True, **values}
        registry.write_manifest(ID, record)
        return record

    def plant(self, name, target):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        path.symlink_to(target)

    def outside(self):
        """Everything of the person: names and contents."""
        return {str(path): path.read_bytes() if path.is_file() else b"" for path in sorted(self.home.rglob("*"))}

    def inside(self):
        """Everything the program can read in its folder."""
        return b"".join(path.read_bytes() for path in self.root.rglob("*") if path.is_file() and not path.is_symlink())

    def start(self):
        """One start; the words given to the sandbox, None when it was refused."""
        with mock.patch.object(session.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            try:
                session.run(ID)
            except RelayError:
                return None
        return run.call_args.args[0]


class Listing(Home):
    def test_it_shows_what_came_since_the_last_time(self):
        """Failed only on Btrfs, which is what people have."""
        with inside.enter(self.root, "cache") as folder:
            folder.write("a", b"")
            self.assertEqual(folder.names(), ["a"])
            folder.link("a", "/usr"); folder.link("b", "/usr")
            self.assertEqual(sorted(folder.names()), ["a", "b"])


class Start(Home):
    def test_links_are_not_followed(self):
        self.record(console=True, executable="/relay/payload/tool.exe")
        planted = ("manifest.json", "run/lock", "run/again", "run/console.cmd", "run", "logs/last-start.log",
                   "logs/last-start.json", "logs", "run/start-main", "prefix/user.reg", "prefix/system.reg", "prefix/.user.reg.luma",
                   "prefix/.system.reg.luma", "prefix/.luma-base", "prefix/.update-timestamp", "prefix/dosdevices",
                   "prefix", "payload", "cache")
        kept = self.top / "kept"; shutil.copytree(self.root, kept, symlinks=True)
        for name in planted:
            for target in (self.secret, self.home / ".ssh", self.home / ".profile"):
                with self.subTest(name=name, target=target.name):
                    shutil.rmtree(self.root); shutil.copytree(kept, self.root, symlinks=True)
                    before = self.outside()
                    self.plant(name, target)
                    words = self.start()
                    self.assertEqual(self.outside(), before)
                    self.assertNotIn(b"SECRET", self.inside())
                    if name in ("prefix", "payload", "cache") and target.is_dir():
                        self.assertIsNone(words)

    def test_a_pipe_does_not_hold_it_up(self):
        self.record()
        for name in ("prefix/user.reg", "prefix/.luma-base", "prefix/.update-timestamp"):
            (self.root / name).unlink(missing_ok=True)
            os.mkfifo(self.root / name)
        self.assertIsNotNone(self.start())

    def test_the_program_cannot_change_what_it_may_see(self):
        self.record(grants=[])
        stolen = {"schema": 1, "app_id": ID, "name": "Tool", "executable": "C:\\Tool\\tool.exe", "notifications": False,
                  "grants": [{"path": str(self.home / "Projects"), "mode": "read-write"}]}
        (self.root / "manifest.json").write_text(json.dumps(stolen))
        self.assertEqual(registry.read_manifest(ID)["grants"], [])
        self.assertEqual([item["grants"] for item in registry.list_manifests()], [[]])
        self.assertNotIn("bind-fd", " ".join(self.start()))

    def test_only_its_own_parts_are_writable(self):
        self.record()
        words = self.start()
        writable = [(words[at + 1], words[at + 2]) for at, word in enumerate(words)
                    if word == "--bind" and words[at + 1].startswith(str(self.data))]
        self.assertEqual(writable, [(str(self.root / name), f"/relay/{name}") for name in ("prefix", "payload", "cache")])
        self.assertIn(f"--ro-bind {self.root} /relay", " ".join(words))

    def test_the_session_of_the_person_is_never_shared(self):
        for place in ("/run/user", f"/run/user/{os.getuid()}", f"/run/user/{os.getuid()}/systemd", "/etc", "/dev"):
            self.assertFalse(base._allowed(Path(place)), place)
        self.assertTrue(base._allowed(Path("/run/media/ann/STICK/Tool")))

    def test_a_shared_folder_that_became_a_link(self):
        tool = self.home / "Downloads/Tool"; tool.mkdir()
        grant = [{"path": str(tool), "mode": "read-write"}]
        def shared():
            held = []
            sandbox.sandbox_command(self.root, ["x"], grants=grant, held=held)
            for descriptor in held: os.close(descriptor)
            return len(held)
        self.assertEqual(shared(), 1)
        # A program with the Downloads folder can do this ...
        tool.rmdir(); tool.symlink_to(self.home / "Projects")
        self.assertEqual(shared(), 0)
        # ... and only the person this.
        grant[0]["path"] = str(self.home / "Downloads")
        shutil.rmtree(self.home / "Downloads"); (self.home / "Downloads").symlink_to(self.home / "Projects")
        self.assertEqual(shared(), 1)


class Wine(Home):
    """Our own work on an environment when Wine was updated or an installer runs."""

    def setUp(self):
        super().setUp()
        tree = self.top / "wine/x86_64-windows"; tree.mkdir(parents=True)
        self.builtin = bytes(64) + base.BUILTIN + bytes(16)
        for name in ("a.dll", "msvcp140.dll"):
            (tree / name).write_bytes(self.builtin)
        made = self.top / "base"
        (made / "prefix/drive_c/windows/winsxs/part").mkdir(parents=True)
        (made / "prefix/drive_c/windows/winsxs/part/b.dll").write_bytes(b"new")
        for name, value in (("ensure", made), ("available", True), ("ready", True)):
            self.enterContext(mock.patch.object(base, name, return_value=value))
        self.enterContext(mock.patch.object(base, "wine_runtime_root", return_value=self.top / "wine"))
        self.enterContext(mock.patch.object(base, "WINE_DATA", self.top / "none"))
        self.system = self.root / "prefix/drive_c/windows/system32"
        self.sxs = self.root / "prefix/drive_c/windows/winsxs"

    def work(self):
        before = self.outside()
        for step in (base.refresh, base.open_for_installer, base.close_after_installer, base.refresh):
            try:
                step(self.root)
            except (OSError, RelayError):
                pass
        self.assertEqual(self.outside(), before)
        self.assertNotIn(b"SECRET", self.inside())

    def test_the_usual_way(self):
        self.work()
        self.assertTrue((self.system / "a.dll").is_symlink())
        self.assertEqual((self.sxs / "part/b.dll").read_bytes(), b"new")
        base.open_for_installer(self.root)
        self.assertFalse((self.system / "msvcp140.dll").is_symlink())

    def test_what_answers_for_powershell(self):
        ours = self.top / "powershell.exe"; ours.write_bytes(b"ours")
        self.enterContext(mock.patch.object(base, "POWERSHELL", ours))
        listed = "[Software\\\\Explorer\\\\Desktop\\\\Namespace\\\\{9D20AAE8-0625-44B0-9CA7-71889C2254D9}] 1\n@=\"/\"\n"
        registry_file = self.root / "prefix/system.reg"
        registry_file.write_text(registry_file.read_text() + listed)
        self.plant("prefix/drive_c/windows/system32/WindowsPowerShell/v1.0/powershell.exe", self.secret)
        base._tidy(self.root)
        self.assertEqual(os.readlink(self.system / "WindowsPowerShell/v1.0/powershell.exe"), str(ours))
        self.assertNotIn("9D20AAE8", registry_file.read_text())
        self.plant("prefix/system.reg", self.secret)
        with self.assertRaises(OSError):
            base._tidy(self.root)
        self.assertEqual(self.secret.read_text(), "SECRET")
        self.work()

    def test_copies_of_what_the_system_has_become_links(self):
        self.sxs.joinpath("part").mkdir(parents=True)
        (self.sxs / "part/other-name.dll").write_bytes(self.builtin); (self.sxs / "part/own.dll").write_bytes(b"own")
        base.link_copies(self.root / "prefix/drive_c/windows")
        self.assertEqual(os.readlink(self.sxs / "part/other-name.dll"), str(self.top / "wine/x86_64-windows/a.dll"))
        self.assertFalse((self.sxs / "part/own.dll").is_symlink())

    def test_a_copy_that_was_cut_short_is_made_again(self):
        new = self.top / "data/new"; (new / "prefix").mkdir(parents=True)
        (new / "prefix/.luma-copying").write_bytes(b""); (new / "prefix/half").write_bytes(b"")
        self.assertTrue(base.create(new))
        self.assertEqual({path.name for path in (new / "prefix").iterdir()}, {"drive_c", base.INITIALIZED})
        self.assertFalse(base.create(new))

    def test_the_one_that_came_with_the_system_needs_no_look_at_every_library(self):
        shipped, making = self.top / "shipped", self.top / "making"
        shipped.mkdir()
        for name, text in (("system.reg", "x"), ("wine.inf", "whole"), (base.SHORT_INF, "short")):
            (shipped / name).write_text(text)
        for first in (True, False):
            making.mkdir()
            with mock.patch.object(base, "SHIPPED", shipped), \
                    mock.patch.object(base, "_registered", side_effect=AssertionError if first else None, return_value=[]), \
                    mock.patch.object(base, "WINE_DATA", shipped):
                (shipped / base.MADE_FOR).write_text(base.version())
                base._make(making, base.version())
            inf = making / "wine.inf"
            self.assertEqual(inf.read_text().strip(), "short" if first else "whole")
            self.assertEqual((making / "prefix/.update-timestamp").read_text().strip(), str(int(inf.stat().st_mtime)))
            self.assertFalse((making / "prefix" / base.SHORT_INF).exists())
            shutil.rmtree(making); (shipped / base.SHORT_INF).unlink(missing_ok=True)

    def test_links_to_files(self):
        (self.sxs / "part").mkdir(parents=True)
        for name in ("winsxs/part/b.dll", "system32/msvcp140.dll", "system32/.msvcp140.dll.luma-copy"):
            self.plant(f"prefix/drive_c/windows/{name}", self.secret)
        self.plant("prefix/.luma-base", self.secret)
        self.work()

    def test_links_to_folders(self):
        for name in ("winsxs/part", "winsxs", "system32/WindowsPowerShell/v1.0", "system32/WindowsPowerShell", "system32", ""):
            with self.subTest(name=name):
                self.plant(f"prefix/drive_c/windows/{name}".rstrip("/"), self.home / "Projects")
                self.work()

    def test_registry_and_drives(self):
        self.plant("prefix/user.reg", self.secret)
        self.plant("prefix/.system.reg.luma", self.home / ".profile")
        grants = [*base.person_grants(), {"path": str(self.home / "Projects"), "mode": "read-only"}]
        faces = self.top / "faces"; faces.mkdir(); (faces / "face.ttf").write_bytes(b"x")
        self.enterContext(mock.patch.object(fonts, "FACES", faces))
        before = self.outside()
        look.set_up(self.root / "prefix", grants)
        self.assertTrue((self.root / "prefix/drive_c/windows/Fonts/face.ttf").is_symlink())
        self.assertTrue((self.root / "prefix/dosdevices/d:").is_symlink())
        self.assertEqual(self.outside(), before)
        user = f"prefix/drive_c/users/{prefix.person_name()}"
        (self.root / user / "Favorites").mkdir(parents=True)
        self.plant(f"{user}/Favorites/Downloads", self.secret)
        self.enterContext(mock.patch.object(prefix, "person_folders", return_value={
            name: self.home / name for name in ("Documents", "Downloads")}))
        look.set_up(self.root / "prefix", grants)
        prefix.set_folders(self.root / "prefix", grants)
        self.assertEqual({path.name: os.readlink(path) for path in (self.root / user / "Favorites").iterdir()},
                         {name: str(self.home / name) for name in ("Documents", "Downloads")})
        for name in ("prefix/dosdevices", f"{user}/Favorites", user, "prefix/drive_c/users",
                     "prefix/drive_c/windows/Fonts"):
            with self.subTest(name=name):
                self.plant(name, self.home / "Projects")
                try:
                    look.set_up(self.root / "prefix", grants)
                except OSError:
                    pass
                try:
                    prefix.set_folders(self.root / "prefix", grants)
                except OSError:
                    pass
                self.assertEqual(self.outside(), before)
                (self.root / name).unlink()
        self.assertNotIn(b"SECRET", self.inside())


class Files(Home):
    """Copies into the program's folder, and what is taken out of it."""

    def package(self, name="tool.exe"):
        path = self.home / "Downloads" / name
        path.write_bytes(program())
        return package.inspect_windows_package(path, 1 << 20)

    def test_a_copy_goes_nowhere_else(self):
        found = self.package()
        for name, target in (("payload/tool.exe", self.secret), ("payload", self.home / "Projects")):
            with self.subTest(name=name):
                self.plant(name, target)
                before = self.outside()
                self.record(executable="/shared/1/tool.exe", source_path=found.path)
                for step in (lambda: self.relay._stage(found, self.root), lambda: self.relay.keep(ID)):
                    try:
                        step()
                    except (RelayError, OSError):
                        pass
                self.assertEqual(self.outside(), before)

    def test_keep_takes_only_a_file(self):
        self.record(executable="/shared/1/tool.exe", source_path=str(self.home / "Downloads/tool.exe"))
        (self.home / "Downloads/tool.exe").symlink_to(self.secret)
        with self.assertRaises(RelayError):
            self.relay.keep(ID)
        self.assertNotIn(b"SECRET", self.inside())

    def test_an_installer_cannot_be_swapped_while_it_waits(self):
        (self.home / "Downloads/setup.exe").write_bytes(program())
        found = package.inspect_windows_package(self.home / "Downloads/setup.exe", 1 << 20)
        self.root.rename(self.root.with_name(engine._app_id(found))); self.root = self.root.with_name(engine._app_id(found))
        given = []

        def prepared(*_arguments, **_more):  # something in the environment runs now
            self.plant(f"payload/{found.filename}", self.home)

        def run(_self, _app_id, _command, source, _network):
            given.append((source.is_symlink(), source.read_bytes() == program()))
            return 1
        names = [name for name in ("prepare", "_initialize") if hasattr(engine.WineEngine, name)]
        with mock.patch.object(engine.WineEngine, names[0], prepared), \
                mock.patch.object(engine.WineEngine, "_run_installer", run), mock.patch.object(engine.WineEngine, "_supported", create=True), \
                mock.patch.object(engine, "host_supports", return_value=(True, "")), \
                mock.patch.object(engine.WineEngine, "version", return_value="x"), self.assertRaises(RelayError):
            self.relay.install(found)
        self.assertTrue(given); self.assertEqual(set(given), {(False, True)})
        self.assertEqual(os.listdir(registry.state_root(self.root.name) / "setup"), [])

    def test_a_program_that_is_open_is_closed_before_it_is_removed(self):
        self.record()
        lock = registry.lock(ID)
        threading.Timer(0.5, lock.close).start()
        began = time.monotonic()
        with mock.patch.object(engine.WineEngine, "_run", return_value=subprocess.CompletedProcess([], 0)):
            self.relay.remove(ID)
        self.assertGreater(time.monotonic() - began, 0.4)
        self.assertFalse(self.root.exists())

    def launcher(self):
        path = self.relay._write_launcher(registry.read_manifest(ID))
        return path.read_text().splitlines()

    def test_names_stay_on_their_line(self):
        self.record(name="Tool\nExec=/bin/false\r\u2028X=1", icon="a\nExec=/bin/false",
                    executable="C:\\Tool\\t\nExec=/bin/false\nx.exe")
        lines = self.launcher()
        self.assertEqual([line for line in lines if line.startswith("Exec=")], [f"Exec=/usr/bin/luma-relay launch {ID}"])
        self.assertEqual(len(lines), 13)

    def menu(self, name, target, content=None):
        drive = self.root / "prefix/drive_c"
        path = drive / "ProgramData/Microsoft/Windows/Start Menu/Programs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(shortcut(target))
        if content is not None:
            file = drive.joinpath(*target[3:].split("\\")); file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)

    def test_start_menu(self):
        self.menu("Good.lnk", "C:\\Tool\\tool.exe", program())
        self.menu("Bad.lnk", "C:\\Tool\\t\nExec=x\n.exe", program())
        self.menu("Up.lnk", "C:\\..\\..\\tool.exe")
        self.plant("prefix/drive_c/away", self.home / "Projects")
        (self.home / "Projects/x.exe").write_bytes(program())
        self.menu("Away.lnk", "C:\\away\\x.exe")
        self.plant("prefix/drive_c/users", self.home)
        self.assertEqual([item["name"] for item in shortcuts.start_menu_programs(self.root / "prefix")], ["Good"])

    def test_more_programs_and_their_icons_come_from_inside(self):
        picture = identify._png(16, 16, [bytes(64)] * 16)
        ico = b"\0\0\1\0\1\0" + struct.pack("<BBBBHHII", 16, 16, 0, 0, 1, 32, len(picture), 22) + picture
        prefix_ = self.root / "prefix"
        for name in ("one", "two", "three"):
            self.menu(f"{name}.lnk", f"C:\\Tool\\{name}.exe", program())
        tool = prefix_ / "drive_c/Tool"
        (self.home / "Projects/one.ico").write_bytes(ico)
        (tool / "one.ico").symlink_to(self.home / "Projects/one.ico"); os.mkfifo(tool / "two.ico")
        (tool / "three.ico").write_bytes(ico)
        others = [{"name": f"{name}\nExec=x", "executable": f"C:\\Tool\\{name}.exe", "icon": icon} for name, icon in (
            ("one", ""), ("two", "C:\\Tool\\two.ico"), ("three", ""))]
        self.plant("prefix/drive_c/away", self.home / "Projects")
        (self.home / "Projects/x.exe").write_bytes(program())
        others += [{"name": "Away", "executable": "C:\\away\\x.exe"}, {"name": "Gone", "executable": "C:\\gone.exe"}]
        entries = self.relay._entries(ID, self.root, others)
        self.assertEqual([(item["name"], item["icon"]) for item in entries], [
            ("one Exec=x", icons.GENERIC), ("two Exec=x", icons.GENERIC), ("three Exec=x", icons.icon_name(f"{ID}.3"))])
        self.record(entries=entries)
        self.relay._write_launchers(registry.read_manifest(ID))
        for path in registry.applications_directory().glob("*.desktop"):
            commands = [line for line in path.read_text().splitlines() if line.startswith("Exec=")]
            self.assertRegex("|".join(commands), rf"^Exec=/usr/bin/luma-relay launch {ID}( --entry [123])?$")
        with self.assertRaises(RelayError):
            session.run(ID, "../../x")

    def test_the_search_for_programs_stays_inside(self):
        (self.home / "Projects/x.exe").write_bytes(program())
        folder = self.root / "prefix/drive_c/Program Files/Tool"; folder.mkdir(parents=True)
        (folder / "a.exe").symlink_to(self.home / "Projects/x.exe"); os.mkfifo(folder / "b.exe")
        self.plant("prefix/drive_c/Program Files (x86)", self.home / "Projects")
        wanted = mock.Mock(suggested_action="install", filename="tool.exe"); wanted.name = "Tool"
        with self.assertRaises(RelayError):
            self.relay._find_program(self.root, wanted)

    def test_an_icon_is_a_small_picture_from_inside(self):
        self.plant("prefix/drive_c/Tool", self.home / "Projects")
        (self.home / "Projects/tool.exe").write_bytes(program())
        picture = identify._png(16, 16, [bytes(64)] * 16)
        huge = picture[:16] + struct.pack(">II", 100_000, 100_000) + picture[24:]
        with mock.patch.object(identify, "icon", side_effect=lambda path: path.open("rb").close() or (16, picture)):
            outside = icons.behind(self.root, "C:\\Tool\\tool.exe", self.home / "Downloads/none")
            with self.assertRaises(OSError):
                icons.save(ID, outside)
        for content, name in ((picture, icons.icon_name(ID)), (huge, icons.GENERIC), (b"SECRET" * 9, icons.GENERIC)):
            with mock.patch.object(identify, "icon", return_value=(16, content)):
                self.assertEqual(icons.save(ID, self.home / "Downloads/none"), name)


class TakeOver(Home):
    """Programs from before the record had a place of its own."""

    def old(self, **values):
        record = {"schema": 1, "app_id": ID, "name": "Tool", "engine": "wine", "executable": "C:\\Tool\\tool.exe",
                  "network": False, "grants": [{"path": str(self.home / "Documents"), "mode": "read-only"}], **values}
        (self.root / "manifest.json").write_text(json.dumps(record))

    def test_it_goes_on_with_no_more_than_it_had(self):
        self.old()
        record = registry.read_manifest(ID)
        self.assertEqual((record["name"], record["executable"], record["network"]), ("Tool", "C:\\Tool\\tool.exe", False))
        self.assertEqual(record["grants"], [{"path": str(self.home / "Documents"), "mode": "read-only"}])
        self.assertTrue((self.root / "manifest.json").is_file())  # for an older Luma
        self.old(name="Other")
        self.assertEqual(registry.read_manifest(ID)["name"], "Tool")

    def test_it_cannot_add_anything(self):
        (self.home / "Projects/tool.exe").write_bytes(program())
        self.old(name="A\nB", icon="/etc/passwd", source_path=str(self.home / "Projects/tool.exe"), extra=1,
                 executable="/shared/1/tool.exe",
                 grants=[{"path": str(path), "mode": "read-write"} for path in (
                     self.home / "Projects", self.home, self.home / "Downloads")])
        record = registry.read_manifest(ID)
        self.assertEqual(record["grants"], [{"path": str(self.home / "Downloads"), "mode": "read-write"}])
        self.assertEqual((record["name"], record["icon"]), ("A B", icons.GENERIC))
        self.assertNotIn("source_path", record); self.assertNotIn("extra", record)

    def test_its_own_folder_is_known_by_its_file(self):
        import hashlib
        folder = self.home / "Projects/Tool"; folder.mkdir()
        (folder / "tool.exe").write_bytes(program())
        name = "tool-" + hashlib.sha256(program()).hexdigest()[:12]
        self.root.rename(self.root.with_name(name)); self.root = self.root.with_name(name)
        grants = [{"path": str(path), "mode": "read-write"} for path in (folder, self.home / "Documents")]
        self.old(app_id=name, executable="/shared/1/tool.exe", source_path=str(folder / "tool.exe"), grants=grants)
        self.assertEqual(registry.read_manifest(name)["grants"], grants)

    def test_a_program_that_changed_or_is_away_keeps_its_folder(self):
        stick, folder = self.top / "stick/Tool", self.home / "Documents/Tool"
        for place in (stick, folder):
            place.mkdir(parents=True); (place / "tool.exe").write_bytes(program())
        import hashlib
        name = "tool-" + hashlib.sha256(program()).hexdigest()[:12]
        self.root.rename(self.root.with_name(name)); self.root = self.root.with_name(name)
        def old(place):
            shutil.rmtree(registry.state_root(name), ignore_errors=True)
            grants = [{"path": str(place), "mode": "read-write"}]
            self.old(app_id=name, executable="/shared/1/tool.exe", source_path=str(place / "tool.exe"), grants=grants)
            return grants
        grants = old(folder); (folder / "tool.exe").write_bytes(program() + b"new version")
        self.assertEqual(registry.read_manifest(name)["grants"], grants)
        grants = old(stick); (stick / "tool.exe").rename(stick / "away")
        self.assertEqual(registry.read_manifest(name)["grants"], [])
        self.assertFalse(registry.manifest_path(name).exists())
        (stick / "away").rename(stick / "tool.exe")
        self.assertEqual(registry.read_manifest(name)["grants"], grants)

    def test_odd_records_are_refused(self):
        self.plant("manifest.json", self.secret)
        with self.assertRaises(RelayError):
            registry.read_manifest(ID)
        for text in ("[]", "{", "[" * 100_000, json.dumps({"schema": 1, "app_id": "other-123456789"})):
            (self.root / "manifest.json").unlink(missing_ok=True); (self.root / "manifest.json").write_text(text)
            with self.assertRaises(RelayError):
                registry.read_manifest(ID)
        self.assertEqual(registry.list_manifests(), [])

    def test_a_kept_folder_comes_back_without_its_record(self):
        self.old()
        retained = registry.windows_apps_root().parent / "retained"; retained.mkdir()
        self.root.rename(retained / ID)
        self.relay._prepare_capsule(ID)
        self.assertFalse((self.root / "manifest.json").exists())


@unittest.skipUnless(can_sandbox(), "needs bubblewrap")
class Really(Home):
    """The walls themselves, with a shell in the place of the program."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(sandbox.shutil, "which", side_effect=WHICH))

    def sh(self, script, **options):
        held = []
        argv, environment = sandbox.sandbox_command(self.root, ["/bin/sh", "-c", script], held=held, **options)
        try:
            return subprocess.run(argv, env=environment, pass_fds=held, capture_output=True, text=True, timeout=60)
        finally:
            for descriptor in held: os.close(descriptor)

    def test_what_a_program_can_change(self):
        ours = self.top / "ours"; ours.mkdir(); (ours / "note").write_text("x")
        done = self.sh("for f in /relay/manifest.json /relay/new /relay-run/note /relay-run/new; do "
                       "(echo x >$f) 2>/dev/null && echo $f; done; mv /relay/prefix /relay/old 2>/dev/null && echo moved; "
                       "rmdir /relay/payload 2>/dev/null; [ -L /relay/payload ] || ln -sfn /etc /relay/payload 2>/dev/null; [ -L /relay/payload ] && echo linked; "
                       "echo x >/relay/prefix/new && echo x >/relay/cache/new && echo own", ours=ours)
        self.assertEqual(done.stdout, "own\n", done.stderr)

    def test_a_shared_folder_is_there(self):
        (self.home / "Documents/letter").write_text("Dear"); (self.home / "Documents/.hidden").write_text("no")
        done = self.sh('cd "$HERE" && cat letter .hidden; echo x >answer'.replace("$HERE", str(self.home / "Documents")),
                       grants=[{"path": str(self.home / "Documents"), "mode": "read-write"}])
        self.assertEqual((done.stdout, (self.home / "Documents/answer").read_text()), ("Dear", "x\n"), done.stderr)
        self.assertTrue(stat.S_ISREG((self.home / "Documents/.hidden").stat().st_mode))

    def test_an_installer_answers_and_cannot_let_go_of_the_lock(self):
        source = self.home / "Downloads/setup.exe"; source.write_text("x")
        script = "ls -l /proc/self/fd >/relay/prefix/open; sleep 2; exit 194"
        answers = []
        thread = threading.Thread(target=lambda: answers.append(
            self.relay._run_installer(ID, ["/bin/sh", "-c", script], source, False)))
        thread.start()
        for _wait in range(100):
            if (self.root / "prefix/open").exists():
                break
            time.sleep(0.01)
        self.assertIsNone(registry.lock(ID))
        thread.join()
        self.assertEqual(answers, [194])
        self.assertNotIn("lock", (self.root / "prefix/open").read_text())
        registry.lock(ID).close()


if __name__ == "__main__":
    unittest.main()
