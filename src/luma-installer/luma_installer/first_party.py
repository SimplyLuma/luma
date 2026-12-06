# SPDX-License-Identifier: Apache-2.0
"""Which apps are Luma's own, and what that means for permission questions.

One definition for every permission path. A first-party app is one whose ID is
in the maintained role list (``native_app_roles.APPS``: catalogues and
home-directory files cannot extend it) and that the system installed: the
Flatpak installed system-wide from the pinned ``luma`` remote with no
same-named copy for the person (``flatpak_guard.luma_origin``), or the native
host build, whose entry the caller has found in a system location.

First-party apps are never asked for a permission. The system grants what
they need and keeps it granted; only third-party apps get questions.
"""
from __future__ import annotations

import sys
from pathlib import Path

from .native_app_roles import APPS

#: (table, id, value) rows of the portal permission store that a question
#: would otherwise fill in: the Background portal, and the camera and
#: microphone access checks (xdg-desktop-portal's camera portal, and
#: application-sound.lua for recordings).
GRANTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("background", "background", ("yes",)),
    ("devices", "camera", ("yes",)),
    ("devices", "microphone", ("yes",)),
)


def is_first_party(app_id: str, *, flatpak: bool = True, data_home: Path | None = None,
                   installation: Path | None = None) -> bool:
    """Whether ``app_id`` is Luma's own app as installed here.

    ``flatpak=False`` is for a native host app whose desktop entry and
    declaration the caller already found in system locations.
    """
    if not isinstance(app_id, str) or app_id not in APPS:
        return False
    if not flatpak:
        return True
    from .flatpak_guard import luma_origin
    return luma_origin(app_id, data_home, base=installation)


def installed(*, data_home: Path | None = None, installation: Path | None = None) -> list[str]:
    """First-party Flatpaks installed in the system installation."""
    from .flatpak_guard import SYSTEM_INSTALLATION
    root = (installation or SYSTEM_INSTALLATION) / "app"
    return sorted(app for app in APPS if (root / app).is_dir()
                  and is_first_party(app, data_home=data_home, installation=installation))


def grant(apps, store) -> list[tuple[str, str, str]]:
    """Write every grant for ``apps`` into ``store`` (``app_permissions.PortalStore``).

    Idempotent: a row that already says so is left alone. A refusal recorded
    earlier (a question answered before this rule, or a portal tool) is
    replaced, since first-party apps cannot be refused in the normal UI.
    Returns what changed as (table, id, app).
    """
    changed = []
    apps = [app for app in apps if app in APPS]
    for table, entry, value in GRANTS:
        current = store.lookup(table, entry)
        for app in apps:
            if list(current.get(app, ())) == list(value):
                continue
            store.set(table, entry, app, list(value))
            changed.append((table, entry, app))
    return changed


def grant_installed(store=None) -> list[tuple[str, str, str]]:
    """At sign-in and after every install: grant every installed first-party Flatpak. Never raises."""
    try:
        apps = installed()
        if not apps:
            return []
        if store is None:
            from .app_permissions import PortalStore
            store = PortalStore()
        return grant(apps, store)
    except Exception as error:  # noqa: BLE001 - a missing session bus must not fail the guard
        print(f"luma-first-party: could not grant first-party apps: {error}", file=sys.stderr)
        return []
