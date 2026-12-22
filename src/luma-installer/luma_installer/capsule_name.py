# SPDX-License-Identifier: Apache-2.0
"""The name of an application's capsule: one launch at a time, and no leftover in its way.

Podman refuses to start a capsule while its name is in use. A computer that
goes down while Podman is creating or removing the capsule can leave the name
behind with nothing running under it: a container only the storage knows
(`podman ps --external` says Storage), or a half-removed one. `podman
container inspect` fails for both, and every later start would be refused.

A launch claims the name before it starts the capsule and keeps the claim until
the application has ended. While it holds the claim no other launch is
creating a container under that name, so what is in the way and not running is
a leftover. It is looked for only after Podman has refused the name; an
ordinary start runs no extra command.
"""
from __future__ import annotations

import fcntl
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

#: Podman's own failure, as opposed to the application's.
ENGINE_FAILED = 125
#: Storage has the name ("the container name "x" is already in use by"), or only
#: Podman's own records do ("name "x" is in use: container already exists").
NAME_IN_USE = re.compile(r'name "[^"]*" is (?:already )?in use')
#: How long a launch waits for one that is already opening the application. The
#: first start of a large capsule copies its layers for the person's user ID.
WAIT_SECONDS = 60.0
POLL_SECONDS = 0.1


def running(name: str) -> bool:
    try:
        state = subprocess.run(["podman", "container", "inspect", "--format", "{{.State.Running}}", name],
                               capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return False
    return state.returncode == 0 and state.stdout.strip() == "true"


def claim(runtime: Path, name: str, is_running: Callable[[], bool], wait: float = WAIT_SECONDS) -> IO[str] | None:
    """This launch's claim on the name, held until closed.

    None when another launch has it: its capsule is running now, or it has not
    come up in `wait` seconds. The kernel drops a claim with its process.
    """
    folder = runtime / "luma-capsules"
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Not inherited: Podman's monitor would keep the claim after the launch.
        handle = open(folder / f"{name}.lock", "a")
    except OSError:
        return None
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if is_running() or time.monotonic() >= deadline:
                handle.close()
                return None
            time.sleep(POLL_SECONDS)
        except OSError:
            handle.close()
            return None


def refused(status: int, stderr: list[str], captured: bool) -> bool:
    """Whether Podman would not start the capsule because its name is in use.

    A terminal keeps the error output, so there the status alone has to do;
    `clear_leftover` then finds nothing if the reason was another.
    """
    return status == ENGINE_FAILED and (not captured or bool(NAME_IN_USE.search("\n".join(stderr))))


def clear_leftover(name: str) -> bool:
    """Remove what is left under the name; only for the holder of its claim.

    Without --force Podman itself refuses to remove a running container. Only
    the container goes: the person's data is in folders bound into it.
    """
    try:
        return subprocess.run(["podman", "rm", name], capture_output=True, check=False).returncode == 0
    except OSError:
        return False
