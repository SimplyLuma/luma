# SPDX-License-Identifier: Apache-2.0
"""Settings' Windows & Workspaces page can be translated, and Polish covers it."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
PAGE = "shell/cc-luma-view-windows.c"
STRING = r'"((?:[^"\\]|\\.)*)"'
MARKED = re.compile(r"\b(?:_|ngettext) ?\(" + STRING + r"(?:, " + STRING + r")?")


def page_source():
    """The page as the whole series leaves it: Luma's patches add the file."""
    with tempfile.TemporaryDirectory() as tree:
        subprocess.run(["git", "init", "-q", tree], check=True)
        for patch in sorted(PATCHES.glob("0[0-9][0-9][0-9]-*.patch")):
            if f"+++ b/{PAGE}" in patch.read_text(encoding="utf-8", errors="replace"):
                subprocess.run(["git", "apply", "-p1", f"--include={PAGE}", str(patch)], cwd=tree, check=True)
        return Path(tree, PAGE).read_text(encoding="utf-8")


class SettingsWindowsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = page_source()

    def test_every_text_is_marked(self):
        rest = MARKED.sub("", self.source)
        texts = [t for t in re.findall(STRING, rest) if re.search(r"[A-Z][a-z]+|[a-z]+ [a-z]+| [a-z]{3,}", t)
                 and not re.fullmatch(r"[a-z]+(?:[A-Z][a-z]*)+", t)]
        self.assertEqual(texts, [])

    def test_polish_has_every_text(self):
        catalog = (PATCHES / "po/pl.po").read_text(encoding="utf-8").replace('"\n"', "")
        polish = dict(re.findall(r'^msgid "(.+)"\n(?:msgid_plural ".*"\n)?msgstr(?:\[0\])? "(.*)"$', catalog, re.M))
        for text, _plural in MARKED.findall(self.source):
            with self.subTest(text=text):
                self.assertTrue(polish.get(text))


if __name__ == "__main__":
    unittest.main()
