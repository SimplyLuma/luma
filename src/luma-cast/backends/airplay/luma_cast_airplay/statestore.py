# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Per-user files for AirPlay tools: pairings and logs under XDG state.

``$XDG_STATE_HOME/luma-cast/airplay`` (default ``~/.local/state/…``) holds

* ``pairings/<receiver>.json`` — one HomeKit pairing per receiver, mode 0600 in
  a 0700 directory, written atomically;
* ``logs/`` — verbose probe logs, mode 0600.

The session service keeps its credentials in the Secret Service keyring
(``keyring.py``); this store is for the command-line tools, which must work
without a desktop session. Luma-original.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
from pathlib import Path
from typing import Optional

from .pairing import Credentials


class StoreError(Exception):
    pass


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "")
    # The XDG spec says relative paths are invalid and must be ignored.
    root = Path(base) if base and os.path.isabs(base) else Path.home() / ".local" / "state"
    return root / "luma-cast" / "airplay"


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def write_private(path: Path, data: bytes) -> None:
    """Atomically write ``data`` to ``path`` with mode 0600."""
    private_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def receiver_key(*candidates: Optional[str]) -> str:
    for value in candidates:
        if value:
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(value)).strip("._")[:120]
            if safe:
                return safe
    return "receiver"


class PairingStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = (root or state_dir()) / "pairings"

    def path(self, key: str) -> Path:
        return self.root / f"{receiver_key(key)}.json"

    def load(self, key: str) -> Optional[Credentials]:
        path = self.path(key)
        if not path.exists():
            return None
        try:
            if path.stat().st_mode & 0o077:
                os.chmod(path, 0o600)
            data = json.loads(path.read_text(encoding="utf-8"))
            return Credentials(
                client_id=bytes.fromhex(data["client_id"]),
                ltsk=bytes.fromhex(data["client_ltsk"]),
                atv_id=bytes.fromhex(data["receiver_id"]),
                atv_ltpk=bytes.fromhex(data["receiver_ltpk"]),
            )
        except Exception as exc:  # noqa: BLE001
            raise StoreError(f"unreadable pairing file {path}: {type(exc).__name__}") from exc

    def save(self, key: str, creds: Credentials, meta: Optional[dict] = None) -> Path:
        path = self.path(key)
        record = {
            "format": 1,
            "created": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "receiver": meta or {},
            "client_id": creds.client_id.hex(),
            "client_ltsk": creds.ltsk.hex(),
            "receiver_id": creds.atv_id.hex(),
            "receiver_ltpk": creds.atv_ltpk.hex(),
        }
        write_private(path, (json.dumps(record, indent=2) + "\n").encode())
        return path

    def forget(self, key: str) -> bool:
        path = self.path(key)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
