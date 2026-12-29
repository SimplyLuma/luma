"""Installers Luma knows, by their fingerprint or as another version of a known program.

A file in the image and its signed daily update say what a downloaded installer
is, how it installs without asking and what keeps it from working here. It is
looked up on this computer: which files a person opens is nobody else's affair,
so no server is ever asked about one. A file that is not in it is judged by its
own headers (``needs``).
"""
from __future__ import annotations

import re
import shlex
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SHIPPED = Path("/usr/share/luma-relay/known.db")
UPDATED = Path("/var/lib/luma-relay/known.db")
SCHEMA = 2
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


#: Names identify.py has for the same tools.
KINDS = {"wix": "burn"}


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
    #: Where the maker's terms are, "" when nobody wrote that down.
    terms: str = ""
    #: Exactly this file, not only the same program in another version.
    exact: bool = True


def called(name: str, publisher: str) -> str:
    """How a program is called whoever writes it down: "7-Zip 26.06 (x64)" by "Igor Pavlov, Inc."."""
    name = re.sub(r"\(.*?\)|\b(version|v?\d+(\.\d+)+|x64|x86|arm64|64[- ]?bit|32[- ]?bit)\b", " ", name.lower())
    publisher = re.sub(r"\b(the|incorporated|inc|ltd|limited|llc|gmbh|corporation|corp|co|s\.?r\.?o|ag|team|project|"
                       r"foundation|software|contributors|authors|developers)\b", " ", publisher.lower())
    name, publisher = (re.sub(r"[^\w+#]+", "", text) for text in (name, publisher))
    return f"{name}/{publisher}" if name and publisher else ""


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


COLUMNS = "package, name, publisher, kind, quiet, parts, obstacle, terms"


def lookup(sha256: str, *, name: str = "", publisher: str = "", kind: str = "",
           files: tuple[Path, ...] = (UPDATED, SHIPPED)) -> Known | None:
    """This very file; else another version of the program that says it is ``name`` by ``publisher``."""
    databases = [database for database in map(_open, files) if database is not None]
    try:
        for exact in (True, False):
            for database in sorted(databases, key=_stamp, reverse=True):
                if exact:
                    row = database.execute(f"SELECT {COLUMNS} FROM files JOIN packages USING (number) WHERE mark = ?",
                                           (bytes.fromhex(sha256)[:PREFIX],)).fetchone()
                else:
                    rows = database.execute(f"SELECT {COLUMNS} FROM packages WHERE called = ? AND called != '' AND kind = ?",
                                            (called(name, publisher), KINDS.get(kind, kind))).fetchall()
                    row = rows[0] if len({row[0] for row in rows}) == 1 else None
                if row:
                    package, own, maker, sort, quiet, parts, obstacle, terms = row
                    return Known(package, own, maker, sort, _split(quiet), tuple(parts.split()), obstacle, terms, exact)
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


@dataclass(frozen=True)
class Plan:
    """How a file is installed: ``quiet`` switches when it can go without questions, and the terms to name."""
    quiet: tuple[str, ...] = ()
    terms: str = ""
    #: The file itself is known. Otherwise it only says it is this program, by this maker.
    exact: bool = False


def plan(package: Any) -> Plan:
    """Without questions only when we can say whose terms are accepted; else the installer asks itself.

    ``package`` is a WindowsPackage. A switch made for one file is used for that file only.
    """
    if package.suggested_action != "install":
        return Plan()
    found = lookup(package.sha256, name=package.name, publisher=package.publisher, kind=package.maker)
    if found is None or not found.terms:
        return Plan()
    quiet = quiet_arguments(package.maker, found) if found.exact else QUIET.get(package.maker, ())
    return Plan(quiet, found.terms, found.exact) if quiet else Plan()


def quiet_arguments(kind: str, known: Known | None = None) -> tuple[str, ...]:
    """How to install without a question; empty when only the installer's own window will do."""
    if known is not None and known.quiet:
        return known.quiet
    return QUIET.get(known.kind if known is not None else kind, ())
