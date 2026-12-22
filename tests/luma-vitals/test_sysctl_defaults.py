# SPDX-License-Identifier: MPL-2.0
"""The sysctl defaults luma-vitals ships: what each file sets, and nothing else."""
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The package's %check has tests/ beside data/; the repository keeps it in src/.
ROOT = next((p for p in (HERE.parent, HERE.parents[1] / "src" / "luma-vitals")
             if (p / "data").is_dir()), HERE.parent)


def settings(path):
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith(("#", ";")):
            key, value = (part.strip() for part in line.split("=", 1))
            out[key] = value
    return out


class InotifyTest(unittest.TestCase):
    path = ROOT / "data" / "60-luma-inotify.sysctl"

    def test_instances_per_user_are_raised(self):
        # A signed-in desktop holds 80 to 90 at rest; 128 leaves no room for a login.
        self.assertEqual(int(settings(self.path)["fs.inotify.max_user_instances"]), 1024)

    def test_only_the_instance_limit_is_set(self):
        # The watch limit is the kernel's (it scales with memory); this file leaves it.
        self.assertEqual(set(settings(self.path)), {"fs.inotify.max_user_instances"})


if __name__ == "__main__":
    unittest.main()
