# SPDX-License-Identifier: Apache-2.0
"""Apps installed (ADR-054 §3): one record per app, the set is the union.

A record names where the app came from, never a version or a binary:

* Flatpak (Depot, Flathub, any remote): app id, branch, the remote's name
  and URL, and whether it is held (masked). The receiving device installs
  with ``--user`` from a remote it already trusts at the same URL.
* ADR-052 store apps (.deb, .rpm by name): the store record's origin, which
  names the package, its userland and any repository the package added.
  The receiving device rebuilds the tree from those repositories with its
  own installer; nothing built elsewhere is copied.

Removing an app on one device does not remove it elsewhere, and an app the
person removed here is not put back. Records only travel between devices of
the same class (Phase 1: computers). An app is one id on every CPU: each
device installs its own CPU's build, and when there is none yet it says so
quietly and looks again later (no CPU translation).
"""
from __future__ import annotations

import calendar
import configparser
import datetime
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

ZONE = "apps"
TIMEOUT = 3600
# Runtimes, extensions and Luma's own system pieces are not apps a person chose.
SYSTEM_PREFIXES = ("org.projectluma.Platform", "org.freedesktop.Platform", "org.gnome.Platform", "org.kde.Platform")


BASELINE_ROLES = Path("/usr/share/luma/app-baseline/roles.json")


def image_apps() -> set[str]:
    """Apps the OS image itself ships (the offline app baseline): every device has them, so they don't sync."""
    try:
        return set(json.loads(BASELINE_ROLES.read_text()).get("roles") or {})
    except (OSError, ValueError):
        return set()


def _run(arguments: list[str], timeout: int = 60, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(arguments, capture_output=True, text=True, timeout=timeout, check=check,
                          env={**os.environ, "LC_ALL": "C.UTF-8"})


def scoped(arguments: list[str], app: str) -> list[str]:
    """An install in its own transient scope under the person's user manager, not in luma-connect-syncd.service:
    its memory, page cache and I/O are the install's (an app's first install showed as the service growing by
    2.5 GB), and restarting the service doesn't cut an install short. Run as is without a user manager."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not shutil.which("systemd-run") or not (runtime / "systemd/private").exists():
        return arguments
    name = re.sub(r"[^A-Za-z0-9:_.-]", "_", app)[:120]
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit=luma-sync-install-{name}-{os.getpid()}-{time.monotonic_ns()}",
            f"--description=Luma Connect Sync: installing {app}", "--"] + arguments


def flatpak_available() -> bool:
    return any((Path(folder) / "flatpak").exists() for folder in os.environ.get("PATH", "/usr/bin").split(":"))


# Flatpak answers are read again only when Flatpak changed something: each question is a process, and the app
# data pass asks for every app (on a home with 30 Flatpaks that was ~90 processes per look).
_ANSWERS: dict[str, tuple[tuple, object]] = {}
USER_FLATPAK = Path.home() / ".local/share/flatpak"
SYSTEM_FLATPAK = Path("/var/lib/flatpak")


def _stamp(paths: list[Path]) -> tuple | None:
    """What changes when Flatpak changes any of these; None when none exists (nothing to go by: ask every time)."""
    out, seen = [], False
    for path in paths:
        try:
            info = path.stat()
            out.append((info.st_ino, info.st_mtime_ns, info.st_size))
            seen = True
        except OSError:
            out.append(None)
    return tuple(out) if seen else None


def _remembered(key: str, paths: list[Path], read):
    stamp = _stamp(paths)
    cached = _ANSWERS.get(key)
    if stamp is not None and cached is not None and cached[0] == stamp:
        return cached[1]
    value = read()
    if stamp is not None:
        _ANSWERS[key] = (stamp, value)
    return value


def _flatpak_changed() -> list[Path]:
    # Flatpak touches .changed after every install, update, removal and remote change; repo/config holds the remotes.
    return [USER_FLATPAK / ".changed", SYSTEM_FLATPAK / ".changed", USER_FLATPAK / "repo/config",
            SYSTEM_FLATPAK / "repo/config", Path("/etc/flatpak/remotes.d")]


def remotes() -> list[dict[str, str]]:
    return [dict(remote) for remote in _remembered("remotes", _flatpak_changed(), _remotes)]


def _remotes() -> list[dict[str, str]]:
    found = []
    for installation in ("user", "system"):
        try:
            out = _run(["flatpak", "remotes", f"--{installation}", "--columns=name,url,options"]).stdout
        except (subprocess.SubprocessError, OSError):
            continue
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip():
                found.append({"name": parts[0].strip(), "url": parts[1].strip().rstrip("/"), "installation": installation,
                              "disabled": "disabled" in (parts[2] if len(parts) > 2 else "")})
    return found


def masked() -> set[str]:
    held: set[str] = set()
    for installation in ("user", "system"):
        try:
            out = _run(["flatpak", "mask", f"--{installation}"], check=False).stdout
        except (subprocess.SubprocessError, OSError):
            continue
        held.update(line.strip() for line in out.splitlines() if line.strip() and not line.startswith("No "))
    return held


def installed_flatpaks() -> dict[str, dict[str, str]]:
    if not flatpak_available():
        return {}
    found = _remembered("installed", _flatpak_changed() + [USER_FLATPAK / "app", SYSTEM_FLATPAK / "app"], _installed_flatpaks)
    return {app: dict(info) for app, info in found.items()}


def _installed_flatpaks() -> dict[str, dict[str, str]]:
    out = _run(["flatpak", "list", "--app", "--columns=application,origin,branch,installation,arch"]).stdout
    apps: dict[str, dict[str, str]] = {}
    for line in out.splitlines():
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) < 5 or parts[0].startswith(SYSTEM_PREFIXES):
            continue
        app, origin, branch, installation, arch = parts[:5]
        # The user installation wins when an app is in both.
        if app not in apps or installation == "user":
            apps[app] = {"id": app, "remote": origin, "branch": branch, "installation": installation, "arch": arch}
    return apps


def flatpak_build(app: str) -> tuple[str, int]:
    """The installed build's app version and when it was made, to order app versions (state is never applied to an
    older build). Each CPU's build is its own commit with its own date, so the version is what says two are the same."""
    # The deployed commit is the folder "active" points at: a new build is a new folder.
    paths = [Path(os.path.realpath(base / "app" / app / "current" / "active")) for base in (USER_FLATPAK, SYSTEM_FLATPAK)]
    return _remembered(f"build:{app}", paths, lambda: _build(app))


def _build(app: str) -> tuple[str, int]:
    try:
        out = _run(["flatpak", "info", app], check=False).stdout
    except (subprocess.SubprocessError, OSError):
        return "", 0
    version, date = "", 0
    for line in out.splitlines():
        key, _, value = line.strip().partition(":")
        if key == "Version":
            version = value.strip()
        elif key == "Date":
            # "2026-11-17 21:01:00 +0000": read as written, not in this device's timezone (devices in different
            # zones disagreed by the difference).
            try:
                date = int(datetime.datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S %z").timestamp())
            except ValueError:
                try:
                    date = calendar.timegm(time.strptime(value.strip()[:19], "%Y-%m-%d %H:%M:%S"))
                except ValueError:
                    date = 0
    return version, date


def flatpak_commit_date(app: str) -> int:
    return flatpak_build(app)[1]


# Without a version on both sides, builds this close together are the same release built for another CPU
# (measured: Flathub 1-7 s apart, Luma's own repository up to 48 min).
SAME_RELEASE_WINDOW = 6 * 3600


def newer_build(head: dict, version: str, date: int) -> bool:
    """Whether the build that wrote ``head`` is newer than this device's (version, date)."""
    theirs, their_date = str(head.get("version") or ""), int(head.get("version_date") or 0)
    if not date or not their_date:
        return False
    if version and theirs:
        return theirs != version and their_date > date
    return their_date > date + SAME_RELEASE_WINDOW


def store_records() -> list[dict[str, object]]:
    """ADR-052 store apps from Valet's records, with the tree record that says how to rebuild each."""
    try:
        from luma_installer.desktop import iter_records
        from luma_installer.app_store import Store
    except ImportError:
        return []
    store = Store()
    out = []
    for record in iter_records():
        meta = record.get("store")
        if not isinstance(meta, dict) or not meta.get("id") or not meta.get("commit"):
            continue
        try:
            tree = store.read_record(str(meta["commit"]))
        except Exception:  # noqa: BLE001 - a damaged tree is not offered
            continue
        if tree.get("format") not in {"deb", "rpm"}:
            continue  # AppImages and archives arrive as files; there is no repository to rebuild them from
        origin = dict(tree.get("origin") or {})
        # Only what names the app: never repository files, keys, extra packages or commands (review H5).
        hosts = sorted({row["uri"].split("/")[2] for row in record.get("vendor_repositories") or [] if "://" in str(row.get("uri", ""))})
        out.append({"id": str(meta["id"]), "name": str(record.get("name") or meta["id"]), "format": tree["format"],
                    "sha256": str(record.get("sha256") or ""), "icon": str(record.get("icon") or ""),
                    "package": str(origin.get("package") or ""), "userland": str(tree.get("userland") or ""),
                    "vendor_hosts": hosts, "needs_vendor_repository": bool(origin.get("added_repositories")),
                    "tree": {"userland": tree.get("userland"), "origin": {"added_repositories": [1] if origin.get("added_repositories") else []}},
                    "hold": bool(record.get("held") or record.get("hold"))})
    return out


def local_records(device: str, device_class: str = "computer") -> dict[str, dict[str, object]]:
    """What this device would publish: name -> record value."""
    out: dict[str, dict[str, object]] = {}
    known = {remote["name"] + "@" + remote["installation"]: remote for remote in remotes()}
    held = masked()
    shipped = image_apps()
    for app in installed_flatpaks().values():
        if app["id"] in shipped:
            continue
        remote = known.get(app["remote"] + "@" + app["installation"]) or known.get(app["remote"] + "@system") or known.get(app["remote"] + "@user")
        if not remote:
            continue
        out[f"flatpak:{app['id']}"] = {"kind": "flatpak", "id": app["id"], "branch": app["branch"], "remote": app["remote"],
                                       "url": remote["url"], "hold": app["id"] in held, "class": device_class, "from": device}
    for record in store_records():
        out[f"store:{record['id']}"] = {"kind": "store", "id": record["id"], "name": record["name"], "format": record["format"],
                                        "sha256": record["sha256"], "package": record["package"], "userland": record["userland"],
                                        "vendor_hosts": record["vendor_hosts"], "needs_vendor_repository": record["needs_vendor_repository"],
                                        "hold": record["hold"], "class": device_class, "from": device}
    return out


_STATX_BTIME = 0x800


def born(path: Path) -> float | None:
    """When a file or folder was made, as the file system keeps it (statx's birth time); None where it keeps none."""
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    at = getattr(info, "st_birthtime", None)
    if at:
        return float(at)
    try:
        import ctypes
        statx = ctypes.CDLL(None, use_errno=True).statx
    except (OSError, AttributeError):
        return None
    out = ctypes.create_string_buffer(256)          # struct statx: stx_mask at 0, stx_btime at 80 (tv_sec, tv_nsec)
    if statx(-100, os.fsencode(path), 0x100, _STATX_BTIME, out) != 0:       # AT_FDCWD, AT_SYMLINK_NOFOLLOW
        return None
    mask, = struct.unpack_from("=I", out.raw, 0)
    seconds, nanoseconds = struct.unpack_from("=qI", out.raw, 80)
    return seconds + nanoseconds / 1e9 if mask & _STATX_BTIME and seconds > 0 else None


def valet_installed(record: dict) -> int | None:
    """When Valet installed an app, from its own record (``installed_unix``, kept through its updates)."""
    meta = record.get("store") if isinstance(record.get("store"), dict) else {}
    for at in (record.get("installed_unix"), meta.get("installed_unix")):
        if isinstance(at, int) and not isinstance(at, bool) and at > 0:
            return at
    return None


def install_times() -> dict[str, float]:
    """When each Flatpak and store app here was installed, where the device keeps it: a Flatpak's
    ``app/<id>/<arch>/<branch>`` folder is made by its first install and kept through updates (an update adds a commit
    folder inside it); a store app's Valet record says it. Apps without such a time are left out."""
    out: dict[str, float] = {}
    for app in installed_flatpaks().values():
        base = {"user": USER_FLATPAK, "system": SYSTEM_FLATPAK}.get(app["installation"])
        at = born(base / "app" / app["id"] / app["arch"] / app["branch"]) if base else None
        if at:
            out[f"flatpak:{app['id']}"] = at
    try:
        from luma_installer.desktop import iter_records
        records = list(iter_records())
    except Exception:  # noqa: BLE001 - no records read: no times
        records = []
    for record in records:
        meta = record.get("store")
        if isinstance(meta, dict) and meta.get("id") and (at := valet_installed(record)):
            out[f"store:{meta['id']}"] = at
    return out


def installed_names() -> set[str]:
    names = {f"flatpak:{app}" for app in installed_flatpaks()}
    names.update(f"store:{record['id']}" for record in store_records())
    return names


def listable_kinds() -> set[str]:
    """The kinds this device can list right now: an app missing from a list that can't be read wasn't removed."""
    kinds = {"flatpak"} if flatpak_available() else set()
    try:
        import luma_installer  # noqa: F401
        kinds.add("store")
    except ImportError:
        pass
    return kinds


UPDATE_UNIT = "luma-depot-app-updates-login.service"


def request_updates() -> bool:
    """Ask Depot to look for app updates now (its sign-in check: it updates only when an update is waiting, through
    its own path, holds and review included). Returns whether the request was made; nothing waits for it."""
    if not shutil.which("systemctl"):
        return False
    try:
        return _run(["systemctl", "--user", "start", "--no-block", UPDATE_UNIT], timeout=20, check=False).returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


# ---------------------------------------------------------------- installing on the receiving device

class Unavailable(Exception):
    """Not available for this device, with the reason in plain words."""


class NotYet(Unavailable):
    """No build for this device's CPU yet; Sync looks again now and then and installs it when one appears."""


ARCHES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
ARCH_WORDS = {"x86_64": "x86", "aarch64": "ARM"}


def native_arch() -> str:
    return ARCHES.get(platform.machine().lower(), platform.machine().lower())


def not_yet_reason(arch: str | None = None) -> str:
    word = ARCH_WORDS.get(arch or native_arch())
    return f"No {word} version yet" if word else "No version for this device yet"


def check_flatpak(value: dict[str, object]) -> None:
    """Raise Unavailable or NotYet unless the app's source has a build for this CPU. Changes nothing on the device."""
    app, branch, url = str(value["id"]), str(value.get("branch") or "stable"), str(value["url"]).rstrip("/")
    known = [r for r in remotes() if r["url"] == url and not r["disabled"]]
    if not known:
        raise Unavailable("Its source isn't set up on this device.")
    arch = native_arch()
    for remote in sorted(known, key=lambda r: r["installation"] != "user"):
        try:
            _run(["flatpak", "remote-info", f"--{remote['installation']}", f"--arch={arch}", remote["name"],
                  f"app/{app}/{arch}/{branch}"], timeout=300)
            return
        except subprocess.CalledProcessError:
            continue
    raise NotYet(not_yet_reason(arch))


def check(value: dict[str, object]) -> None:
    """Whether this device can have the app, before anything is installed or shown as installing."""
    if value.get("kind") == "flatpak":
        check_flatpak(value)


def _user_remote_for(url: str, name: str) -> str:
    known = remotes()
    for remote in known:
        if remote["installation"] == "user" and remote["url"] == url.rstrip("/") and not remote["disabled"]:
            return remote["name"]
    system = next((r for r in known if r["installation"] == "system" and r["url"] == url.rstrip("/")), None)
    if system is None:
        raise Unavailable("Its source isn't set up on this device.")
    # The receiving device's own copy of that remote's signing key, never one from the record.
    keyring = Path("/var/lib/flatpak/repo") / f"{system['name']}.trustedkeys.gpg"
    target = name if not any(r["installation"] == "user" and r["name"] == name for r in known) else f"{name}-sync"
    command = ["flatpak", "remote-add", "--user", "--if-not-exists"]
    if keyring.is_file():
        command.append(f"--gpg-import={keyring}")
    else:
        config = configparser.ConfigParser(strict=False, interpolation=None)
        config.read("/var/lib/flatpak/repo/config")
        if config.get(f'remote "{system["name"]}"', "gpg-verify", fallback="true").lower() not in {"false", "0"}:
            raise Unavailable("Its source has no signing key on this device.")
    _run(command + [target, system["url"]])
    return target


def install_flatpak(value: dict[str, object]) -> None:
    app, branch = str(value["id"]), str(value.get("branch") or "stable")
    remote = _user_remote_for(str(value["url"]), str(value["remote"]))
    arch = native_arch()
    try:
        _run(["flatpak", "remote-info", "--user", f"--arch={arch}", remote, f"app/{app}/{arch}/{branch}"], timeout=300)
    except subprocess.CalledProcessError:
        raise NotYet(not_yet_reason(arch)) from None
    _run(scoped(["flatpak", "install", "--user", "--noninteractive", "-y", remote, f"app/{app}/{arch}/{branch}"], app), timeout=TIMEOUT)
    if value.get("hold"):
        _run(["flatpak", "mask", "--user", app], check=False)


def install_store(value: dict[str, object]) -> None:
    """Rebuild a store app from this device's own repositories for its distribution, in a child process.

    A record that needed a vendor's repository on the other device is not installed here on its own: the person
    installs it on this device (review H5).
    """
    if value.get("needs_vendor_repository"):
        hosts = ", ".join(str(h) for h in value.get("vendor_hosts") or []) or "its maker's site"
        raise Unavailable(f"Installed from {hosts} on another device. Install it here yourself if you want it.")
    try:
        import luma_installer  # noqa: F401
    except ImportError:
        raise Unavailable("This device can't install apps from other systems.") from None
    result = subprocess.run(scoped([sys.executable, "-m", "luma_connect_sync.store_rebuild"], str(value.get("id") or "store-app")),
                            input=json.dumps(value), text=True,
                            capture_output=True, timeout=TIMEOUT, env={**os.environ, "LC_ALL": "C.UTF-8"})
    if result.returncode == 3:
        raise Unavailable(result.stdout.strip() or "Not available for this device")
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip().splitlines()[-1][:300] if (result.stderr or result.stdout).strip() else "The rebuild failed.")


def install(value: dict[str, object]) -> None:
    if value.get("kind") == "flatpak":
        install_flatpak(value)
    elif value.get("kind") == "store":
        install_store(value)
    else:
        raise Unavailable("This kind of app can't be installed here yet.")
