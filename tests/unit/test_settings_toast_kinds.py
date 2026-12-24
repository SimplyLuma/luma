# SPDX-License-Identifier: Apache-2.0
"""LumaUI shows nothing for a toast kind it does not know, so Settings must use known ones."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PATCHES = ROOT / "patches/gnome-control-center"
PAGES = "shell/cc-luma-*.c"


class SettingsToastKinds(unittest.TestCase):
    def test_every_kind_is_known(self):
        table = (ROOT / "src/luma-platform/ui/luma-toast.c").read_text(encoding="utf-8")
        known = set(re.findall(r'^  \{"([a-z-]+)", "[a-z0-9-]+", "[a-z]+"\},$', table, re.M))
        self.assertIn("done", known)
        with tempfile.TemporaryDirectory() as tree:
            subprocess.run(["git", "init", "-q", tree], check=True)
            for patch in sorted(PATCHES.glob("0[0-9][0-9][0-9]-*.patch")):
                if "+++ b/shell/cc-luma-" in patch.read_text(encoding="utf-8", errors="replace"):
                    subprocess.run(["git", "apply", "-p1", f"--include={PAGES}", str(patch)], cwd=tree, check=True)
            used = [(page.name, kind) for page in sorted(Path(tree).glob(PAGES))
                    for call in re.findall(r"\b(?:luma_toast_show(?:_with_undo)?|toast) \((.*)\);", page.read_text(encoding="utf-8"))
                    for kind in re.findall(r'(?:, |\? |: )"([a-z-]+)"(?= :|$)', call)]
        self.assertGreater(len(used), 20)
        self.assertEqual([(page, kind) for page, kind in used if kind not in known], [])


if __name__ == "__main__":
    unittest.main()
