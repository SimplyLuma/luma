"""A folder granted to one application never shows in another one's view (real mounts, in a user namespace)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = str(Path(__file__).resolve().parents[1])

KERNEL = r"""
import os, subprocess
from pathlib import Path
from luma_installer import permission_views as views

base = Path(os.environ["BASE"])
views.CLOSED_STUB = base / "closed"
subprocess.run(["mount", "-t", "tmpfs", "tmpfs", str(base / "run")], check=True)
subprocess.run(["mount", "--make-shared", str(base / "run")], check=True)


def start(app):
    view = views.View(app, "1", set())
    for entry in view.entries(set()):
        os.close(views.open_beneath(views.runtime_dir(), views._view_path(str(entry["view"])), create=True))
    views.sync(view.entries(set()))
    # A sandbox receives the keeper's mounts as a slave.
    box = subprocess.Popen(["unshare", "--mount", "--propagation", "slave", "sh", "-c", "echo; exec sleep 60"],
                           stdout=subprocess.PIPE)
    box.stdout.readline()
    return view, box


def sees(view, box):
    return subprocess.run(["nsenter", "-t", str(box.pid), "-m", "ls", str(view.root / "Music")],
                          capture_output=True, text=True, check=True).stdout.split()


one, first = start("app.one")
two, second = start("app.two")
try:
    assert (sees(one, first), sees(two, second)) == ([], []), "shown before any grant"
    views.sync(one.entries({"Music"}))
    assert sees(one, first) == ["song"], "the grant did not reach its own sandbox"
    assert sees(two, second) == [], "the grant reached another application"
    views.sync(two.entries({"Music"}))
    views.sync(one.entries(set()))
    assert sees(one, first) == [], "a revoked folder is still there"
    assert sees(two, second) == ["song"], "revoking took the folder from another application"
finally:
    first.kill()
    second.kill()
print("kernel ok")
"""


class Separate(unittest.TestCase):
    def test_a_grant_stays_with_its_application(self):
        with tempfile.TemporaryDirectory() as root:
            base = Path(os.path.realpath(root))
            for name in ("home/Music", "run", "closed"):
                (base / name).mkdir(parents=True)
            (base / "home/Music/song").write_text("")
            enter = ["unshare", "--user", "--map-root-user", "--mount", "--propagation", "shared"]
            try:
                if subprocess.run([*enter, "mount", "-t", "tmpfs", "tmpfs", str(base / "run")], capture_output=True).returncode:
                    self.skipTest("no user namespaces with mounts here")
            except FileNotFoundError:
                self.skipTest("no unshare")
            done = subprocess.run([*enter, sys.executable, "-c", KERNEL], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "BASE": str(base), "HOME": str(base / "home"), "PYTHONPATH": SOURCE,
                                       "XDG_RUNTIME_DIR": str(base / "run")})
            self.assertEqual(done.stdout.strip(), "kernel ok", done.stderr)


if __name__ == "__main__":
    unittest.main()
