# SPDX-License-Identifier: Apache-2.0
"""A unit that works when it is stopped has to be stopped at shutdown.

Default dependencies do that (Conflicts=shutdown.target). A unit that sets
DefaultDependencies=no and has an ExecStop= or ExecStopPost= needs a Conflicts=
of its own; RequiresMountsFor= only helps where that mount is unmounted, which
/boot is not when it is part of the root file system.
"""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
TARGETS = {"shutdown.target", "final.target"}


def words(text, key):
    return {word for value in re.findall(rf"^{key}=(.*)$", text, re.M) for word in value.split()}


def problem(text):
    if not re.search(r"^DefaultDependencies=(no|false|off|0)\s*$", text, re.M | re.I):
        return None
    if not re.search(r"^ExecStop(Post)?=\S", text, re.M):
        return None
    stopped = words(text, "Conflicts") & TARGETS
    if not stopped:
        return "nothing stops it at shutdown (Conflicts=final.target)"
    if not stopped & words(text, "Before"):
        return "shutdown does not wait for it (Before=final.target)"
    return None


class UnitsStopAtShutdown(unittest.TestCase):
    def test_every_unit_in_the_tree(self):
        units = [path for folder in ("config", "devices", "scripts", "src") if (ROOT / folder).is_dir()
                 for path in (ROOT / folder).rglob("*.service") if path.is_file()]
        self.assertIn(ROOT / "src/luma-update/data/systemd/luma-greenboot-arm.service", units)
        wrong = {str(path.relative_to(ROOT)): problem(path.read_text(errors="replace")) for path in units}
        self.assertEqual({name: why for name, why in wrong.items() if why}, {})

    def test_the_rule(self):
        unit = "[Unit]\nDefaultDependencies=no\nRequiresMountsFor=/boot\n{}[Service]\nExecStop=/bin/true\n"
        self.assertIn("nothing stops it", problem(unit.format("")))
        self.assertIn("does not wait", problem(unit.format("Conflicts=final.target\n")))
        self.assertIsNone(problem(unit.format("Conflicts=final.target\nBefore=a.service final.target\n")))
        self.assertIsNone(problem("[Service]\nExecStop=/bin/true\n"))


if __name__ == "__main__":
    unittest.main()
