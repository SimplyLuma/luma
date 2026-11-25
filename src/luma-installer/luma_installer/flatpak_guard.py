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

Also taken away: a declared place inside another place the application may
write, inside its own ~/.var/app/ID or a persist folder there (where it could
plant a link a later start follows), and the permission store and portal
backends' bus names (``STORE_NAMES``). A ref flatpak cannot describe is
guarded completely.

Full control. An application given the session bus, or allowed to talk to
org.freedesktop.Flatpak or org.freedesktop.systemd1, can run anything on the
host; Luma does not take that away (an IDE, a terminal exist to use it) but
records it (``luma``/``full-control`` in the permission store, ``full_control``
in AppPermissions1) for Depot and Settings to say so. For such an application
the guard is moot.

Luma's record decides by narrowing only (``flatpak_permissions.reassert``): an
application's override that gives more than Luma's record, including a
``flatpak override`` the person ran, is cut back at the next run, with one
line in the log; access is changed in Settings or with luma-appctl.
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


def _split_mode(item: str) -> tuple[str, str]:
    """(place, mode) split at the last ':' that is not escaped (``\\:`` is part of a path)."""
    index = len(item) - 1
    while index >= 0:
        if item[index] == ":":
            backslashes = 0
            while index - 1 - backslashes >= 0 and item[index - 1 - backslashes] == "\\":
                backslashes += 1
            if backslashes % 2 == 0:
                return item[:index], item[index + 1:]
        index -= 1
    return item, ""


def _base(item: str) -> str:
    place, mode = _split_mode(item)
    return place if mode in ("ro", "rw", "create") else item


_USER_DIRS = {"xdg-desktop": ("DESKTOP", "Desktop"), "xdg-documents": ("DOCUMENTS", "Documents"),
              "xdg-download": ("DOWNLOAD", "Downloads"), "xdg-music": ("MUSIC", "Music"),
              "xdg-pictures": ("PICTURES", "Pictures"), "xdg-public-share": ("PUBLICSHARE", "Public"),
              "xdg-templates": ("TEMPLATES", "Templates"), "xdg-videos": ("VIDEOS", "Videos")}


def _user_dir(prefix: str) -> str:
    """An XDG user folder as the person's user-dirs.dirs names it (flatpak reads the same)."""
    home = Path.home()
    key, default = _USER_DIRS[prefix]
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        for line in config.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"XDG_{key}_DIR="):
                value = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(home))
                return value
    except (OSError, UnicodeError):
        pass
    return str(home / default)


def _resolve(item: str, uid: int) -> str:
    """Where a declared filesystem lands on the host, or "" when it is not a single place."""
    home = Path.home()
    head, _, rest = item.partition("/")
    if head in _USER_DIRS:
        return os.path.join(_user_dir(head), rest) if rest else _user_dir(head)
    if head == "xdg-cache":
        cache = os.environ.get("XDG_CACHE_HOME") or str(home / ".cache")
        return os.path.join(cache, rest) if rest else cache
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


def extra_installations(root: Path = Path("/etc/flatpak/installations.d")) -> list[Path]:
    """System installations besides the default one (flatpak's installations.d)."""
    found = []
    try:
        files = sorted(root.glob("*.conf"))
    except OSError:
        return found
    for path in files:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, configparser.Error):
            continue
        for section in parser.sections():
            if section.startswith("Installation") and parser.get(section, "Path", fallback=""):
                found.append(Path(parser.get(section, "Path")))
    return found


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
    for base, system in ((SYSTEM_INSTALLATION, True), *[(path, True) for path in extra_installations()],
                         (data_home / "flatpak", False)):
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


def _installation_option(installation: str) -> str:
    if installation in ("user", "system"):
        return f"--{installation}"
    return f"--installation={installation}"


def refs(*, runner=subprocess.run) -> list[tuple[str, str, str]]:
    """(application ID, ref, installation) of every installed application, every branch and
    installation flatpak knows (extra installations from /etc/flatpak/installations.d too)."""
    done = runner(["flatpak", "list", "--app", "--columns=application,ref,installation"],
                  capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise OSError(f"flatpak list: {(done.stderr or '').strip()[-300:]}")
    found = []
    for line in (done.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0] and parts[1]:
            found.append((parts[0].strip(), parts[1].strip(), parts[2].strip() or "system"))
    return found


def permissions(ref: str, installation: str, *, runner=subprocess.run) -> configparser.ConfigParser:
    """What flatpak itself will give this ref: runtime, metadata and every override merged,
    every place and name in flatpak's own canonical spelling (``flatpak info --show-permissions``)."""
    done = runner(["flatpak", "info", _installation_option(installation), "--show-permissions", ref],
                  capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise OSError(f"flatpak info {ref}: {(done.stderr or '').strip()[-300:]}")
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment]
    parser.read_string(done.stdout or "")
    return parser


def merged_filesystems(app: str, installation: str, *, runner=subprocess.run) -> list[str]:
    return _list(permissions(app, installation, runner=runner), "filesystems")


def _list(parser: configparser.ConfigParser, key: str) -> list[str]:
    value = parser.get("Context", key, fallback="") if parser.has_section("Context") else ""
    return [item.strip() for item in value.split(";") if item.strip() and not item.strip().startswith("!")]


# Parents that reach Luma's places: the global override covers these children
# for every Flatpak; an application given one gets the covers in its own
# override too, so nothing it or anyone writes there can lift them.
PARENTS = ("home", "host")
CORE = tuple(f"xdg-data/{name}" for name in DATA) + tuple(f"xdg-config/{name}" for name in CONFIG)

_POLICY = {"none": 0, "see": 1, "talk": 2, "own": 3}


def _covers(rule: str, name: str) -> bool:
    return rule == name or (rule.endswith(".*") and name.startswith(rule[:-1]))


# Names that run anything on the host: such an application is in full control
# of the person's account whatever else it is given (flatpak-spawn --host,
# units). Luma does not take them away (applications like an IDE exist to use
# them): it says so, as the "full control" level, and the guard is moot.
HOST_CONTROL = ("org.freedesktop.Flatpak", "org.freedesktop.systemd1")
# Names no application may reach unless it already has full control: the
# permission store (its own grants, the microphone) and the portals' backends.
STORE_NAMES = ("org.freedesktop.impl.portal.PermissionStore", "org.freedesktop.impl.portal.*")


def full_control(parser: configparser.ConfigParser) -> bool:
    if "session-bus" in _list(parser, "sockets"):
        return True
    if not parser.has_section("Session Bus Policy"):
        return False
    return any(_POLICY.get(value.strip(), 0) >= _POLICY["talk"] and any(_covers(rule, name) for name in HOST_CONTROL)
               for rule, value in parser.items("Session Bus Policy"))


def cancellations(app: str, parser: configparser.ConfigParser, shared: tuple[str, ...] = (), *,
                  uid: int | None = None) -> tuple[list[str], list[str]]:
    """(places, bus names) to take away from this application, by flatpak's own spelling.

    Places: inside a guarded place; for home or host, the guarded places
    themselves; and any declared place whose folder above lies inside another
    place it may write, inside its own ~/.var/app/ID or a persist folder there:
    the only places it could plant a link that a later start would follow."""
    uid = os.getuid() if uid is None else uid
    filesystems = _list(parser, "filesystems")
    places = [key for key in declared_exclusions(filesystems, uid=uid, unescape=True) if key not in shared]
    if any(_base(key) in PARENTS for key in filesystems):
        places += [key for key in CORE if key not in places]
    writable = []
    for key in filesystems:
        place, mode = _split_mode(key)
        if mode == "ro":
            continue
        if place in ("home", "host"):
            writable.append(str(Path.home()) if place == "home" else "/")
            continue
        path = _resolve(_unescape(place), uid)
        if path:
            writable.append(os.path.normpath(path))
    own = os.path.normpath(str(Path.home() / ".var/app" / app))
    writable.append(own)
    for key in filesystems:
        place = _base(key)
        if place in shared or place in places:
            continue
        path = _resolve(_unescape(place), uid)
        if not path:
            continue
        parent = os.path.dirname(os.path.normpath(path))
        if any(parent == root or parent.startswith(root.rstrip("/") + "/") for root in writable):
            places.append(place)
    names = []
    if not full_control(parser):
        names = list(STORE_NAMES)
        if parser.has_section("Session Bus Policy"):
            for rule, value in parser.items("Session Bus Policy"):
                reaches = rule.startswith("org.freedesktop.impl.portal.") or \
                    _covers(rule, "org.freedesktop.impl.portal.PermissionStore")
                if reaches and _POLICY.get(value.strip(), 0) >= _POLICY["see"] and rule not in names:
                    names.append(rule)
    return list(dict.fromkeys(places)), names


def _write_cancellations(app: str, places: list[str], names: list[str], data_home: Path, *, runner) -> list[str]:
    """Only what the application's override does not already take away, in one flatpak override."""
    override = data_home / "flatpak" / "overrides" / app
    present = set(current(override))
    policy = _bus_policy(override)
    absent = [place for place in places if f"!{place}" not in present]
    silent = [name for name in names if policy.get(name) != "none"]
    if not absent and not silent:
        return []
    done = runner(["flatpak", "override", "--user", *[f"--nofilesystem={place}" for place in absent],
                   *[f"--no-talk-name={name}" for name in silent], app], capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise OSError(f"flatpak override {app}: {(done.stderr or '').strip()[-300:]}")
    return [*absent, *silent]


def _bus_policy(path: Path) -> dict[str, str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment]
    try:
        parser.read_string(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, configparser.Error):
        return {}
    return dict(parser.items("Session Bus Policy")) if parser.has_section("Session Bus Policy") else {}


def guard_application(app: str, installations: list, shared: tuple[str, ...] = (), *,
                      runner=subprocess.run, data_home: Path | None = None, store=None) -> list[str]:
    """Take away, in the application's own override, what flatpak would give it that it may not have.

    ``installations``: its refs as (ref, installation), or plain installation
    names (then the ID is the ref). Read as flatpak merges and spells it, so no
    spelling, escape, runtime or branch hides a place; a ref flatpak cannot
    describe is guarded completely (fail closed)."""
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    places: list[str] = []
    names: list[str] = []
    control = False
    for entry in installations:
        ref, installation = entry if isinstance(entry, tuple) else (app, entry)
        try:
            parser = permissions(ref, installation, runner=runner)
        except (OSError, configparser.Error) as error:
            print(f"luma-flatpak-guard: {app}: {error}; every guarded place taken away", file=sys.stderr)
            places += [*guarded(), *CORE]
            names += list(STORE_NAMES)
            continue
        found_places, found_names = cancellations(app, parser, shared)
        places += found_places
        names += found_names
        control = control or full_control(parser)
    if store is not None:
        try:
            if control:
                store.store.set("luma", "full-control", app, ["yes"])
            else:
                store.store.delete("luma", "full-control", app)
        except Exception:  # noqa: BLE001 - guarded all the same
            pass
    if control:
        names = []
    return _write_cancellations(app, list(dict.fromkeys(places)), list(dict.fromkeys(names)), data_home, runner=runner)


def assert_applications(*, runner=subprocess.run, data_home: Path | None = None, store=None) -> dict[str, list[str]]:
    """Every installed Flatpak, every branch and installation: Luma's recorded access first (an
    override wider than it is narrowed back: ``flatpak_permissions.reassert``), then the guard.
    An application that fails is reported and the others are still guarded."""
    from .flatpak_permissions import _APP_ID, reassert
    data_home = data_home or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    by_app: dict[str, list[tuple[str, str]]] = {}
    for app, ref, installation in refs(runner=runner):
        by_app.setdefault(app, []).append((ref, installation))
    shared_of = {app: shared for app, (_texts, shared, _where) in installed(data_home).items()}
    added: dict[str, list[str]] = {}
    failed: list[str] = []
    for app, entries in sorted(by_app.items()):
        if not _APP_ID.fullmatch(app):
            continue
        try:
            reassert(app, store=store, runner=runner)
            names = guard_application(app, entries, shared_of.get(app, ()), runner=runner, data_home=data_home,
                                      store=store)
            if names:
                added[app] = names
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            print(f"luma-flatpak-guard: {app}: {error}", file=sys.stderr)
            failed.append(app)
    if failed:
        raise OSError(f"not guarded: {', '.join(failed)}")
    return added


def installations_of(app: str, data_home: Path | None = None, *, runner=subprocess.run) -> tuple[list, tuple[str, ...]]:
    """The application's refs as (ref, installation), and what it may keep inside a guarded place."""
    found = installed(data_home).get(app)
    try:
        entries = [(ref, installation) for name, ref, installation in refs(runner=runner) if name == app]
    except OSError:
        entries = list(found[2]) if found else []
    return entries, (found[1] if found else ())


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
