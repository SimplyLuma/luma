# SPDX-License-Identifier: MPL-2.0
"""Bridge state and events for the session.

Each bridge writes $XDG_RUNTIME_DIR/luma-beam-in/<bridge>.json (current state)
and appends to .../events (JSON lines). luma-beam-in-notify.path turns events
into notifications until luma-nearbyd and the approval card take them over.
Bridges never get the session bus, so this directory is their only channel.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    path = Path(base) / "luma-beam-in"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def state_dir(bridge: str) -> Path:
    base = os.environ.get("STATE_DIRECTORY") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "luma-beam-in")
    path = Path(base.split(":")[0]) / bridge
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def set_state(bridge: str, **state) -> None:
    state.update(bridge=bridge, time=int(time.time()))
    path = runtime_dir() / f"{bridge}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def emit(bridge: str, kind: str, **fields) -> None:
    fields.update(bridge=bridge, kind=kind, time=int(time.time()))
    with open(runtime_dir() / "events", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(fields, sort_keys=True) + "\n")


def read_events(since: int) -> tuple[list[dict], int]:
    path = runtime_dir() / "events"
    try:
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            if since > size:
                since = 0
            fh.seek(since)
            data = fh.read()
    except FileNotFoundError:
        return [], 0
    events = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    return events, since + len(data)
