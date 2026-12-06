# SPDX-License-Identifier: Apache-2.0
"""luma-mod-sysext-units: boot merges start targets; live merges start only the
units the extensions add, never a target (which would restart base units that
conflict with the display manager)."""

import importlib.machinery
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "src/luma-mods/bin/luma-mod-sysext-units"


def load():
    loader = importlib.machinery.SourceFileLoader("luma_mod_sysext_units", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Fake:
    def __init__(self, *, jobs="", active=(), unit_states=None, status=None, listing=""):
        self.jobs, self.active = jobs, set(active)
        self.unit_states = unit_states or {}
        self.status = status if status is not None else [{"hierarchy": "/usr", "extensions": ["android"]}]
        self.listing = listing
        self.calls = []

    def __call__(self, *args, check=True):
        self.calls.append(args)
        out = ""
        if args[:2] == ("systemctl", "list-jobs"):
            out = self.jobs
        elif args[:3] == ("systemctl", "show", "-P"):
            out = "active" if args[4] in self.active else "inactive"
        elif args[:2] == ("systemctl", "is-active"):
            out = self.unit_states.get(args[2], "inactive")
        elif args[:2] == ("systemd-sysext", "status"):
            out = json.dumps(self.status)
        elif args[:2] == ("systemd-dissect", "--list"):
            out = self.listing
        return subprocess.CompletedProcess(args, 0, out, "")

    def starts(self):
        return [call[3:] for call in self.calls if call[:3] == ("systemctl", "start", "--no-block")]


LISTING = "\n".join([
    "usr/lib/systemd/system/multi-user.target.wants/",
    "usr/lib/systemd/system/multi-user.target.wants/luma-android-initialize.service",
    "usr/lib/systemd/user/graphical-session.target.wants/luma-android.service",
    "usr/lib/systemd/system/waydroid-container.service",
])


class SysextUnits(unittest.TestCase):
    def setUp(self):
        self.module = load()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        Path(self.directory.name, "android.raw").write_bytes(b"")
        self.module.SEARCH = (self.directory.name,)

    def test_live_merge_starts_only_the_extension_units(self):
        fake = Fake(active={"multi-user.target", "graphical.target", "basic.target"}, listing=LISTING)
        self.module.run = fake
        self.module.main()
        self.assertEqual(fake.starts(), [("luma-android-initialize.service",)])
        started = [unit for call in fake.starts() for unit in call]
        for target in self.module.TARGETS:
            self.assertNotIn(target, started)

    def test_live_merge_leaves_running_units_alone(self):
        fake = Fake(active={"multi-user.target"}, listing=LISTING,
                    unit_states={"luma-android-initialize.service": "active"})
        self.module.run = fake
        self.module.main()
        self.assertEqual(fake.starts(), [])

    def test_boot_starts_queued_targets(self):
        fake = Fake(jobs="12 multi-user.target start waiting\n13 graphical.target start waiting\n",
                    listing=LISTING)
        self.module.run = fake
        self.module.main()
        self.assertEqual(fake.starts(), [("multi-user.target", "graphical.target")])

    def test_directory_extension(self):
        Path(self.directory.name, "android.raw").unlink()
        wants = Path(self.directory.name, "android/usr/lib/systemd/system/multi-user.target.wants")
        wants.mkdir(parents=True)
        (wants / "tool.service").symlink_to("../tool.service")
        fake = Fake(active={"multi-user.target"})
        self.module.run = fake
        self.module.main()
        self.assertEqual(fake.starts(), [("tool.service",)])

    def test_nothing_merged_starts_nothing(self):
        fake = Fake(active={"multi-user.target"}, status=[{"hierarchy": "/usr", "extensions": "none"}],
                    listing=LISTING)
        self.module.run = fake
        self.module.main()
        self.assertEqual(fake.starts(), [])


if __name__ == "__main__":
    unittest.main()
