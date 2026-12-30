# SPDX-License-Identifier: Apache-2.0
"""A setgid file of an image keeps the image's group number, and a computer keeps its own list of groups across updates.
So the group of every such file needs a fixed number in sysusers: with "-" the two differ after an update, and whoever
knows the program by its group refuses it."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class SetgidGroupNumbers(unittest.TestCase):
    def test_every_setgid_file_has_a_group_with_a_fixed_number(self) -> None:
        groups = {}
        for path in ROOT.glob("src/*/data/*.sysusers"):
            for line in path.read_text(encoding="utf-8").splitlines():
                word = line.split()
                if len(word) >= 3 and word[0] == "g":
                    groups[word[1]] = word[2]
        found = {}
        for spec in ROOT.glob("packaging/rpm/*.spec"):
            for group in re.findall(r"^%attr\(0?[2367][0-7]{3},\s*[^,]+,\s*([^)\s]+)\)", spec.read_text(encoding="utf-8"), re.MULTILINE):
                found[group] = spec.name
        self.assertIn("luma-borrow", found)
        self.assertIn("luma-device-files", found)
        for group, spec in found.items():
            self.assertRegex(groups.get(group, ""), r"^[0-9]+$", f"{spec}: {group} has no fixed number")
        numbers = [groups[group] for group in found]
        self.assertEqual(len(numbers), len(set(numbers)))


if __name__ == "__main__":
    unittest.main()
