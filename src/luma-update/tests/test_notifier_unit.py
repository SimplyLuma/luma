# SPDX-License-Identifier: Apache-2.0
"""luma-update-notifier.service starts Python whenever there could be something to say."""
import itertools
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

import fakes  # noqa: F401
from luma_update import notifier
from luma_update.status import Status

UNIT = Path(__file__).resolve().parents[1] / "data/systemd-user/luma-update-notifier.service"


class Condition(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.status, self.state = self.root / "status.json", self.root / "luma-update/notifier.json"

    def starts(self):
        line = next(line for line in UNIT.read_text().splitlines() if line.startswith("ExecCondition="))
        command = shlex.split(line.partition("=")[2])
        self.assertEqual(command[-2:], [str(notifier.STATUS_FILE), "%S/luma-update/notifier.json"])
        status = subprocess.run(["grep", *command[1:-2], str(self.status), str(self.state)]).returncode
        self.assertLess(status, 255)
        return status == 0

    def test_nothing_to_say_starts_nothing(self):
        self.assertFalse(self.starts())
        for state in ("idle", "checking", "available", "downloading", "error"):
            self.status.write_text(Status(state=state, booted_version="1.0.0").to_json())
            self.assertFalse(self.starts(), state)
        notifier.NotifierState(rollback_seen_at=5).save(self.state)
        self.assertFalse(self.starts())

    def test_never_skips_a_notice(self):
        states = [notifier.NotifierState(), notifier.NotifierState(ready_commit="c" * 64, ready_shown_at=10.0),
                  notifier.NotifierState(rollback_seen_at=7)]
        for name, staged, rolled_back, ignored, before in itertools.product(
                ("idle", "downloading", "staged", "restart-required"), ("", "1.0.1"), (0, 7, 1234567890), ("", "1.0.1"), states):
            status = Status(state=name, staged_version=staged, staged_commit="d" * 64 if staged else "",
                            rolled_back_at=rolled_back, rolled_back_version="1.0.1" if rolled_back else "",
                            ignored_version=ignored)
            self.status.write_text(status.to_json())
            before.save(self.state)
            loaded = notifier.NotifierState.load(self.state)
            plan, after = notifier.decide(status.to_json_dict(), notifier.NotifierState.load(self.state), 1e9)
            if plan.show_ready or plan.withdraw_ready or plan.show_rollback or after != loaded:
                self.assertTrue(self.starts(), (name, staged, rolled_back, ignored, before))


if __name__ == "__main__":
    unittest.main()
