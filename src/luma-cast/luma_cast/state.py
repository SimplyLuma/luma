# SPDX-License-Identifier: MPL-2.0
"""Remembered devices on disk: $XDG_STATE_HOME/luma-cast/devices.json."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .devices import Remembered

VERSION = 1


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return Path(base) / "luma-cast"


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    path = Path(base) / "luma-cast"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


class DeviceStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_dir() / "devices.json"

    def load(self) -> dict[str, Remembered]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return {}
        devices = data.get("devices", {})
        return {str(k): Remembered.from_json(str(k), v) for k, v in devices.items() if isinstance(v, dict)}

    def save(self, remembered: dict[str, Remembered]) -> None:
        payload = {"version": VERSION,
                   "devices": {k: v.to_json() for k, v in sorted(remembered.items()) if v.remembered}}
        atomic_write(self.path, json.dumps(payload, indent=1, sort_keys=True) + "\n")
