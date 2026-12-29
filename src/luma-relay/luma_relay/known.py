"""Windows files Luma knows by their fingerprint.

A file in the image and its signed daily update say what a downloaded installer
is, how it installs without asking and what keeps it from working here. It is
looked up on this computer: which files a person opens is nobody else's affair,
so no server is ever asked about one. A file that is not in it is judged by its
own headers (``needs``).
"""
from __future__ import annotations

import shlex
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SHIPPED = Path("/usr/share/luma-relay/known.db")
UPDATED = Path("/var/lib/luma-relay/known.db")
SCHEMA = 1
#: Eight bytes tell a hundred thousand files apart with room to spare; the name is only a help.
PREFIX = 8

#: What installers of each kind understand as "ask nothing". The rest shows itself.
QUIET = {
    "nsis": ("/S",),
    "inno": ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"),
    "burn": ("/quiet", "/norestart"),
    "wix": ("/quiet", "/norestart"),  # the same tool, as identify.py names it
    "msi": ("/qn", "/norestart"),
    "squirrel": ("--silent",),
}


@dataclass(frozen=True)
class Known:
    package: str
    name: str
    publisher: str
    kind: str
    quiet: tuple[str, ...]
    #: Parts it needs that are not in its own files, as the maker declared them.
    parts: tuple[str, ...]
    #: Why it cannot work here ("driver", "anticheat", ...), "" when nothing speaks against it.
    obstacle: str


def _open(path: Path) -> sqlite3.Connection | None:
    try:
        database = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro&immutable=1", uri=True)
    except sqlite3.Error:
        return None
    try:
        if database.execute("SELECT value FROM about WHERE name='schema'").fetchone() == (str(SCHEMA),):
            return database
    except sqlite3.Error:
        pass
    database.close()
    return None


def _stamp(database: sqlite3.Connection) -> int:
    row = database.execute("SELECT value FROM about WHERE name='made'").fetchone()
    return int(row[0]) if row and str(row[0]).isdigit() else 0


def lookup(sha256: str, *, files: tuple[Path, ...] = (UPDATED, SHIPPED)) -> Known | None:
    databases = [database for database in map(_open, files) if database is not None]
    try:
        for database in sorted(databases, key=_stamp, reverse=True):
            row = database.execute(
                "SELECT package, name, publisher, kind, quiet, parts, obstacle FROM files"
                " JOIN packages USING (number) WHERE mark = ?", (bytes.fromhex(sha256)[:PREFIX],)).fetchone()
            if row:
                package, name, publisher, kind, quiet, parts, obstacle = row
                return Known(package, name, publisher, kind, _split(quiet), tuple(parts.split()), obstacle)
    except (sqlite3.Error, ValueError):
        pass
    finally:
        for database in databases:
            database.close()
    return None


def _split(arguments: str) -> tuple[str, ...]:
    try:
        # Windows paths keep their backslashes.
        return tuple(shlex.split(arguments, posix=False))
    except ValueError:
        return ()


def quiet_arguments(kind: str, known: Known | None = None) -> tuple[str, ...]:
    """How to install without a question; empty when only the installer's own window will do."""
    if known is not None and known.quiet:
        return known.quiet
    return QUIET.get(known.kind if known is not None else kind, ())
