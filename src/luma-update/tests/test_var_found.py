# SPDX-License-Identifier: Apache-2.0
"""Files written into a deployment's own /var are kept, never merged or deleted."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "data/luma-var-found"


def mv_can_refuse_to_copy():
    return "--no-copy" in subprocess.run(["mv", "--help"], capture_output=True, text=True).stdout


@unittest.skipUnless(mv_can_refuse_to_copy(), "needs GNU mv 9.5")
class VarFound(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.state = self.root / "sysroot/ostree/deploy/luma"
        (self.state / "var/home/ann").mkdir(parents=True)
        (self.state / "var/home/ann/note").write_text("real")
        for name in ("old.0", "new.0"):
            lib = self.state / "deploy" / name / "var/lib"
            lib.mkdir(parents=True)
            # As in an image's own /var.
            (lib / "empty").touch()
            (lib / "database").write_text("shipped")
            os.utime(lib / "database", (0, 0))
        (self.root / "var").symlink_to(self.state / "var")
        self.found = self.state / "var/lib/luma-var-found"

    def write(self, text="lost", deployment="old.0"):
        home = self.state / "deploy" / deployment / "var/home/ann"
        home.mkdir(parents=True, exist_ok=True)
        (home / "note").write_text(text)

    def run_script(self):
        return subprocess.run(["sh", str(SCRIPT)], env={**os.environ, "LUMA_VAR_FOUND_ROOT": str(self.root)},
                              capture_output=True, text=True)

    def test_nothing_to_keep(self):
        result = self.run_script()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertFalse(self.found.exists())
        self.assertTrue((self.state / "deploy/old.0/var/lib/database").exists())

    def test_files_are_moved_and_reported_at_every_start(self):
        self.write()
        for _ in range(2):
            result = self.run_script()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("/var/lib/luma-var-found/old.0.1/", result.stderr)
        self.assertEqual((self.found / "old.0.1/home/ann/note").read_text(), "lost")
        self.assertEqual((self.state / "var/home/ann/note").read_text(), "real")
        self.assertEqual(self.found.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list((self.state / "deploy/old.0/var").iterdir()), [])
        self.assertFalse((self.found / "new.0.1").exists())

    def test_the_same_deployment_again_gets_its_own_place(self):
        for text in ("one", "two"):
            self.write(text)
            self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual([(self.found / ("old.0.%d/home/ann/note" % n)).read_text() for n in (1, 2)], ["one", "two"])

    def test_nothing_moves_while_var_is_not_the_stateroots(self):
        self.write()
        (self.root / "var").unlink()
        (self.root / "var").symlink_to(self.state / "deploy/old.0/var")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual((self.state / "deploy/old.0/var/home/ann/note").read_text(), "lost")
        self.assertFalse(self.found.exists())

    def test_another_stateroot_is_left_alone(self):
        other = self.root / "sysroot/ostree/deploy/other"
        (other / "var").mkdir(parents=True)
        (other / "deploy/x.0/var").mkdir(parents=True)
        (other / "deploy/x.0/var/file").write_text("theirs")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual((other / "deploy/x.0/var/file").read_text(), "theirs")


if __name__ == "__main__":
    unittest.main()
