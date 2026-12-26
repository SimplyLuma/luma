# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Run the provider handoff against a private runtime and a fake user manager."""

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as root:
    d = Path(root)
    stock = Path(sys.executable).resolve()
    digest = hashlib.sha256(stock.read_bytes()).hexdigest()
    replacement = d / "stevia-return"
    replacement.symlink_to(stock)
    script = Path(sys.argv[1]).read_text()
    script = script.replace("/usr/bin/phosh-osk-stevia", str(stock))
    script = script.replace(
        "/usr/local/libexec/luma-titan2e-swipe/stevia-return", str(replacement)
    )
    script = script.replace(
        "f2e1f10248d5f37083f0ad8bdda786aecad2cad0c315a0f24332b30c05ddf823", digest
    )
    (d / "switch").write_text(script)
    manager = d / "systemctl"
    manager.write_text("""#!/bin/sh
set -eu
test "$1" = --user
case "$2" in
  show) echo "$TEST_PID" ;;
  is-active) test -f active ;;
  stop) rm active ;;
  start) grep -q "stevia-return --allow-replacement" systemd/user/*.d/*.conf && touch patched
         touch active ;;
  daemon-reload) : ;;
  *) exit 1 ;;
esac
""")
    manager.chmod(0o700)

    def run(command):
        return subprocess.run(
            ["/bin/sh", "switch", command],
            cwd=d,
            check=False,
            env={
                "XDG_RUNTIME_DIR": root,
                "TEST_PID": str(os.getpid()),
                "PATH": root + ":/usr/bin:/bin",
            },
        ).returncode

    active = d / "active"
    assert run("take") == run("restore") == 0 and not active.exists()
    active.touch()
    assert run("take") == 0 and not active.exists()
    assert run("restore") == 0 and active.exists() and (d / "patched").exists()
    assert not list(d.rglob("*.conf")) and not (d / "titan-glide-restore").exists()
    replacement.unlink()
    assert run("take") != 0 and active.exists()
    print("Provider handoff, cleanup, missing helper and inactive provider OK")
