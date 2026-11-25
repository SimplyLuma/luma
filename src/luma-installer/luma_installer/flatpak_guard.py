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
whenever Flatpak's overrides or installed applications change, so an update
needs nothing from the person and a removed entry comes back. Entries already
there are left alone, so the person's own global settings stay as they are.

Flatpak hides a place by covering it, and still shows a deeper place a bundle
declares inside it (an export of ``xdg-data/luma/installer`` is mounted on
top of the cover). So each installed application's own declarations are read
too, and one that points into a guarded place is taken away by the same name
in that application's override (``declared_exclusions``); a removal by the
exact name always wins. ``flatpak_permissions`` keeps those lines when it
rewrites an application's override.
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


_MODES = (":ro", ":rw", ":create")


def _base(item: str) -> str:
    for mode in _MODES:
        if item.endswith(mode):
            return item[: -len(mode)]
    return item


def _resolve(item: str, uid: int) -> str:
    """Where a declared filesystem lands on the host, or "" when it is not a single place."""
    home = Path.home()
    data_home = os.environ.get("XDG_DATA_HOME") or str(home / ".local/share")
    config_home = os.environ.get("XDG_CONFIG_HOME") or str(home / ".config")
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    for prefix, root in (("xdg-data/", data_home), ("xdg-config/", config_home), ("xdg-run/", runtime),
                         ("~/", str(home))):
        if item.startswith(prefix):
            return os.path.join(root, item[len(prefix):])
    return item if item.startswith("/") else ""


def _guarded_roots(uid: int) -> list[str]:
    roots = []
    for place in guarded(uid=uid):
        path = _resolve(place, uid)
        if path:
            roots.append(os.path.realpath(path))
    return list(dict.fromkeys(roots))


def declared_exclusions(declared: list[str], *, uid: int | None = None) -> list[str]:
    """The declared filesystems that land in or below a guarded place, by the name the bundle used."""
    uid = os.getuid() if uid is None else uid
    roots = _guarded_roots(uid)
    found = []
    for item in declared:
        item = item.strip()
        if not item or item.startswith("!"):
            continue
        name = _base(item)
        path = _resolve(name, uid)
        if not path:
            continue
        real = os.path.realpath(path)
        if any(real == root or real.startswith(root + "/") for root in roots):
            found.append(name)
    return list(dict.fromkeys(found))


SYSTEM_INSTALLATION = Path("/var/lib/flatpak")
SYSTEM_OVERRIDES = SYSTEM_INSTALLATION / "overrides"


# Luma's own system applications that share exactly one place inside Luma's data
# with their native counterparts (packaging/flatpak). Kept only for the copy
# installed system-wide from Luma's signed remote, never for a same-named bundle
# a person installed for themselves.
FIRST_PARTY_SHARED = {"org.projectluma.Phone": ("xdg-data/luma/phone",)}
LUMA_REMOTE = "luma"


def installed_metadata(data_home: Path | None = None) -> dict[str, str]:
    """Application ID -> its deployed metadata, user and system installations."""
    return {app: texts[-1] for app, (texts, _shared) in installed(data_home).items()}


def _origin(deploy: Path) -> str:
    try:
        return deploy.read_bytes()[:256].split(b"\0", 1)[0].decode("utf-8", "replace")
    except OSError:
        return ""


def installed(data_home: Path | None = None) -> dict[str, tuple[list[str], tuple[str, ...]]]:
    """Application ID -> (the metadata of each installed copy, what it may keep inside a guarded place).

    Metadata of both installations is joined: the person's override applies to
    either copy, so it must cover what either declares."""
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    found: dict[str, list[str]] = {}
    system_luma: set[str] = set()
    user_apps: set[str] = set()
    for base, system in ((SYSTEM_INSTALLATION, True), (data_home / "flatpak", False)):
        try:
            entries = sorted((base / "app").iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                found.setdefault(entry.name, []).append((entry / "current/active/metadata").read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                continue
            if system and _origin(entry / "current/active/deploy") == LUMA_REMOTE:
                system_luma.add(entry.name)
            if not system:
                user_apps.add(entry.name)
    result = {}
    for app, texts in found.items():
        shared = FIRST_PARTY_SHARED.get(app, ()) if app in system_luma and app not in user_apps else ()
        result[app] = (texts, shared)
    return result


def assert_applications(*, runner=subprocess.run, data_home: Path | None = None) -> dict[str, list[str]]:
    """Take away, in each application's own override, what it declares inside a guarded place."""
    from .flatpak_permissions import _APP_ID, filesystems_from_metadata
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    added: dict[str, list[str]] = {}
    for app, (metadata, shared) in installed(data_home).items():
        if not _APP_ID.fullmatch(app):
            continue
        override = data_home / "flatpak" / "overrides" / app
        # What it gets: its metadata, then the system's and this person's overrides for it.
        effective = [item for text in metadata for item in filesystems_from_metadata(text)]
        effective += [*current(SYSTEM_OVERRIDES / app), *current(override)]
        wanted = [name for name in declared_exclusions(effective) if name not in shared]
        present = set(current(override))
        absent = [name for name in wanted if f"!{name}" not in present]
        if not absent:
            continue
        done = runner(["flatpak", "override", "--user", *[f"--nofilesystem={name}" for name in absent], app],
                      capture_output=True, text=True, timeout=60)
        if done.returncode:
            raise OSError(f"flatpak override {app}: {(done.stderr or '').strip()[-300:]}")
        added[app] = absent
    return added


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


def refresh() -> None:
    """After Luma installs or updates a Flatpak: the guard, before it can start. Never raises."""
    try:
        assert_global()
        assert_applications()
    except (OSError, subprocess.SubprocessError, ImportError) as error:
        print(f"luma-flatpak-guard: {error}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    code = 0
    try:
        added = assert_global()
        if added:
            print(f"luma-flatpak-guard: kept from every Flatpak: {', '.join(added)}")
    except (OSError, subprocess.SubprocessError) as error:
        print(f"luma-flatpak-guard: {error}", file=sys.stderr)
        code = 1
    try:
        for app, names in assert_applications().items():
            print(f"luma-flatpak-guard: kept from {app}: {', '.join(names)}")
    except (OSError, subprocess.SubprocessError) as error:
        print(f"luma-flatpak-guard: {error}", file=sys.stderr)
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
