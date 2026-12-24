# SPDX-License-Identifier: Apache-2.0
"""/var is mounted even when ostree-system-generator fails, and the fallback
never takes the place of ostree's own mount."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

GENERATOR = Path(__file__).resolve().parents[1] / "data/system-generators/luma-var-mount-generator"
TARGET = "/ostree/boot.1/luma/" + "a" * 64 + "/0"


class VarMountGenerator(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        for name in ("proc", "ostree", "normal", "early", "late", "sysroot/ostree/deploy/luma/var"):
            (self.root / name).mkdir(parents=True)

    def generate(self, cmdline):
        (self.root / "proc/cmdline").write_text(cmdline + "\n")
        return subprocess.run(
            ["sh", str(GENERATOR), *(str(self.root / d) for d in ("normal", "early", "late"))],
            env={**os.environ, "LUMA_VAR_GENERATOR_ROOT": str(self.root)}, capture_output=True, text=True)

    def assert_mounts(self, result, stateroot="luma"):
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        unit = (self.root / "late/var.mount").read_text()
        self.assertIn("\nWhere=/var\nWhat=/sysroot/ostree/deploy/%s/var\nOptions=bind,slave,shared\n" % stateroot, unit)
        self.assertEqual(os.readlink(self.root / "late/local-fs.target.requires/var.mount"), "../var.mount")
        # Only the late directory: any other var.mount wins over this one.
        self.assertEqual([p.name for d in ("normal", "early") for p in (self.root / d).iterdir()], [])

    def assert_nothing(self, result, code):
        self.assertEqual(result.returncode, code)
        self.assertEqual(list((self.root / "late").iterdir()), [])

    def test_computer(self):
        self.assert_mounts(self.generate("BOOT_IMAGE=x root=UUID=1 rw ostree=%s quiet" % TARGET))

    def test_running_it_again_changes_nothing(self):
        self.assert_mounts(self.generate("ostree=" + TARGET))
        self.assert_mounts(self.generate("ostree=" + TARGET))

    def test_android_boot_loader_uses_the_slot_link(self):
        (self.root / "sysroot/ostree/deploy/other/var").mkdir(parents=True)
        (self.root / "ostree/root.a").symlink_to("deploy/luma/deploy/abc.0")
        (self.root / "ostree/root.b").symlink_to("deploy/other/deploy/abc.0")
        self.assert_mounts(self.generate("androidboot.slot_suffix=_b androidboot.x=y"), "other")
        self.assert_mounts(self.generate("androidboot.x=y"), "luma")

    def test_android_boot_loader_without_a_link_uses_the_command_line(self):
        self.assert_mounts(self.generate("androidboot.slot_suffix=_a ostree=" + TARGET))

    def test_the_deployment_link_names_the_stateroot(self):
        (self.root / "sysroot/ostree/deploy/other/var").mkdir(parents=True)
        link = self.root / ("sysroot" + TARGET)
        link.parent.mkdir(parents=True)
        link.symlink_to("../../../deploy/other/deploy/abc.0")
        self.assert_mounts(self.generate("ostree=" + TARGET), "other")

    def test_another_stateroot_is_never_used(self):
        # Present, but not the one that was started.
        (self.root / "sysroot/ostree/deploy/other/var").mkdir(parents=True)
        self.assert_mounts(self.generate("ostree=%s ostree=%s" % (TARGET, TARGET.replace("luma", "other"))), "luma")
        shutil.rmtree(self.root / "sysroot/ostree/deploy/luma")
        shutil.rmtree(self.root / "late")
        (self.root / "late").mkdir()
        self.assert_nothing(self.generate("ostree=" + TARGET), 1)

    def test_not_an_ostree_system(self):
        shutil.rmtree(self.root / "sysroot")
        self.assert_nothing(self.generate("ostree=" + TARGET), 0)

    def test_live_system_without_a_deployment(self):
        self.assert_nothing(self.generate("root=live:CDLABEL=Luma quiet"), 0)

    def test_an_unusable_target_is_reported(self):
        for target in ("/ostree/boot.1/gone/%s/0" % ("a" * 64), "/elsewhere", "/ostree/boot.1/../x/0", "/ostree/boot.1/lu%ma/x/0"):
            result = self.generate("ostree=" + target)
            self.assert_nothing(result, 1)
            self.assertIn("luma-var-mount-generator:", result.stderr)


if __name__ == "__main__":
    unittest.main()
