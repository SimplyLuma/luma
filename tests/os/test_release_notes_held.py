# SPDX-License-Identifier: Apache-2.0
"""A note about an app's next build waits in changes/held/ and is not forgotten there."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/os/lib"))
import release_notes  # noqa: E402

APP = "org.example.Files"
NOTE = "---\ntype: fix\npackages: [files]\n{more}---\nSummary: A headline\nDetails: One sentence.\n"


class Held(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock(pending={"reason": "next build"})
        self.write("changes/held/files.md", NOTE.format(more=f"waits-for: {APP}\n"))

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def lock(self, **more):
        self.write("config/os/app-baseline-lock.json", json.dumps({"applications": {APP: more}}))

    def problems(self):
        return release_notes.held_problems(self.root)

    def test_it_waits_only_while_the_app_has_a_hold(self):
        self.assertEqual(self.problems(), [])
        self.lock()
        self.assertIn("move this file to changes/", self.problems()[0])

    def test_it_must_say_what_it_waits_for(self):
        for more in ("", "waits-for: org.example.Other\n"):
            self.write("changes/held/files.md", NOTE.format(more=more))
            self.assertIn("waits-for must name an app", self.problems()[0])

    def test_it_is_in_no_release_but_its_package_is_named(self):
        def git(*arguments):
            return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.org", *arguments],
                                  check=True, capture_output=True, text=True).stdout.strip()

        def commit():
            git("add", "-A")
            git("commit", "-qm", "x")
            return git("rev-parse", "HEAD")
        git("init", "-q")
        (self.root / "changes/held/files.md").unlink()
        first = commit()
        self.write("changes/held/files.md", NOTE.format(more=f"waits-for: {APP}\n"))
        self.write("changes/other.md", NOTE.format(more="").replace("files", "other"))
        second = commit()
        self.assertEqual(release_notes.fragments_at(str(self.root), second), {"changes/other.md"})
        for name, release in (("old", 1), ("new", 2)):
            self.write(f"{name}.manifest", f"files-1-{release}.noarch a b\nother-1-{release}.noarch a b\n")

        def build(before):
            out = self.root / "notes.json"
            result = subprocess.run(
                [sys.executable, "-B", release_notes.__file__, "build", "--repo", str(self.root), "--from", before, "--to", second,
                 "--previous-manifest", str(self.root / "old.manifest"), "--manifest", str(self.root / "new.manifest"),
                 "--channel", "nightly", "--build-id", "1", "--version", "1", "--nightly-date", "2026-01-01", "--out", str(out)],
                capture_output=True, text=True)
            return result, out
        result, out = build(first)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sections = json.loads(out.read_text())["sections"]
        self.assertEqual({kind: len(rows) for kind, rows in sections.items() if rows}, {"fix": 1})
        # One that was held before already says nothing about a change made since.
        result, _out = build(second)
        self.assertIn("names the changed package files", result.stdout)


if __name__ == "__main__":
    unittest.main()
