# SPDX-License-Identifier: MPL-2.0
import re
import unittest
from pathlib import Path

import luma_cast

SRC = Path(luma_cast.__file__).resolve().parent


class InstallTest(unittest.TestCase):
    def test_meson_installs_every_module(self):
        meson = (SRC.parent / "meson.build").read_text()
        block = re.search(r"python\.install_sources\((.*?)subdir:", meson, re.S).group(1)
        listed = set(re.findall(r"'luma_cast/([\w.]+\.py)'", block))
        present = {p.name for p in SRC.glob("*.py")}
        self.assertEqual(sorted(present - listed), [], "modules missing from install_sources")
        self.assertEqual(sorted(listed - present), [], "install_sources names files that do not exist")


if __name__ == "__main__":
    unittest.main()
