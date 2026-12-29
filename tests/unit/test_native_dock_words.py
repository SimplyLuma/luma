#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The words between the shell and the native Dock: both ends and the README know the same ones."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PIECES = ROOT / "src/luma-native-shell"


class Words(unittest.TestCase):
    def setUp(self):
        patch = next((ROOT / "patches/gnome-shell").glob("*-the-dock-as-a-program-of-its-own.patch")).read_text()
        part = patch.split("+++ b/js/ui/lumaNativeDock.js", 1)[1].split("\ndiff --git", 1)[0]
        self.shell = "\n".join(line[1:] for line in part.splitlines() if line.startswith("+"))
        self.dock = (PIECES / "dock/src/run.rs").read_text()
        to, back = (PIECES / "README.md").read_text().split("| From the Dock | |", 1)
        self.to, self.back = (set(re.findall(r"`([a-z]+)`", " ".join(
            line.split("|")[1] for line in text.splitlines() if line.startswith("| `")))) for text in (to, back))

    def test_to_the_dock(self):
        self.assertEqual(set(re.findall(r"\bt: '([a-z]+)'", self.shell)) - {"started", "open"}, self.to)
        self.assertEqual(set(re.findall(r'^            Some\("([a-z]+)"\) =>', self.dock, re.M)), self.to)

    def test_from_the_dock(self):
        told = set(re.findall(r'"t": "([a-z]+)"', self.dock)) | set(re.findall(r'self\.ask\("([a-z]+)"', self.dock))
        self.assertEqual(told, self.back)
        self.assertEqual(set(re.findall(r"^        case '([a-z]+)':", self.shell, re.M)) - {"started"}, self.back)


if __name__ == "__main__":
    unittest.main()
