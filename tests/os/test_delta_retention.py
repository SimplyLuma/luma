# SPDX-License-Identifier: Apache-2.0
"""Which static deltas a channel gets and keeps, in a real OSTree repository."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SETUP = """set -euo pipefail
luma_os_repo_root=$1 repo=$2
luma_os_die() { echo "die: $*" >&2; exit 1; }
luma_os_log() { :; }
LUMA_OS_DELTA_PREDECESSORS=3 LUMA_OS_EMPTY_DELTA=0
. "$luma_os_repo_root/scripts/os/lib/channel.sh"
"""


@unittest.skipUnless(shutil.which("ostree"), "ostree is not installed")
class DeltaRetention(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo, tree = Path(folder.name) / "repo", Path(folder.name) / "tree"
        tree.mkdir()
        self.ostree("init", "--mode=archive")
        self.ostree("config", "set", "core.indexed-deltas", "true")
        self.commits = []
        for number in range(6):
            (tree / "file").write_bytes(os.urandom(2000) + bytes(50000))
            self.commits.append(self.ostree("commit", "--branch=nightly", f"--tree=dir={tree}").strip())

    def ostree(self, command, *args):
        return subprocess.run(["ostree", command, f"--repo={self.repo}", *args], check=True,
                              capture_output=True, text=True).stdout

    def helper(self, script):
        return subprocess.run(["bash", "-c", SETUP + script, "test", str(ROOT), str(self.repo)],
                              capture_output=True, text=True)

    def test_the_head_gets_three_and_the_previous_head_keeps_its_own(self):
        c = self.commits
        result = self.helper('luma_os_deltas_wanted "$repo" nightly')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(),
                         [f"{c[4]}-{c[5]}", f"{c[3]}-{c[5]}", f"{c[2]}-{c[5]}", f"{c[3]}-{c[4]}"])

    def test_the_plan_for_a_commit_that_is_not_in_the_repository_yet(self):
        c, new = self.commits, "f" * 64
        result = self.helper(f'luma_os_delta_plan "$repo" {new} {c[5]}')
        self.assertEqual((result.returncode, result.stdout.splitlines()),
                         (0, [f"{c[5]} {new}", f"{c[4]} {new}", f"{c[3]} {new}"]))

    def test_a_new_channel_keeps_what_there_is(self):
        self.ostree("refs", "--create=young", self.commits[1])
        result = self.helper('luma_os_deltas_wanted "$repo" young')
        self.assertEqual((result.returncode, result.stdout.split()), (0, [f"{self.commits[0]}-{self.commits[1]}"]))

    def test_generated_deltas_reach_the_index(self):
        c = self.commits
        for source in c[2:5]:
            self.ostree("static-delta", "generate", f"--from={source}", f"--to={c[5]}")
        self.assertEqual(list((self.repo / "delta-indexes").rglob("*.index")), [])
        result = self.helper(f'luma_os_index_deltas "$repo" {c[5]}')
        self.assertEqual(result.returncode, 0, result.stderr)
        (index,) = (self.repo / "delta-indexes").rglob("*.index")
        for source in c[2:5]:
            self.assertIn(f"{source}-{c[5]}".encode(), index.read_bytes())

    def test_a_planned_delta_missing_from_the_index_stops_the_publication(self):
        c = self.commits
        self.ostree("static-delta", "generate", f"--from={c[4]}", f"--to={c[5]}")
        result = self.helper(f'luma_os_index_deltas "$repo" {c[5]}')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"does not list {c[3]}", result.stderr)

    def test_a_summary_update_drops_a_deleted_delta_from_the_index(self):
        c = self.commits
        self.ostree("static-delta", "generate", f"--from={c[0]}", f"--to={c[1]}")
        self.ostree("summary", "--update")
        self.assertEqual(len(list((self.repo / "delta-indexes").rglob("*.index"))), 1)
        self.ostree("static-delta", "delete", f"{c[0]}-{c[1]}")
        self.ostree("summary", "--update")
        for index in (self.repo / "delta-indexes").rglob("*.index"):
            self.assertNotIn(f"{c[0]}-{c[1]}".encode(), index.read_bytes())


if __name__ == "__main__":
    unittest.main()
