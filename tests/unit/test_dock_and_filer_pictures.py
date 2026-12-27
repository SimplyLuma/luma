# SPDX-License-Identifier: Apache-2.0
"""The Dock and Filer show one file the same way: one folder drawing, one cache of pictures."""
import filecmp
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
THEME = ROOT / "assets/icon-theme/Prairie"


class DockAndFilerPictures(unittest.TestCase):
    def test_folder_by_content_type_is_the_folder(self):
        # GIO: Gio.content_type_get_icon("inode/directory") = inode-directory first, folder last.
        self.assertTrue(filecmp.cmp(THEME / "scalable/places/folder.svg",
                                    THEME / "scalable/mimetypes/inode-directory.svg", shallow=False))

    def test_filer_uses_the_session_cache(self):
        manifest = json.loads((ROOT / "packaging/flatpak/apps/org.gnome.Nautilus/org.gnome.Nautilus.yml").read_text())
        self.assertIn("--filesystem=xdg-cache/thumbnails:create", manifest["finish-args"])


if __name__ == "__main__":
    unittest.main()
