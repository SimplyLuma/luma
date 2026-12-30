"""A program's own addresses: which ones it gets, and what reaches it."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from luma_relay import addresses, engine, registry, session
from luma_relay.config import load_config
from luma_relay.errors import RelayError

ID = "discord-123456789abc"
ENTRY = '''[Software\\\\Classes\\\\{key}] 1798650000
#time=1dc76f0a5d0e1b0
@="URL:{key}"
"URL Protocol"=""

[Software\\\\Classes\\\\{key}\\\\shell\\\\open\\\\command] 1798650000
#time=1dc76f0a5d0e1b0
@="{command}"

'''
DISCORD = r'\"C:\\users\\ann\\AppData\\Local\\Discord\\app-1.0.9\\Discord.exe\" --url -- \"%1\"'
WINE = r'C:\\windows\\system32\\winebrowser.exe %1'


def entries(*pairs):
    return "WINE REGISTRY Version 2\n;; All keys relative to \\\\User\\\\S-1\n\n" + "".join(
        ENTRY.format(key=key, command=command) for key, command in pairs)

BUS_APP = '''#!{python}
import time
from gi.repository import Gio, GLib
loop = GLib.MainLoop()
node = Gio.DBusNodeInfo.new_for_xml("""<node><interface name="org.freedesktop.Application">
<method name="Open"><arg type="as" direction="in"/><arg type="a{{sv}}" direction="in"/></method></interface></node>""")
def opened(_bus, _sender, _path, _interface, _method, arguments, call):
    time.sleep(1)  # a slow start
    open("{got}", "w").write(arguments.unpack()[0][0])
    call.return_value(None)
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
bus.register_object("/org/example/Later", node.interfaces[0], opened, None, None)
Gio.bus_own_name_on_connection(bus, "org.example.Later", Gio.BusNameOwnerFlags.NONE, None, None)
loop.run()
'''


class Own(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(shutil.rmtree, folder)
        self.enterContext(mock.patch.dict(os.environ, {"XDG_DATA_HOME": folder, "XDG_RUNTIME_DIR": folder}))
        self.prefix = registry.capsule_root(ID) / "prefix"
        self.prefix.mkdir(parents=True)
        self.taken = set()
        self.enterContext(mock.patch.object(addresses, "_taken", lambda scheme, _app: scheme in self.taken))
        self.told = self.enterContext(mock.patch.object(addresses, "tell_desktop"))

    def write(self, *pairs, name="user.reg"):
        (self.prefix / name).write_text(entries(*pairs), encoding="utf-8")

    def test_what_it_entered_for_itself(self):
        self.write(("Discord", DISCORD), ("x-github-client", r"C:\\Program Files\\GitHub\\GitHub.exe --protocol \"%1\""))
        self.write(("figma", DISCORD), ("skype", WINE), name="system.reg")
        found = addresses.registered(self.prefix)
        self.assertEqual(list(found), ["discord", "figma", "x-github-client"])
        self.assertEqual(found["discord"], ["C:\\users\\ann\\AppData\\Local\\Discord\\app-1.0.9\\Discord.exe", "--url", "--", "%1"])
        self.assertEqual(found["x-github-client"], ["C:\\Program Files\\GitHub\\GitHub.exe", "--protocol", "%1"])

    def test_never_the_webs_or_the_desktops(self):
        self.write(*((key, DISCORD) for key in (
            "http", "HTTPS", "mailto", "file", "ftp", "tel", "javascript", "data", "ssh", "smb", "flatpak+https", "ms-settings", "luma-connect",
            "xdg-open", "a", "bad scheme", "x;y", "x\ny", "ä", "-x", "x" * 60)))
        self.assertEqual(addresses.registered(self.prefix), {})

    def test_only_a_programs_whole_entry(self):
        self.write(("one", r"C:\\tool.bat %1"), ("two", r"C:\\windows\\explorer.exe %1"), ("three", ""),
                   ("five", r"%TEMP%\\x.exe %1"), ("six", r"C:\\x.exe --always"), ("seven", r"C:\\x.exe %1" + " a" * 40), ("eight", r"cmd /c %1"),
                   ("nine", r"\\\\server\\x.exe %1"))
        with (self.prefix / "user.reg").open("a") as more:
            more.write('[Software\\\\Classes\\\\four] 1\n"URL Protocol"=""\n\n[Software\\\\Classes\\\\.txt] 1\n@="x"\n')
        self.assertEqual(addresses.registered(self.prefix), {})

    def test_a_link_for_a_registry_is_not_followed(self):
        outside = Path(os.environ["XDG_DATA_HOME"]) / "outside"
        outside.write_text(entries(("discord", DISCORD)))
        (self.prefix / "user.reg").symlink_to(outside)
        self.assertEqual(addresses.registered(self.prefix), {})

    def test_a_large_odd_registry_is_read_quickly(self):
        (self.prefix / "user.reg").write_text(('[Software\\\\Classes\\\\' + "a" * 50 + '] "' + "\\" * 50 + "\n") * 100000)
        self.assertEqual(addresses.registered(self.prefix), {})

    def launcher(self):
        relay = engine.WineEngine(load_config())
        registry.write_manifest(ID, {"name": "Discord", "executable": "C:\\Discord.exe"})
        relay.note_addresses(ID)
        path = registry.applications_directory() / addresses.desktop_id(ID)
        return relay, path.read_text() if path.exists() else ""

    def test_the_desktop_gets_to_know_and_forgets(self):
        self.write(("discord", DISCORD))
        relay, text = self.launcher()
        self.assertIn(f"\nExec=/usr/bin/luma-relay launch {ID} %u\nMimeType=x-scheme-handler/discord;\n", text)
        self.assertEqual(self.told.call_count, 1)
        self.launcher()
        self.assertEqual(self.told.call_count, 1)  # nothing new
        with mock.patch.object(relay, "_run", side_effect=OSError):
            relay.remove(ID)
        self.assertEqual(self.told.call_count, 2)
        self.assertFalse((registry.applications_directory() / addresses.desktop_id(ID)).exists())
        self.assertEqual(addresses.of(ID), [])

    def test_what_another_app_opens_stays_its_own(self):
        self.taken = {"discord"}
        self.write(("discord", DISCORD), ("figma", DISCORD))
        self.assertIn("MimeType=x-scheme-handler/figma;\n", self.launcher()[1])
        self.taken = {"discord", "figma"}  # installed later
        text = self.launcher()[1]
        self.assertNotIn("MimeType", text)
        self.assertNotIn("%u", text)

    def test_one_opened_from_its_file_has_them_while_it_is_open(self):
        self.enterContext(mock.patch.object(addresses, "others", return_value=[]))
        self.write(("discord", DISCORD))
        relay, _text = self.launcher()
        registry.write_manifest(ID, {"name": "Discord", "executable": "C:\\Discord.exe", "kept": False})
        lock = registry.lock(ID)
        self.assertEqual(relay._hand_over(ID, "discord://a"), "discord://a")
        relay.note_addresses(ID, ended=True)
        self.assertEqual(addresses.of(ID), [])
        addresses.write(ID, ["discord"])  # as after a crash
        lock.close()
        with self.assertRaises(RelayError):
            relay.launch(ID, "discord://a")
        self.assertEqual(addresses.of(ID), [])
        addresses.write(ID, ["discord"])
        with mock.patch.object(engine.base, "ensure", return_value=None):
            relay.prepare_all()
        self.assertEqual(addresses.of(ID), [])

    def test_a_program_whose_file_is_gone_gets_none(self):
        self.enterContext(mock.patch.object(addresses, "others", return_value=[]))
        self.write(("discord", DISCORD))
        relay, _text = self.launcher()
        registry.write_manifest(ID, {"name": "Discord", "executable": "/home/ann/gone.exe", "kept": True})
        with self.assertRaises(RelayError):
            relay.launch(ID, "discord://a")
        self.assertEqual(addresses.of(ID), [])

    def test_only_its_own_reach_it(self):
        self.enterContext(mock.patch.object(addresses, "others", return_value=[]))
        self.write(("discord", DISCORD))
        self.launcher()
        self.assertEqual(addresses.answer(ID, "discord://-/login?code=a%20b&x=(1)'"), "discord://-/login?code=a%20b&x=(1)'")
        self.assertEqual(addresses.answer(ID, 'discord://a" --run "C:\\x'), "discord://a%22%20--run%20%22C:%5Cx")
        for asked in ("slack://x", "https://discord.com", "file:///x", "--help", "discord", "discord://a\nslack://b", "discord://\0",
                      "discord://" + "a" * 4000):
            with self.subTest(asked=asked[:40]):
                with self.assertRaises(ValueError):
                    addresses.answer(ID, asked)
                with self.assertRaises(RelayError), mock.patch.object(engine.subprocess, "Popen", side_effect=AssertionError):
                    engine.WineEngine(load_config()).launch(ID, asked)
                with self.assertRaises(RelayError):
                    session.run(ID, asked)

    def test_a_running_program_gets_it_in_one_line(self):
        lock = session._claim(ID)
        reader = os.open(registry.state_root(ID) / "run/again", os.O_RDONLY | os.O_NONBLOCK)
        self.assertIsNone(session._claim(ID, "discord://-/login?code=1"))
        self.assertIsNone(session._claim(ID))
        self.assertEqual(os.read(reader, 99), b"discord://-/login?code=1\n\n")
        os.close(reader); lock.close()

    @unittest.skipUnless(sys.platform == "linux", "inotify")
    def test_a_new_registry_is_noticed(self):
        self.enterContext(mock.patch.multiple(addresses, SETTLE_SECONDS=0.05, REST_SECONDS=0.05))
        noticed = threading.Event()
        watch = addresses.Watch(self.prefix, noticed.set)
        self.assertTrue(noticed.wait(3))
        threading.Event().wait(0.3)
        noticed.clear()
        for name, seen in (("other", False), ("user.reg", True)):
            (self.prefix / "new").write_text("x")
            os.replace(self.prefix / "new", self.prefix / name)
            self.assertEqual(noticed.wait(3 if seen else 0.5), seen)
        watch.close()
        self.assertFalse(watch._thread.is_alive())


@unittest.skipUnless(shutil.which("update-desktop-database"), "needs a Linux desktop's tools")
class AnotherAppLater(unittest.TestCase):
    """The desktop's app lies in a later folder, as one of the system or a Flatpak does: the person's own goes first."""

    def setUp(self):
        self.folder = folder = Path(tempfile.mkdtemp(dir="/tmp"))
        self.addCleanup(shutil.rmtree, folder)
        self.own, self.system = folder / "own", folder / "system"
        (self.system / "applications").mkdir(parents=True)
        self.environment = {
            **os.environ, "XDG_DATA_HOME": str(self.own), "XDG_DATA_DIRS": f"{self.system}:/usr/share", "XDG_CONFIG_HOME": str(folder / "config"),
            "XDG_CURRENT_DESKTOP": "GNOME", "HOME": str(folder), "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
        self.environment.pop("DBUS_SESSION_BUS_ADDRESS", None)
        with mock.patch.dict(os.environ, self.environment):
            prefix = registry.capsule_root(ID) / "prefix"
            prefix.mkdir(parents=True)
            (prefix / "user.reg").write_text(entries(("discord", DISCORD), ("figma", DISCORD)))
            registry.write_manifest(ID, {"name": "Discord", "executable": "C:\\Discord.exe"})
        self.look()
        self.ours = f"org.projectluma.Relay.Windows.{ID}.desktop"
        self.listed = self.own / "applications/mimeinfo.cache"
        self.assertIn(f"x-scheme-handler/discord={self.ours}", self.listed.read_text())

    def run_it(self, *words):
        return subprocess.run(words, env=self.environment, capture_output=True, text=True, timeout=60)

    def look(self):
        done = self.run_it(sys.executable, "-c", "from luma_relay import engine, config; "
                           f"engine.WineEngine(config.load_config()).note_addresses({ID!r})")
        self.assertEqual(done.stderr, "")

    def other_app(self, name, *lines):
        (self.system / f"applications/{name}.desktop").write_text("\n".join((
            "[Desktop Entry]", "Type=Application", "Name=Later", *lines, "MimeType=x-scheme-handler/discord;", "")))
        self.run_it("update-desktop-database", str(self.system / "applications"))

    def plain_app(self):
        script = self.folder / "app"
        script.write_text(f'#!/bin/sh\nprintf "%s" "$1" > {self.folder}/got\n')
        script.chmod(0o755)
        self.other_app("later", f"Exec={script} %u")

    def got(self):
        for _attempt in range(100):
            if (self.folder / "got").exists() and (self.folder / "got").read_text():
                break
            time.sleep(0.05)
        return (self.folder / "got").read_text()

    def opens(self, *before):
        return self.run_it(*before, sys.executable, "-m", "luma_relay.cli", "launch", ID, "discord://-/login?code=1")

    def test_it_gets_its_addresses_back(self):
        self.plain_app()
        done = self.opens()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(self.got(), "discord://-/login?code=1")
        self.assertNotIn("x-scheme-handler/discord", self.listed.read_text())
        self.assertIn(f"x-scheme-handler/figma={self.ours}", self.listed.read_text())
        self.assertFalse((self.own / "luma-relay/windows/state" / ID / "run/open-discord").exists())

    def test_a_click_from_before_they_were_given_back_reaches_it(self):
        self.plain_app()
        self.look()
        self.assertNotIn("x-scheme-handler/discord", self.listed.read_text())
        done = self.opens()  # as a browser does that still has our entry
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(self.got(), "discord://-/login?code=1")

    @unittest.skipUnless(shutil.which("dbus-run-session"), "needs a bus")
    def test_one_started_over_the_bus_has_it_before_we_end(self):
        service = self.folder / "service"
        service.write_text(BUS_APP.format(python=sys.executable, got=self.folder / "got"))
        service.chmod(0o755)
        (self.system / "dbus-1/services").mkdir(parents=True)
        (self.system / "dbus-1/services/org.example.Later.service").write_text(
            f"[D-BUS Service]\nName=org.example.Later\nExec={service}\n")
        self.other_app("org.example.Later", "Exec=/usr/bin/false %u", "DBusActivatable=true")
        done = self.opens("dbus-run-session", "--")  # the bus ends with us, and what is still under way with it
        self.assertEqual((done.returncode, (self.folder / "got").exists()), (0, True), done.stderr)
        self.assertEqual((self.folder / "got").read_text(), "discord://-/login?code=1")

    @unittest.skipUnless(shutil.which("dbus-run-session"), "needs a bus")
    def test_one_that_can_not_be_started_is_told(self):
        self.other_app("org.example.Later", "Exec=/usr/bin/false %u", "DBusActivatable=true")
        self.assertNotEqual(self.opens("dbus-run-session", "--").returncode, 0)


if __name__ == "__main__":
    unittest.main()
