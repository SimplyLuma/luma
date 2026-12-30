# SPDX-License-Identifier: MPL-2.0
"""luma-keyring-autologin.service starts Python for everything it could do, and only then."""

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from luma_keyring import autounlock  # noqa: E402

UNIT = ROOT / "data/systemd/luma-keyring-autologin.service"


class ConditionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("home/.local/state/luma-keyring", "run/luma-keyring"):
            (self.root / name).mkdir(parents=True)
        self.gdm, self.greetd = self.root / "custom.conf", self.root / "config.toml"
        self.gdm.write_text("# GDM configuration storage\n\n[daemon]\n# Uncomment the line below\n#WaylandEnable=false\n")

    def starts(self):
        line = next(line for line in UNIT.read_text().splitlines() if line.startswith("ExecCondition="))
        command = shlex.split(line.partition("=")[2])
        for unit, here in (("%h", f"{self.root}/home"), ("%t", f"{self.root}/run"), ("$$", "$"),
                           ("/usr/bin/sh", "sh"), (str(autounlock.GDM_CONFIG), str(self.gdm)),
                           (str(autounlock.GREETD_CONFIG), str(self.greetd))):
            self.assertTrue(any(unit in word for word in command), unit)
            command = [word.replace(unit, here) for word in command]
        status = subprocess.run(command).returncode
        self.assertIn(status, (0, 1), "a status systemd takes for a failure or a crash")
        return status == 0

    def test_a_password_and_no_seal_start_nothing(self):
        self.assertFalse(self.starts())
        self.gdm.unlink()
        self.assertFalse(self.starts())
        self.gdm.write_text("[daemon]\n#AutomaticLoginEnable=True\n#AutomaticLogin=ann\n")
        self.assertFalse(self.starts())

    def test_every_automatic_sign_in_starts_it(self):
        for text in ("[daemon]\nAutomaticLoginEnable=True\nAutomaticLogin=ann\n",
                     "[daemon]\nautomaticloginenable = yes\n  \nAUTOMATICLOGIN : ann\n",
                     "[daemon]\nTimedLoginEnable=1\nTimedLogin=ann\n"):
            self.gdm.write_text(text)
            self.assertEqual(autounlock.autologin_users(self.gdm, self.greetd), {"ann"}, text)
            self.assertTrue(self.starts(), text)
        self.gdm.unlink()
        for text in ('[initial_session]\ncommand = "x"\nuser = "ann"\n', 'initial_session = {user = "ann"}\n'):
            self.greetd.write_text(text)
            self.assertEqual(autounlock.autologin_users(self.gdm, self.greetd), {"ann"}, text)
            self.assertTrue(self.starts(), text)

    def test_a_device_seal_starts_it(self):
        credential = autounlock.credential_path(self.root / "home")
        for path in (credential, autounlock.pending(credential)):
            path.write_bytes(b"x")
            self.assertTrue(autounlock.has_seal(self.root / "home") and self.starts(), path.name)
            path.unlink()
            os.symlink("nowhere", path)
            self.assertTrue(autounlock.has_seal(self.root / "home") and self.starts(), f"{path.name}, a dead link")
            path.unlink()
        self.assertFalse(self.starts())

    def test_a_marker_from_an_earlier_session_starts_it(self):
        (self.root / "run/luma-keyring/wants-password").touch()
        self.assertTrue(self.starts())


if __name__ == "__main__":
    unittest.main()
