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

    def test_it_gets_its_addresses_back(self):
        folder = Path(tempfile.mkdtemp(dir="/tmp"))
        self.addCleanup(shutil.rmtree, folder)
        own, system = folder / "own", folder / "system"
        (system / "applications").mkdir(parents=True)
        environment = {**os.environ, "XDG_DATA_HOME": str(own), "XDG_DATA_DIRS": f"{system}:/usr/share", "XDG_CONFIG_HOME": str(folder / "config"),
                       "XDG_CURRENT_DESKTOP": "GNOME", "HOME": str(folder), "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
        environment.pop("DBUS_SESSION_BUS_ADDRESS", None)

        def run(*words):
            return subprocess.run(words, env=environment, capture_output=True, text=True, timeout=30)

        with mock.patch.dict(os.environ, environment):
            prefix = registry.capsule_root(ID) / "prefix"
            prefix.mkdir(parents=True)
            (prefix / "user.reg").write_text(entries(("discord", DISCORD), ("figma", DISCORD)))
            registry.write_manifest(ID, {"name": "Discord", "executable": "C:\\Discord.exe"})
        done = run(sys.executable, "-c", "from luma_relay import engine, config; "
                   f"engine.WineEngine(config.load_config()).note_addresses({ID!r})")
        self.assertEqual(done.stderr, "")
        ours = f"org.projectluma.Relay.Windows.{ID}.desktop"
        listed = own / "applications/mimeinfo.cache"
        self.assertIn(f"x-scheme-handler/discord={ours}", listed.read_text())
        script = folder / "app"
        script.write_text(f'#!/bin/sh\nprintf "%s" "$1" > {folder}/got\n')
        script.chmod(0o755)
        (system / "applications/later.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName=Later\nExec={script} %u\nMimeType=x-scheme-handler/discord;\n")
        run("update-desktop-database", str(system / "applications"))
        done = run(sys.executable, "-m", "luma_relay.cli", "launch", ID, "discord://-/login?code=1")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        for _attempt in range(100):
            if (folder / "got").exists() and (folder / "got").read_text():
                break
            time.sleep(0.05)
        self.assertEqual((folder / "got").read_text(), "discord://-/login?code=1")
        self.assertNotIn("x-scheme-handler/discord", listed.read_text())
        self.assertIn(f"x-scheme-handler/figma={ours}", listed.read_text())
        self.assertFalse((own / "luma-relay/windows/state" / ID / "run/open-discord").exists())


if __name__ == "__main__":
    unittest.main()
