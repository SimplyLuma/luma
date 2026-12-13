# SPDX-License-Identifier: Apache-2.0
"""One plain notification when something a person gave a Flatpak stays closed to it.

``add`` keeps what is owed in Luma's own folder until a notification server has
taken it (the guard also runs before the desktop is up), so nothing is closed
silently and nothing is said twice.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def _path() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return data / "luma/installer/flatpak-guard/notices.json"


def _read() -> dict[str, list[str]]:
    try:
        owed = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {app: [word for word in words if isinstance(word, str)] for app, words in owed.items()
            if isinstance(words, list)} if isinstance(owed, dict) else {}


def _write(owed: dict[str, list[str]]) -> None:
    path = _path()
    if not owed:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(owed, sort_keys=True), encoding="utf-8")


def add(app: str, words: list[str]) -> None:
    owed = _read()
    owed[app] = list(dict.fromkeys([*owed.get(app, []), *words]))
    _write(owed)


def _name(app: str) -> str:
    try:
        import gi
        gi.require_version("GioUnix", "2.0")
        from gi.repository import GioUnix
        found = GioUnix.DesktopAppInfo.new(f"{app}.desktop")
        if found is not None:
            return found.get_display_name()
    except Exception:  # noqa: BLE001 - the ID's last word will do
        pass
    return app.rsplit(".", 1)[-1]


def text(name: str, words: list[str]) -> tuple[str, str]:
    listed = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
    return (f"Some places stay closed to {name}",
            f"Luma keeps every app out of {listed}. Everything else you gave {name} still works.")


def _ready() -> bool:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                         GLib.Variant("(s)", ("org.freedesktop.Notifications",)), None, 0, 3000, None).unpack()[0]


def deliver(send=None) -> None:
    """Say what is owed. Kept for the next run where nothing can show it yet."""
    owed = _read()
    if not owed:
        return
    if send is None:
        try:
            if not _ready():
                return
        except Exception:  # noqa: BLE001 - no session bus
            return
        from .launch_guard import notify
        send = notify
    for app, words in sorted(owed.items()):
        if send(*text(_name(app), words), app):
            del owed[app]
    _write(owed)
