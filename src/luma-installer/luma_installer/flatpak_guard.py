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
    # flatpak's xdg-run is always /run/user/UID, whatever the environment says.
    runtimes = list(dict.fromkeys([f"/run/user/{uid}", os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"]))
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
        paths += [f"xdg-run/{name}", *[f"{runtime}/{name}" for runtime in runtimes]]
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
    runtime = f"/run/user/{uid}"  # flatpak_get_real_xdg_runtime_dir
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


def declared_exclusions(declared: list[str], *, uid: int | None = None, unescape: bool = False) -> list[str]:
    """The filesystems that land in or below a guarded place, by the name given.

    With ``unescape``, names are flatpak's canonical ones (``merged_filesystems``)
    and are read the way flatpak reads them."""
    uid = os.getuid() if uid is None else uid
    roots = _guarded_roots(uid)
    found = []
    for item in declared:
        item = item.strip()
        if not item or item.startswith("!"):
            continue
        name = _base(item)
        path = _resolve(_unescape(name) if unescape else name, uid)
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
    return {app: texts[-1] for app, (texts, _shared, _where) in installed(data_home).items()}


def _origin(deploy: Path) -> str:
    try:
        return deploy.read_bytes()[:256].split(b"\0", 1)[0].decode("utf-8", "replace")
    except OSError:
        return ""


def installed(data_home: Path | None = None) -> dict[str, tuple[list[str], tuple[str, ...], list[str]]]:
    """Application ID -> (the metadata of each installed copy, what it may keep inside a guarded
    place, its installations: "system", "user").

    Metadata of both installations is joined: the person's override applies to
    either copy, so it must cover what either declares."""
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    found: dict[str, list[str]] = {}
    where: dict[str, list[str]] = {}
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
            where.setdefault(entry.name, []).append("system" if system else "user")
            if system and _origin(entry / "current/active/deploy") == LUMA_REMOTE:
                system_luma.add(entry.name)
            if not system:
                user_apps.add(entry.name)
    result = {}
    for app, texts in found.items():
        shared = FIRST_PARTY_SHARED.get(app, ()) if app in system_luma and app not in user_apps else ()
        result[app] = (texts, shared, where.get(app, []))
    return result


def _unescape(key: str) -> str:
    """flatpak writes ':' and '\\' in a path escaped with a backslash."""
    out, escaped = [], False
    for character in key:
        if escaped or character != "\\":
            out.append(character)
            escaped = False
        else:
            escaped = True
    return "".join(out)


def merged_filesystems(app: str, installation: str, *, runner=subprocess.run) -> list[str]:
    """What flatpak itself will give the application: runtime, metadata and every override
    merged, each place in flatpak's own canonical spelling (``flatpak info --show-permissions``)."""
    done = runner(["flatpak", "info", f"--{installation}", "--show-permissions", app],
                  capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise OSError(f"flatpak info {app}: {(done.stderr or '').strip()[-300:]}")
    for line in (done.stdout or "").splitlines():
        if line.startswith("filesystems="):
            return [item for item in line.split("=", 1)[1].split(";") if item and not item.startswith("!")]
    return []


# Parents that reach Luma's places: the global override covers these children
# for every Flatpak; an application given one gets the cover in its own
# override too, so nothing it or anyone writes there can lift it.
PARENTS = ("home", "host")
CORE = tuple(f"xdg-data/{name}" for name in DATA) + tuple(f"xdg-config/{name}" for name in CONFIG)


def guard_application(app: str, installations: list[str], shared: tuple[str, ...] = (), *,
                      runner=subprocess.run, data_home: Path | None = None) -> list[str]:
    """Take away, in the application's own override, what flatpak would give it inside a guarded place.

    The places are read as flatpak merges and spells them (runtime, metadata,
    every override), never parsed from the bundle's own text, so no spelling,
    escape or runtime hides one; a name already taken away no longer shows,
    so nothing is written twice."""
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    merged = [key for installation in installations for key in merged_filesystems(app, installation, runner=runner)]
    wanted = [key for key in declared_exclusions(merged, unescape=True) if key not in shared]
    if any(_base(key) in PARENTS for key in merged):
        present = set(current(data_home / "flatpak" / "overrides" / app))
        wanted += [key for key in CORE if f"!{key}" not in present and key not in wanted]
    if not wanted:
        return []
    done = runner(["flatpak", "override", "--user", *[f"--nofilesystem={key}" for key in wanted], app],
                  capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise OSError(f"flatpak override {app}: {(done.stderr or '').strip()[-300:]}")
    return wanted


def assert_applications(*, runner=subprocess.run, data_home: Path | None = None, store=None) -> dict[str, list[str]]:
    """Every installed Flatpak: Luma's recorded access first (an override someone wrote
    wider than it is put back: ``flatpak_permissions.reassert``), then the guard.
    An application that fails is reported and the others are still guarded."""
    from .flatpak_permissions import _APP_ID, reassert
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    added: dict[str, list[str]] = {}
    failed: list[str] = []
    for app, (_metadata, shared, installations) in installed(data_home).items():
        if not _APP_ID.fullmatch(app):
            continue
        try:
            reassert(app, store=store, runner=runner)
            names = guard_application(app, installations, shared, runner=runner, data_home=data_home)
            if names:
                added[app] = names
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            print(f"luma-flatpak-guard: {app}: {error}", file=sys.stderr)
            failed.append(app)
    if failed:
        raise OSError(f"not guarded: {', '.join(failed)}")
    return added


def installations_of(app: str, data_home: Path | None = None) -> tuple[list[str], tuple[str, ...]]:
    found = installed(data_home).get(app)
    return (found[2], found[1]) if found else ([], ())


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


def _store():
    """The permission store, for Luma's recorded access; None without a session."""
    try:
        from .app_permissions import Permissions, PortalStore
        return Permissions(PortalStore())
    except Exception:  # noqa: BLE001 - guarded all the same, only not put back to Luma's record
        return None


def refresh() -> None:
    """After Luma installs or updates a Flatpak: the guard, before it can start. Never raises."""
    try:
        assert_global()
        assert_applications(store=_store())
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
        for app, names in assert_applications(store=_store()).items():
            print(f"luma-flatpak-guard: kept from {app}: {', '.join(names)}")
    except (OSError, subprocess.SubprocessError) as error:
        print(f"luma-flatpak-guard: {error}", file=sys.stderr)
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
