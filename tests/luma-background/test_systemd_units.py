# SPDX-License-Identifier: MPL-2.0
"""Unit files on disk: a sign-in with nothing new must not reload the manager."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from luma_background import journal, units
from luma_background.systemd import SystemdClient

journal.send = lambda *args, **kwargs: None

HERE = Path(__file__).resolve().parent
GENERATOR = next(path for path in (HERE.parent / "bin/luma-background-generator",
                                   HERE.parents[1] / "src/luma-background/bin/luma-background-generator")
                 if path.exists())
AGENT = "app-org.example.Notes-agent.service"
TIMER = "app-org.example.Notes-agent-interval.timer"
MASK = "app-org.example.Notes.Agent@autostart.service"
FILES = {AGENT: units.HEADER + "[Service]\nExecStart=/usr/bin/true\n",
         TIMER: units.HEADER + "[Timer]\nOnActiveSec=1h\n"}
LINKS = {MASK: units.MASKED}


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.runtime = self.root / "run/systemd"
        self.saved = self.root / "state/luma-background/units"

    def client(self):
        return SystemdClient(mock.Mock(), directory=self.runtime / "user", saved=self.saved)

    def generate(self):
        """What the user manager does when it starts and at every reload."""
        out = self.runtime / "generator"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        subprocess.run([str(GENERATOR), str(out), str(out), str(out)], check=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(self.root),
                            "XDG_STATE_HOME": str(self.root / "state")})
        return {path.name for path in out.iterdir()}

    def next_session(self):
        shutil.rmtree(self.root / "run")
        return self.generate()

    def test_first_session_reloads_and_the_next_one_does_not(self):
        self.assertEqual(self.generate(), set())
        self.assertTrue(self.client().sync_units(FILES, LINKS))
        self.assertEqual(self.next_session(), {AGENT, TIMER, MASK})
        self.assertEqual((self.runtime / "generator" / AGENT).read_text(), FILES[AGENT])
        self.assertEqual(os.readlink(self.runtime / "generator" / MASK), "/dev/null")
        self.assertFalse(self.client().sync_units(FILES, LINKS))
        self.assertEqual(list((self.runtime / "user").iterdir()), [])

    def test_a_changed_unit_is_written_and_loaded(self):
        self.client().sync_units(FILES, LINKS)
        self.next_session()
        changed = {**FILES, AGENT: FILES[AGENT] + "MemoryMax=64M\n"}
        self.assertTrue(self.client().sync_units(changed, LINKS))
        self.assertEqual((self.runtime / "user" / AGENT).read_text(), changed[AGENT])
        self.next_session()
        self.assertFalse(self.client().sync_units(changed, LINKS))

    def test_an_agent_that_is_gone_leaves_with_the_reload(self):
        self.client().sync_units(FILES, LINKS)
        self.next_session()
        self.assertTrue(self.client().sync_units({}, {}))
        self.assertEqual(self.generate(), set())
        self.assertFalse(self.client().sync_units({}, {}))

    def test_a_change_within_the_session_is_kept_for_the_next(self):
        client = self.client()
        client.sync_units(FILES, LINKS)
        self.assertTrue(client.sync_units({AGENT: FILES[AGENT]}, LINKS))
        self.assertFalse((self.runtime / "user" / TIMER).exists())
        self.assertEqual(self.next_session(), {AGENT, MASK})

    def test_only_generated_units_are_restored(self):
        self.client().sync_units(FILES, LINKS)
        (self.saved / "app-org.example.Other-agent.service").write_text("[Service]\nExecStart=/bin/sh\n")
        (self.saved / "evil.service").write_text(units.HEADER)
        os.symlink("/dev/null", self.saved / "app-org.example.Other-agent.timer")
        self.assertEqual(self.next_session(), {AGENT, TIMER, MASK})

    def test_a_state_folder_that_cannot_be_written_costs_only_the_reload(self):
        self.saved.parent.mkdir(parents=True)
        self.saved.write_text("not a folder")
        self.assertTrue(self.client().sync_units(FILES, LINKS))
        self.assertTrue((self.runtime / "user" / AGENT).exists())


class OrderTests(unittest.TestCase):
    def test_the_desktop_does_not_wait_for_the_service(self):
        unit = (GENERATOR.parents[1] / "data/luma-background.service").read_text()
        self.assertIn("\nWantedBy=graphical-session.target\n", unit)
        self.assertIn("\nBefore=xdg-desktop-autostart.target graphical-session.target\n", unit)


if __name__ == "__main__":
    unittest.main()
