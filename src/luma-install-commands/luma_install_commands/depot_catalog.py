# SPDX-License-Identifier: MPL-2.0
"""Depot's application catalogue, read as a name-to-source hint only.

dnf and apt resolve against Fedora's own repositories first, exactly as
Fedora itself does. Only a name neither dnf5 nor the Debian name table can
place is looked up here, so a browser or other application Fedora does not
package (Vivaldi, say) routes to the same source Depot's app store would
offer -- usually Flathub, sometimes a vendor repository already enabled on
this computer -- instead of a plain "not found".

This module never authorizes an install by itself and does not verify the
catalogue's signature the way Depot's own app store does (see
``luma_installer.depot_catalog`` in luma-application-installer, the verified
reader): it only turns a name into a backend and a source id. The actual
trust boundary stays where it already is for every path here -- flatpak's
own signature check of the Flathub remote configured by this package
(``data/flathub.flatpakrepo``) for a Flatpak result, and dnf5's own
resolution against repositories already enabled and trusted on this
computer for an rpm result. A tampered or stale catalogue file can only ever
point at a name in one of those two places a person could have typed
themselves; it cannot make either backend install something unsigned.
"""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import dataclass
from pathlib import Path

#: Where Depot's own package (luma-application-installer) installs the
#: catalogue; read directly rather than duplicated. Schema 4 first (the
#: shape both current catalogues use), the older schema 3 file otherwise.
DATA_DIRECTORY = Path(os.environ.get("LUMA_DEPOT_DATA_DIRECTORY", "/usr/share/luma/installer"))
CANDIDATES = (DATA_DIRECTORY / "depot-catalog-4.json", DATA_DIRECTORY / "depot-catalog.json")

#: Backends this reader can point a package-manager front end at: a Flatpak
#: install (Flathub, verified by flatpak itself) or an rpm already reachable
#: through a repository dnf5 has enabled. 'deb', 'download' and other
#: backends have no address a shell command can install from; Depot's own
#: installer handles those.
AUTOMATABLE = frozenset({"flatpak", "rpm"})

#: Luma only ships x86_64 and aarch64; normalize the odd platforms that spell
#: the second one differently (macOS' own Python, used in development).
_ARCH = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine(), platform.machine())


@dataclass(frozen=True)
class Match:
    id: str
    name: str
    backend: str
    source_id: str
    repository: str
    branch: str = "stable"


def _load(paths=CANDIDATES) -> list[dict]:
    for path in paths:
        try:
            with open(path, "rb") as stream:
                content = stream.read(8 * 1024 * 1024 + 1)
        except OSError:
            continue
        if len(content) > 8 * 1024 * 1024:
            continue
        try:
            document = json.loads(content)
        except ValueError:
            continue
        applications = document.get("applications")
        if isinstance(applications, list):
            return applications
    return []


#: Words packagers add to an application's name without meaning another
#: application (``vivaldi-stable``, ``spotify-client``). Anything else that is
#: added names another edition or application (``brave-origin-nightly``,
#: ``vlc-plugin-x``) and is never installed in its place.
_PACKAGING_WORDS = frozenset({"app", "bin", "browser", "client", "desktop", "installer", "launcher", "stable"})


def _base(value: str) -> tuple[str, ...]:
    words = [word for word in re.split(r"[-_ ]+", value.lower()) if word]
    while len(words) > 1 and words[-1] in _PACKAGING_WORDS:
        words.pop()
    return tuple(words)


def same_app(target: str, value: str) -> bool:
    """``target`` names the same application as ``value``, packaging words aside."""
    return bool(_base(target)) and _base(target) == _base(value)


def _related(target: str, value: str) -> bool:
    """One name begins with the other: worth a hint, never an install."""
    short, long = sorted((_base(target), _base(value)), key=len)
    return bool(short) and long[:len(short)] == short


def _matches(paths) -> list[Match]:
    out: list[Match] = []
    for row in _load(paths):
        if not isinstance(row, dict) or row.get("backend") not in AUTOMATABLE:
            continue
        architectures = row.get("architectures")
        if isinstance(architectures, list) and architectures and _ARCH not in architectures:
            continue
        row_id, row_name = str(row.get("id", "")), str(row.get("name", ""))
        source_id = row.get("source_id")
        if not row_id or not row_name or not source_id:
            continue
        out.append(Match(row_id, row_name, row["backend"], str(source_id), str(row.get("repository", "")),
                         str(row.get("branch") or "stable")))
    return out


def find(name: str, *, paths=CANDIDATES) -> list[Match]:
    """Catalogue entries for the application ``name``, exact names first."""
    target = name.strip().lower()
    if not target:
        return []
    rows = _matches(paths)
    return [row for row in rows if target in (row.id.lower(), row.name.lower())] or \
        [row for row in rows if same_app(target, row.id) or same_app(target, row.name)]


def similar(name: str, *, paths=CANDIDATES) -> list[Match]:
    """Entries whose name is only related to ``name``: another edition or app."""
    if find(name, paths=paths):
        return []
    return [row for row in _matches(paths) if _related(name, row.id) or _related(name, row.name)]


def similar_note(name: str, program: str, *, paths=CANDIDATES) -> str:
    """One line for a name that was not found but resembles something in Depot."""
    rows = similar(name, paths=paths)[:3]
    if not rows:
        return ""
    return (f"Depot has {', '.join(row.name for row in rows)}, which can be a different app than {name}, so nothing "
            f"was installed. If that is the one you want: sudo {program} install {rows[0].id}")
