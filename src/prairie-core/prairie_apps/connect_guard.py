# SPDX-License-Identifier: Apache-2.0

"""One rule for every store a device pushes: an empty or recreated store never
deletes the account's copy.

A snapshot push says "this is everything I hold", so a store that was wiped,
recreated or swapped for another reads as "the person deleted everything".
Every push path asks the same two questions before it sends removals:

- Is this the same store? A store created after the last push (a new database
  file, a new store id, none of the rows sent before) is a new device: it sends
  what it has and takes the account's list. Nothing it lacks is deleted.
- Did the count fall by more than half, and by at least MASS_DROP_FLOOR, since
  the last push? Then removals go out only for items the person deleted in the
  app (the app's deletion journal, Recently Deleted, the Trash). Anything else
  is refused, nothing is sent, and the person is told once how to confirm.

Apps that own a store write two small tables beside their own: ``sync_store``
(a random id made when the store is made) and ``sync_deleted`` (the ids the
person deleted, kept for a while). Sync reads both read-only.
"""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import time
import uuid

MASS_DROP_FLOOR = 20
DELETION_JOURNAL_DAYS = 180

SYNC_TABLES = (
    "CREATE TABLE IF NOT EXISTS sync_store(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS sync_deleted(uid TEXT PRIMARY KEY, at INTEGER NOT NULL)",
)


def mass_drop(before: int, after: int, floor: int = MASS_DROP_FLOOR) -> bool:
    """Whether a store lost more than half of what it held, and at least ``floor`` items."""
    return before - after >= floor and after * 2 < before


def recreated(before: set[str], now: set[str], minimum: int = 2) -> bool:
    """A store that kept none of the ids it held before, yet holds something: new rows, a new store."""
    return len(before) >= minimum and bool(now) and not (before & now)


# ── Store identity ──────────────────────────────────────────────────────────

def file_identity(path: Path) -> list | None:
    """The file system's own id and the inode. Not st_dev: btrfs hands that number out anew at every start of the
    computer, and each restart looked like another library."""
    try:
        return [os.statvfs(path).f_fsid, Path(path).stat().st_ino, "fs"]
    except OSError:
        return None


def same_file(recorded, current) -> bool:
    """Whether two file_identity answers name one file. One kept by an earlier version (st_dev, inode) is compared by its inode."""
    if not recorded or not current:
        return recorded == current
    recorded, current = list(recorded), list(current)
    return recorded == current if len(recorded) == len(current) else recorded[1:2] == current[1:2]


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)


def _has_table(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def store_identity(path: Path) -> dict:
    """The store's own id when its app writes one, and the file it lives in."""
    identity: dict = {"file": file_identity(path)}
    if not Path(path).exists():
        return identity
    try:
        connection = _read_only(path)
        try:
            if _has_table(connection, "sync_store"):
                row = connection.execute("SELECT value FROM sync_store WHERE key='id'").fetchone()
                if row:
                    identity["id"] = str(row[0])
        finally:
            connection.close()
    except sqlite3.Error:
        pass
    return identity


def same_store(recorded: dict | None, current: dict) -> bool:
    """False only on evidence: a different store id, or (without ids) a different file."""
    if not recorded:
        return True
    if recorded.get("id") and current.get("id"):
        return recorded["id"] == current["id"]
    if recorded.get("file") and current.get("file"):
        return same_file(recorded["file"], current["file"])
    return True


def deleted_ids(path: Path) -> set[str]:
    """Ids the person deleted in the app (its deletion journal), read-only."""
    if not Path(path).exists():
        return set()
    try:
        connection = _read_only(path)
        try:
            if not _has_table(connection, "sync_deleted"):
                return set()
            return {str(row[0]) for row in connection.execute("SELECT uid FROM sync_deleted")}
        finally:
            connection.close()
    except sqlite3.Error:
        return set()


# ── For the apps that own a store ──────────────────────────────────────────

def prepare_store(connection: sqlite3.Connection) -> None:
    """Make the identity and deletion-journal tables; called where the app makes its own tables."""
    for statement in SYNC_TABLES:
        connection.execute(statement)
    connection.execute("INSERT OR IGNORE INTO sync_store(key, value) VALUES('id', ?)", (uuid.uuid4().hex,))


def journal_deleted(connection: sqlite3.Connection, uids) -> None:
    """Record ids the person deleted, in the app's own transaction; old entries are pruned."""
    now = int(time.time())
    connection.executemany("INSERT OR REPLACE INTO sync_deleted(uid, at) VALUES(?, ?)",
                           ((str(uid), now) for uid in uids))
    connection.execute("DELETE FROM sync_deleted WHERE at < ?", (now - DELETION_JOURNAL_DAYS * 86400,))


# ── Wording ────────────────────────────────────────────────────────────────

def refusal(label: str, gone: int, before: int, how: str) -> str:
    return (f"Refusing to sync {label}: {gone} of the {before} {label} synced before are gone from this device "
            f"{how}. Nothing was sent, so nothing was removed from your other devices. "
            f"If you removed them on purpose, run: luma-connect-sync push --force")


def trashed_paths(environment: dict[str, str] | None = None) -> set[str]:
    """Original paths of files in the person's Trash (freedesktop Trash spec)."""
    from urllib.parse import unquote
    env = os.environ if environment is None else environment
    data_home = Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME", str(Path.home()))) / ".local" / "share")
    found: set[str] = set()
    try:
        entries = list((data_home / "Trash" / "info").glob("*.trashinfo"))
    except OSError:
        return found
    for entry in entries:
        try:
            for line in entry.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Path="):
                    value = unquote(line[5:].strip())
                    found.add(value if value.startswith("/") else str(Path(env.get("HOME", "/")) / value))
                    break
        except OSError:
            continue
    return found
