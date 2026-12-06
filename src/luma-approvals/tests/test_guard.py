# SPDX-License-Identifier: Apache-2.0
"""The agent never runs in the GNOME session: the real session-shell helper and provider files decide."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from luma_approvals import guard
from luma_approvals.__main__ import main

HERE = Path(__file__).resolve().parent
# In the repository the helper and gnome.conf live in the image's tree; the package's own copy of the format is
# tested here against them when they are there.
REPO = HERE.parents[2]
HELPER = REPO / "image/luma-desktop/rootfs/usr/libexec/luma-os/session-shell"
GNOME_CONF = REPO / "image/luma-desktop/rootfs/usr/lib/luma-os/session-shells.d/gnome.conf"
PLASMA = "Label=Plasma\nDesktops=KDE;plasma\nBusName=org.kde.plasmashell\nExecutables=/usr/bin/plasmashell\n"


class Decide(unittest.TestCase):
    def provider(self, name):
        return lambda _environ: name

    def test_gnome_and_unnamed_desktops_never_run(self):
        for file in ("/usr/lib/luma-os/session-shells.d/gnome.conf", ""):
            with self.subTest(file=file):
                run, why = guard.decide({"XDG_CURRENT_DESKTOP": "GNOME"}, provider=self.provider(file),
                                        name_has_owner=lambda _n: False)
                self.assertFalse(run, why)

    def test_another_provider_runs_unless_gnome_shell_is_on_the_bus(self):
        plasma = self.provider("/usr/lib/luma-os/session-shells.d/plasma.conf")
        self.assertTrue(guard.decide({"XDG_CURRENT_DESKTOP": "KDE"}, provider=plasma, name_has_owner=lambda _n: False)[0])
        self.assertFalse(guard.decide({"XDG_CURRENT_DESKTOP": "KDE"}, provider=plasma,
                                      name_has_owner=lambda name: name == "org.gnome.Shell")[0])

    def test_the_greeter_never_runs(self):
        plasma = self.provider("/usr/lib/luma-os/session-shells.d/plasma.conf")
        self.assertFalse(guard.decide({"XDG_SESSION_CLASS": "greeter"}, provider=plasma,
                                      name_has_owner=lambda _n: False)[0])

    def test_a_missing_helper_is_gnome(self):
        self.assertEqual(guard.session_provider({}, helper="/nonexistent/session-shell"), "")

    def test_check_session_exits_1_when_not_needed(self):
        from unittest import mock
        with mock.patch.object(guard, "should_run", return_value=(False, "GNOME")):
            self.assertEqual(main(["--check-session"]), 1)
            self.assertEqual(main([]), 0)
        with mock.patch.object(guard, "should_run", return_value=(True, "plasma")):
            self.assertEqual(main(["--check-session"]), 0)


@unittest.skipUnless(HELPER.exists() and GNOME_CONF.exists() and shutil.which("bash"), "needs the repository's helper")
class WithTheHelper(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="approvals-guard-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        shutil.copy(GNOME_CONF, self.root / "gnome.conf")
        self.helper = self.root / "session-shell"
        # The helper as installed, reading this folder.
        self.helper.write_text(f"#!/bin/bash\nLUMA_SESSION_SHELLS_DIR={self.root} exec bash {HELPER} \"$@\"\n")
        self.helper.chmod(0o755)

    def provider(self, environ):
        return guard.session_provider(environ, helper=str(self.helper))

    def decide(self, **environ):
        return guard.decide(environ, provider=self.provider, name_has_owner=lambda _n: False)[0]

    def test_gnome_sessions_never_run(self):
        (self.root / "plasma.conf").write_text(PLASMA)
        for environ in ({"XDG_SESSION_DESKTOP": "gnome", "XDG_CURRENT_DESKTOP": "GNOME"},
                        {"XDG_CURRENT_DESKTOP": "Phosh:GNOME"}, {"XDG_CURRENT_DESKTOP": "GNOME-Greeter:GNOME"},
                        {}, {"XDG_CURRENT_DESKTOP": "Unity"}):
            with self.subTest(environ=environ):
                self.assertFalse(self.decide(**environ))

    def test_a_plasma_session_runs(self):
        self.assertFalse(self.decide(XDG_CURRENT_DESKTOP="KDE"), "no provider names KDE yet")
        (self.root / "plasma.conf").write_text(PLASMA)
        self.assertTrue(self.decide(XDG_SESSION_DESKTOP="plasma", XDG_CURRENT_DESKTOP="KDE"))

    def test_the_approver_file_is_never_a_session(self):
        shutil.copy(HERE.parent / "data/luma-approvals.conf", self.root / "luma-approvals.conf")
        for desktop in ("Luma approvals", "luma-approvals", "approvals", ""):
            with self.subTest(desktop=desktop):
                self.assertFalse(self.decide(XDG_CURRENT_DESKTOP=desktop))
        out = subprocess.run([str(self.helper), "approvals"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(Path(out.strip()).name, "gnome.conf")


if __name__ == "__main__":
    unittest.main()
