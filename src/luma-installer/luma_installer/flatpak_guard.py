# SPDX-License-Identifier: Apache-2.0
"""What no Flatpak reaches, whatever its bundle declares.

Luma keeps its own records in the person's folders: the permission backups
and installer state (``~/.local/share/luma``), the running applications' views
(``$XDG_RUNTIME_DIR/luma-permissions``), the sound servers' sockets. Flatpak's
own overrides, the person's autostart entries and user services decide what
runs on the host. A bundle may declare any of these as a filesystem; this
person's global Flatpak override takes each of them away again
(``--nofilesystem``), for every Flatpak, user or system installed (flatpak
always reads the person's global override).

A global override is matched by the way a path is written, so each place is
listed in every spelling a bundle could use for it: ``xdg-data/luma``,
``~/.local/share/luma`` and its absolute path. ``luma-flatpak-guard.service``
writes what is missing at every sign-in, and ``luma-flatpak-guard.path`` again
whenever Flatpak's overrides change, so an update needs nothing from the
person and a removed entry comes back. Entries already there are left alone,
so the person's own global settings stay as they are.
"""
from __future__ import annotations

import configparser
import os
import subprocess
import sys
from pathlib import Path

# Relative to the data, configuration and runtime folders.
DATA = ("luma", "flatpak")
CONFIG = ("autostart", "systemd", "environment.d")
# Luma's runtime folders and the session's own: Flatpak's instance records and
# bus proxies, the session bus and user manager, the keyring's control socket.
# Not luma-viola and luma-native-messaging: Viola is given its own parts of those.
RUNTIME = ("luma-permissions", "luma-sound", "luma-refused", "luma-installer-bus", "luma-apps", "luma-relay",
           "luma-shell", "luma-keyring", "luma-android", "luma-android-rdp", "luma-application-installer",
           ".flatpak", ".dbus-proxy", "bus", "systemd", "keyring")


def _homes() -> list[Path]:
    """The home folder as the environment writes it and as it really is (/home -> /var/home)."""
    found: list[Path] = []
    for value in (os.environ.get("HOME") or str(Path.home()), str(Path.home().resolve())):
        path = Path(value)
        if path not in found:
            found.append(path)
    return found


def guarded(*, uid: int | None = None) -> list[str]:
    """Every spelling of every guarded place, as ``--nofilesystem`` takes it."""
    uid = os.getuid() if uid is None else uid
    homes = _homes()
    data_home = os.environ.get("XDG_DATA_HOME") or ""
    config_home = os.environ.get("XDG_CONFIG_HOME") or ""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    paths: list[str] = []
    for name in DATA:
        paths += [f"xdg-data/{name}", f"~/.local/share/{name}", *[f"{home}/.local/share/{name}" for home in homes]]
        if data_home:
            paths.append(f"{data_home}/{name}")
    for name in CONFIG:
        paths += [f"xdg-config/{name}", f"~/.config/{name}", *[f"{home}/.config/{name}" for home in homes]]
        if config_home:
            paths.append(f"{config_home}/{name}")
    for name in RUNTIME:
        paths += [f"xdg-run/{name}", f"{runtime}/{name}"]
    return list(dict.fromkeys(path.rstrip("/") for path in paths))


def global_override(data_home: Path | None = None) -> Path:
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return data_home / "flatpak" / "overrides" / "global"


def current(path: Path) -> list[str]:
    """The filesystems entries of a Flatpak override file ("!" marks a removal)."""
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment]
    try:
        parser.read_string(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, configparser.Error):
        return []
    value = parser.get("Context", "filesystems", fallback="")
    return [item.strip() for item in value.split(";") if item.strip()]


def missing(path: Path | None = None) -> list[str]:
    entries = set(current(path or global_override()))
    return [place for place in guarded() if f"!{place}" not in entries]


def assert_global(*, runner=subprocess.run, path: Path | None = None) -> list[str]:
    """Add whatever guarded place this person's global override lacks. Returns what was added."""
    absent = missing(path)
    if not absent:
        return []
    done = runner(["flatpak", "override", "--user", *[f"--nofilesystem={place}" for place in absent]],
                  capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise OSError(f"flatpak override: {(done.stderr or '').strip()[-300:]}")
    return absent


def main(argv: list[str] | None = None) -> int:
    try:
        added = assert_global()
    except (OSError, subprocess.SubprocessError) as error:
        print(f"luma-flatpak-guard: {error}", file=sys.stderr)
        return 1
    if added:
        print(f"luma-flatpak-guard: kept from every Flatpak: {', '.join(added)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
