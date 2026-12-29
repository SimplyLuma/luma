# SPDX-License-Identifier: Apache-2.0
"""What Applications takes when files are dropped on it: the Shell's and Filer's lists are Valet's."""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def valet():
    tree = ast.parse((ROOT / "src/luma-installer/luma_installer/model.py").read_text(encoding="utf-8"))
    return next(set(ast.literal_eval(node.value)) for node in tree.body
                if isinstance(node, ast.Assign) and node.targets[0].id == "SUPPORTED_SUFFIXES")


def listed(component, name):
    """Every list of that name the series adds, in order; the last one is what is built."""
    found = []
    for patch in sorted((ROOT / "patches" / component).glob("0*.patch")):
        text = re.sub(r"^\+", "", patch.read_text(encoding="utf-8", errors="replace"), flags=re.MULTILINE)
        for match in re.finditer(name + r"(?:\[\])? =\s*[\[{](.*?)[\]}];", text, re.DOTALL):
            found.append(re.findall(r"[\"'](\.\w+)[\"']", match.group(1)))
    return found


class ApplicationFileTypes(unittest.TestCase):
    def test_the_shell_takes_what_valet_takes(self):
        types = listed("gnome-shell", "APPLICATION_SUFFIXES")[-1]
        self.assertEqual(sorted(types), sorted(valet()))

    def test_filer_takes_what_valet_takes(self):
        types = listed("nautilus", "application_suffixes")[-1]
        self.assertEqual(sorted(types), sorted(valet()))


if __name__ == "__main__":
    unittest.main()
