# SPDX-License-Identifier: Apache-2.0
"""tools/interim/run-locked.sh: a branch lock ends with its job, whatever the job leaves running."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN_LOCKED = Path(__file__).resolve().parents[2] / "tools/interim/run-locked.sh"
# A job that leaves a daemon behind, as a test's gpg-agent did: detached, still running after the job exits.
DAEMON = 'setsid sleep 60 > /dev/null 2>&1 < /dev/null & echo $! > "$PIDFILE"'


@unittest.skipUnless(shutil.which("flock") and shutil.which("setsid"), "needs util-linux flock and setsid")
class RunLockedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="run-locked-"))
        self.lock = self.dir / "branch.lock"
        self.pidfile = self.dir / "daemon.pid"
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self.kill_daemon)

    def kill_daemon(self) -> None:
        try:
            os.kill(int(self.pidfile.read_text()), signal.SIGTERM)
        except (OSError, ValueError):
            pass

    def free(self) -> bool:
        return subprocess.run(["flock", "-n", str(self.lock), "true"]).returncode == 0

    def daemon_alive(self) -> bool:
        try:
            os.kill(int(self.pidfile.read_text()), 0)
            return True
        except (OSError, ValueError):
            return False

    def test_a_daemon_the_job_started_does_not_keep_the_lock(self) -> None:
        env = {**os.environ, "PIDFILE": str(self.pidfile)}
        done = subprocess.run([str(RUN_LOCKED), str(self.lock), "bash", "-c", DAEMON], env=env)
        self.assertEqual(done.returncode, 0)
        self.assertTrue(self.daemon_alive(), "the daemon outlives the job")
        self.assertTrue(self.free(), "the lock ended with the job")

    def test_the_old_way_kept_the_lock(self) -> None:
        """What merge-branch.sh did before (exec 7> lock; flock 7): the daemon inherits fd 7 and holds the lock."""
        env = {**os.environ, "PIDFILE": str(self.pidfile), "LOCK": str(self.lock)}
        subprocess.run(["bash", "-c", 'exec 7> "$LOCK"; flock -n 7; ' + DAEMON], env=env, check=True)
        self.assertTrue(self.daemon_alive())
        self.assertFalse(self.free(), "the daemon still holds the lock")

    def test_a_second_run_is_refused_while_one_runs(self) -> None:
        # The first job says when it runs (so holds the lock) and ends when its stdin closes. Probing the lock
        # with flock -n instead raced the first run's own flock -n: the probe won, the first run exited 75.
        first = subprocess.Popen(
            [str(RUN_LOCKED), str(self.lock), "sh", "-c", "echo held; exec cat > /dev/null"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual(first.stdout.readline(), "held\n")
            second = subprocess.run([str(RUN_LOCKED), str(self.lock), "true"])
            self.assertEqual(second.returncode, 75)
        finally:
            first.stdin.close()
            first.stdout.close()
            self.assertEqual(first.wait(timeout=10), 0)
        self.assertEqual(subprocess.run([str(RUN_LOCKED), str(self.lock), "true"]).returncode, 0)

    def test_the_command_exit_status_comes_back(self) -> None:
        self.assertEqual(subprocess.run([str(RUN_LOCKED), str(self.lock), "bash", "-c", "exit 3"]).returncode, 3)


if __name__ == "__main__":
    unittest.main()
