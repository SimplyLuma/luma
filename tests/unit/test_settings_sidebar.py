# SPDX-License-Identifier: Apache-2.0
"""The names in Settings' sidebar can be translated."""
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

PATCHES = Path(__file__).resolve().parents[2] / "patches/gnome-control-center"
WINDOW = "shell/cc-luma-window.c"
STRUCTURE = "shell/luma-settings-structure.json"


def patched(*names):
    """Files Luma's patches add, as the whole series leaves them."""
    with tempfile.TemporaryDirectory() as tree:
        subprocess.run(["git", "init", "-q", tree], check=True)
        for patch in sorted(PATCHES.glob("0[0-9][0-9][0-9]-*.patch")):
            text = patch.read_text(encoding="utf-8", errors="replace")
            if any(f"+++ b/{name}" in text for name in names):
                subprocess.run(["git", "apply", "-p1", *(f"--include={name}" for name in names), str(patch)],
                               cwd=tree, check=True)
        return [Path(tree, name).read_text(encoding="utf-8") for name in names]


class SettingsSidebar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.window, structure = patched(WINDOW, STRUCTURE)
        cls.headings = [heading for heading, _pages in json.loads(structure)["data"]["CFGRPS"] if heading]

    def test_every_page_name_is_marked(self):
        rows = re.findall(r'^  \{ (?:"[a-z0-9-]+"|NULL), (.*?"\)?),', self.window, re.M)
        self.assertGreater(len(rows), 29)
        self.assertEqual([row for row in rows if not row.startswith("N_(")], [])
        self.assertNotRegex(self.window, r"_new \(d->title|, d->title\)")

    def test_every_heading_is_marked(self):
        for heading in self.headings:
            with self.subTest(heading=heading):
                self.assertIn(f'N_("{heading}")', self.window)

    def test_the_rest_of_the_window_is_marked(self):
        for text in ("Off", "On", "Not connected", "Settings", "Search settings", "Luma account", "About Settings"):
            with self.subTest(text=text):
                self.assertIn(f'_("{text}")', self.window)
                self.assertNotRegex(self.window, rf'(?<!_\()"{text}"')


if __name__ == "__main__":
    unittest.main()
