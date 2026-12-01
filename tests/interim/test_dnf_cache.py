# SPDX-License-Identifier: Apache-2.0
"""tools/interim/ci.py: every job gets its own dnf cache; the shared seed changes only by a whole-directory swap."""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[2] / "tools/interim/ci.py"
spec = importlib.util.spec_from_file_location("interim_ci", CI)
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


def gnu_cp() -> bool:
    return subprocess.run(["cp", "--reflink=auto", "--version"], capture_output=True).returncode == 0


@unittest.skipUnless(gnu_cp(), "needs GNU cp")
class DnfCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="dnf-cache-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.seed = self.dir / "dnf-seed"
        self.rpm(self.seed, "updates", "gcc-1.rpm")
        (self.seed / "updates/repodata").mkdir()
        (self.seed / "updates/repodata/repomd.xml").write_text("old\n")

    def rpm(self, cache: Path, repo: str, name: str, age_days: float = 0) -> Path:
        path = cache / repo / "packages" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def job(self, name: str) -> Path:
        cache = self.dir / name / "dnf-cache"
        cache.parent.mkdir()
        ci.seed_dnf_cache(cache, self.seed)
        return cache

    def test_a_job_deleting_its_packages_leaves_other_jobs_alone(self) -> None:
        a, b = self.job("a"), self.job("b")
        (a / "updates/packages/gcc-1.rpm").unlink()  # keepcache=0 at the end of a's transaction
        self.assertEqual((b / "updates/packages/gcc-1.rpm").read_bytes(), b"gcc-1.rpm")
        self.assertTrue((self.seed / "updates/packages/gcc-1.rpm").exists())

    def test_writes_in_a_job_copy_do_not_reach_the_seed(self) -> None:
        a = self.job("a")
        (a / "updates/repodata/repomd.xml").write_text("job\n")
        self.assertEqual((self.seed / "updates/repodata/repomd.xml").read_text(), "old\n")

    def test_publish_swaps_in_the_job_cache_and_keeps_seed_packages(self) -> None:
        a, b = self.job("a"), self.job("b")
        held = self.seed / "updates/packages/gcc-1.rpm"
        with held.open("rb") as reader:  # a job seeding from the old seed while another publishes
            self.rpm(a, "updates", "glib-2.rpm")
            (a / "updates/repodata/repomd.xml").write_text("new\n")
            ci.publish_dnf_cache(a, self.seed)
            self.assertEqual(reader.read(), b"gcc-1.rpm")
        self.assertFalse(a.exists())
        self.assertEqual((self.seed / "updates/repodata/repomd.xml").read_text(), "new\n")
        self.rpm(b, "fedora", "adwaita-1.rpm")
        ci.publish_dnf_cache(b, self.seed)
        names = sorted(path.name for path in self.seed.glob("*/packages/*"))
        self.assertEqual(names, ["adwaita-1.rpm", "gcc-1.rpm", "glib-2.rpm"])
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), ["a", "b", "dnf-seed", "dnf-seed.lock"])

    def test_prune_drops_old_partial_and_over_cap_packages(self) -> None:
        cache = self.dir / "cache"
        self.rpm(cache, "updates", "new.rpm")
        self.rpm(cache, "updates", "old.rpm", age_days=40)
        self.rpm(cache, "updates", "part.rpm.part")
        ci.prune_dnf_cache(cache, keep_days=30, cap=1 << 20)
        self.assertEqual([path.name for path in cache.glob("*/packages/*")], ["new.rpm"])
        ci.prune_dnf_cache(cache, keep_days=30, cap=1)
        self.assertEqual(list(cache.glob("*/packages/*")), [])

    def test_the_job_keeps_its_downloads(self) -> None:
        script = ci.job_script({"kind": "build", "steps": []})
        self.assertIn("keepcache=True", script)
        self.assertNotIn(str(ci.DNF_CACHE), script)


if __name__ == "__main__":
    unittest.main()
