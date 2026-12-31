"""What a program may open out here, and what it can't. Nothing is opened."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from luma_relay import links

HELPER = Path(__file__).resolve().parent.parent / "links/xdg-open"


class Checked(unittest.TestCase):
    def test_the_web_and_mail(self):
        for asked, opened in (
                ("https://discord.com/login?a=b&c=%20d#top", None),
                ("HTTPS://Example.com/", "https://Example.com/"),
                ("http://127.0.0.1:8080/a;b=(1)'$x", None),
                ("https://de.wikipedia.org/wiki/Köln", "https://de.wikipedia.org/wiki/K%C3%B6ln"),
                ('https://a.example/?q=a b"c<d>|e\\f`{g}^', "https://a.example/?q=a%20b%22c%3Cd%3E%7Ce%5Cf%60%7Bg%7D%5E"),
                ("https://[::1]/", None),
                ("mailto:ann@example.org?subject=Hello%20you&body=One%0ATwo", None),
        ):
            with self.subTest(asked=asked):
                self.assertEqual(links.checked(asked), opened or asked)

    def test_everything_else_is_refused(self):
        for asked in (
                "", "a", "file:///etc/passwd", "FILE:///home/ann/.ssh/id_rsa", " file:///x", "javascript:alert(1)",
                "data:text/html,x", "vbscript:x", "ftp://a.example/", "smb://a/b", "discord://x", "flatpak+https://a.example/x",
                "view-source:https://a.example", "ms-settings:", "/etc/passwd", "/usr/bin/gedit", "-h", "--help", "--version",
                "$(reboot)", "`reboot`", "; reboot", "http", "http:", "https:/a.example", "https:a.example", "https://", "http:///etc/passwd", "http://a;reboot", "http://$(id)/",
                "https://a.example/\nfile:///x", "https://a.example/\0", "https://a.example/\x1b[2J", "https://a.example/ x",
                "https://a.example/\ud800", "https://[::1", "https://a.example/" + "a" * 8000, "https://a.example/" + "ö" * 2000,
                "mailto:ann@example.org%0D%0ABcc:all@example.org", "mailto:ann@example.org%3Fattach=/etc/passwd"):
            with self.subTest(asked=asked[:60]), self.assertRaises(ValueError):
                links.checked(asked)

    def test_nothing_ends_a_word_or_begins_an_option(self):
        for asked in ("https://a.example/ --option", "https://a.example/\" --option \"", "https://a.example/\t'x", "http://a.example/%s"):
            try:
                opened = links.checked(asked)
            except ValueError:
                continue
            self.assertTrue(opened.startswith("http"))
            self.assertRegex(opened, r"^[A-Za-z0-9\-._~%:/?#\[\]@!$&'()*+,;=]+$")

    def test_a_letter_never_brings_a_file(self):
        self.assertEqual(links.checked("mailto:a@example.org;b@example.org?subject=x;attach=/etc/passwd"),
                         "mailto:a@example.org%3Bb@example.org?subject=x%3Battach=/etc/passwd")
        for part in ("attach=/home/ann/.ssh/id_rsa", "attachment=x", "%61ttach=/x", "ATTACH=/x", "amp;attach=/x", "subject=x%0D%0AAttach:y",
                     "x-anything=1"):
            with self.subTest(part=part):
                self.assertEqual(links.checked(f"mailto:a@example.org?subject=Hi&{part}"), "mailto:a@example.org?subject=Hi")


class Doors(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(shutil.rmtree, folder)
        self.enterContext(mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": folder}))
        self.opened, self.said, self.now = [], [], 1000.0
        self.enterContext(mock.patch.object(links.time, "monotonic", lambda: self.now))
        self.door = self.make()

    def make(self, **more):
        door = links.Door("tool-123456789abc", "Tool", "", open_link=lambda address: self.opened.append(address) or "bad" not in address,
                          say=self.said.append, **more)
        self.addCleanup(door.close)
        return door


class Asking(Doors):
    def test_once_for_each_click(self):
        for pause in (0, 0.2, 3):
            self.now += pause
            self.door.ask("https://a.example/")
        self.assertEqual(len(self.opened), 2)

    def test_a_hundred_links(self):
        for number in range(100):
            self.now += 0.1
            self.door.ask(f"https://a.example/{number}")
        self.assertEqual((len(self.opened), len(self.said)), (5, 1))
        self.now += 5
        self.door.ask("https://a.example/")
        self.assertEqual((len(self.opened), len(self.said)), (5, 1))
        self.now += 16
        self.door.ask("https://a.example/")
        self.assertEqual(len(self.opened), 6)

    def test_a_slow_loop_too(self):
        for number in range(200):
            self.now += 3
            self.door.ask(f"https://a.example/{number}")
        self.assertEqual((len(self.opened), len(self.said)), (30, 1))

    def test_neither_does_one_with_pauses(self):
        for _round in range(238):
            for number in range(6):
                self.door.ask(f"https://a.example/{number}")
            self.now += 15.1
        self.assertLessEqual(len(self.opened), 30 * 13)
        self.assertLessEqual(len(self.said), 60)

    def test_a_person_isnt_stopped(self):
        for number in range(40):
            self.now += 11
            self.door.ask(f"https://a.example/{number}")
        self.assertEqual((len(self.opened), self.said), (40, []))

    def test_refused_ones_count_and_open_nothing(self):
        for number in range(50):
            self.door.ask("file:///etc/passwd")
        self.assertEqual((self.opened, len(self.said)), ([], 2))

    def test_what_cant_be_opened_is_said_once(self):
        for _number in range(3):
            self.now += 2
            self.door.ask("mailto:bad@example.org")
        self.assertEqual(len(self.said), 1)

    def test_without_the_network_nothing_goes_out(self):
        self.make(network=False).ask("https://a.example/?secret")
        self.assertEqual((self.opened, len(self.said)), ([], 1))


@unittest.skipUnless(sys.platform == "linux", "needs Linux")
class ThroughTheDoor(Doors):
    def helper(self, *words, door=None):
        return subprocess.run([sys.executable, "-IS", HELPER, *words], timeout=20, check=False,
                              env={"LUMA_RELAY_LINKS": str(self.door.socket)} if door is None else {}).returncode

    def until(self, count):
        for _attempt in range(100):
            if len(self.opened) >= count:
                break
            time.sleep(0.05)
        return self.opened

    def test_an_address_comes_through(self):
        self.assertTrue(self.door.start())
        self.assertEqual(self.door.socket.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.helper("https://a.example/?a=b&c"), 0)
        self.assertEqual(self.until(1), ["https://a.example/?a=b&c"])
        self.assertEqual(self.helper("file:///etc/passwd"), 0)
        self.assertEqual(self.helper(b"https://a.example/\xff"), 0)
        self.assertEqual(self.helper("https://a.example/", "https://b.example/"), 0)
        with socket.socket(socket.AF_UNIX) as rude:  # says too much, and the next one says nothing
            rude.connect(str(self.door.socket))
            try:
                rude.sendall(b"https://a.example/" + b"a" * 200000)
            except OSError:
                pass
        self.now += 2
        self.assertEqual(self.helper("https://last.example/"), 0)
        self.assertEqual(self.until(2)[1:], ["https://last.example/"])
        self.door.close()
        self.assertFalse(self.door.socket.parent.exists())

    def test_without_a_door_it_does_nothing(self):
        self.assertEqual(self.helper("https://a.example/", door=False), 0)


if __name__ == "__main__":
    unittest.main()
