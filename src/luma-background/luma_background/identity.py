# SPDX-License-Identifier: MPL-2.0
"""Who is calling, established from the kernel and the bus, never from arguments.

The approach follows the Semantic Broker's identity resolver
(src/luma-platform/broker/luma_semantic_broker/identity.py): a Flatpak is
known by the sandbox's own .flatpak-info, a native process by the systemd
unit the session launched it into.
"""

from __future__ import annotations

import configparser
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from . import ids  # noqa: E402

PORTAL_FRONTEND = "/usr/libexec/xdg-desktop-portal"
UNIQUE_NAME = re.compile(r"^:[0-9]+\.[0-9]+$")
# Phosh and Settings: trusted in every session. The session's shell (which draws the dock menu) comes from the
# session providers (trusted_hosts).
OTHER_HOSTS = {
    "/usr/bin/phosh": "sm.puri.Phosh",
    "/usr/libexec/phosh": "sm.puri.Phosh",
    "/usr/bin/gnome-control-center": "",
}


# Session providers: read-only data in the OS image, one file per session (see gnome.conf there). Executables=
# names a provider's shell programs, each admitted only as itself and, where asked, while owning BusName=.
SESSION_SHELLS_D = Path("/usr/lib/luma-os/session-shells.d")
# The default session's shell: stands in when gnome.conf is missing, unreadable or predates Executables=.
DEFAULT_SHELLS: Mapping[str, str] = {"/usr/bin/gnome-shell": "org.gnome.Shell"}
_BUS_NAME = re.compile(r"[A-Za-z_-][A-Za-z0-9_-]*(?:\.[A-Za-z_-][A-Za-z0-9_-]*)+")


def _provider_keys(file: Path, root_uid: int) -> dict[str, str]:
    """KEY=value of a regular, root-owned file no group or other user can write (the first of each key); {} for
    anything else. Read as data, never run."""
    try:
        descriptor = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return {}
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != root_uid or info.st_mode & 0o022:
            return {}
        text = stream.read(65536).decode("utf-8", "replace")
    keys: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#"):
            keys.setdefault(key, value)
    return keys


def _provider_files(folder: Path, root_uid: int) -> list[Path]:
    """gnome.conf first, then the other providers by name; none unless the folder is root's alone."""
    try:
        info = os.lstat(folder)
    except OSError:
        return []
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != root_uid or info.st_mode & 0o022:
        return []
    return [folder / "gnome.conf"] + sorted(file for file in folder.glob("*.conf") if file.name != "gnome.conf")


def _shell_programs(keys: Mapping[str, str]) -> dict[str, str]:
    name = keys.get("BusName", "")
    if not _BUS_NAME.fullmatch(name):
        return {}
    return {path: name for path in keys.get("Executables", "").split(";")
            if path.startswith("/") and os.path.normpath(path) == path and not any(c.isspace() for c in path)}


def session_shells(folder: Path = SESSION_SHELLS_D, *, root_uid: int = 0) -> dict[str, str]:
    """Every provider's shell programs: path -> the bus name the caller must also own. gnome.conf's come first (or,
    without any, GNOME Shell's as before), so no other provider can take or rename them."""
    files = _provider_files(folder, root_uid)
    found = dict((_shell_programs(_provider_keys(files[0], root_uid)) if files else {}) or DEFAULT_SHELLS)
    for file in files[1:]:
        for path, name in _shell_programs(_provider_keys(file, root_uid)).items():
            found.setdefault(path, name)
    return found


def trusted_hosts(folder: Path = SESSION_SHELLS_D, *, root_uid: int = 0) -> dict[str, str]:
    """Executable -> the bus name it must own ("" for none): the providers' shells and OTHER_HOSTS (which no
    provider can rename)."""
    found = dict(OTHER_HOSTS)
    for path, name in session_shells(folder, root_uid=root_uid).items():
        found.setdefault(path, name)
    return found


def dock_hosts(folder: Path = SESSION_SHELLS_D, *, root_uid: int = 0) -> frozenset[str]:
    """The programs that draw a dock: every provider's shell, and Phosh."""
    return frozenset(session_shells(folder, root_uid=root_uid)) | {"/usr/bin/phosh", "/usr/libexec/phosh"}


def listener_names(folder: Path = SESSION_SHELLS_D, *, root_uid: int = 0) -> tuple[str, ...]:
    """The bus names told of every agent change: the shells' docks, Phosh and Settings."""
    names = dict.fromkeys(session_shells(folder, root_uid=root_uid).values())
    for name in ("sm.puri.Phosh", "org.gnome.Settings"):
        names.setdefault(name)
    return tuple(names)


# What the default session admits with no other provider installed (today's list).
TRUSTED_HOSTS = {**DEFAULT_SHELLS, **OTHER_HOSTS}
_SCOPE = re.compile(
    r"^app-(?:(?:gnome|flatpak|kde|luma|systemd)-)?(?P<app>[A-Za-z0-9_.\\]+?)-[0-9]+\.scope$"
)
_DBUS_SERVICE = re.compile(r"^dbus-:[0-9.]+-(?P<app>[A-Za-z0-9_.\\]+?)@[0-9]+\.service$")
_APP_SERVICE = re.compile(r"^app-(?:(?:gnome|flatpak|luma)-)?(?P<app>[A-Za-z0-9_.\\]+?)@[0-9a-z]+\.service$")


class IdentityError(PermissionError):
    pass


def _pidfd_pid(fd: int) -> int:
    """The pid a pidfd refers to; 0 once the process has exited."""
    try:
        for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
            if line.startswith("Pid:"):
                return max(int(line.split()[1]), 0)
    except (OSError, ValueError, IndexError):
        pass
    return 0


@dataclass(frozen=True, slots=True)
class Caller:
    sender: str
    pid: int
    uid: int
    app_id: str = ""
    sandboxed: bool = False
    #: The last component of the caller's cgroup, e.g. app-org.x.Y-agent.service.
    unit: str = ""
    executable: str = ""

    @property
    def is_agent(self) -> bool:
        return bool(self.app_id) and self.unit == ids.agent_unit(self.app_id)


def unit_app(unit: str) -> str:
    """The application a session unit was launched for, or an empty string."""

    agent = ids.parse_agent_unit(unit)
    if agent:
        return agent
    for pattern in (_SCOPE, _DBUS_SERVICE, _APP_SERVICE):
        match = pattern.fullmatch(unit)
        if match:
            candidate = ids.systemd_unescape(match.group("app"))
            if ids.is_app_id(candidate):
                return candidate
    return ""


class IdentityResolver:
    def __init__(self, connection: Gio.DBusConnection, *, proc: Path = Path("/proc"),
                 extra_trusted: tuple[str, ...] = (), authenticate=None) -> None:
        self.connection = connection
        self.proc = proc
        self._shells_d = SESSION_SHELLS_D
        self._extra_trusted = tuple(executable for executable in extra_trusted if executable.startswith("/"))
        # A Flatpak is the signed deployment it says it is, or nothing:
        # luma_installer.app_data_broker.authenticate, once per connection.
        self._authenticate = authenticate
        self._verified: dict[str, str] = {}

    @property
    def trusted(self) -> dict[str, str]:
        """Read on every check: a session provider added while the service runs (a Mod's system extension) counts
        from its next call."""
        found = trusted_hosts(self._shells_d)
        for executable in self._extra_trusted:
            found.setdefault(executable, "")
        return found

    def is_dock(self, caller: Caller) -> bool:
        return caller.executable in dock_hosts(self._shells_d)

    def _credentials(self, sender: str) -> tuple[int, int, int]:
        """(uid, pid, pidfd). pidfd is -1 only when the bus offers none; a bus
        that names ProcessFD but doesn't deliver it is refused."""
        if not UNIQUE_NAME.fullmatch(sender or ""):
            raise IdentityError("caller has no unique bus name")
        result, fds = self.connection.call_with_unix_fd_list_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
            "GetConnectionCredentials", GLib.Variant("(s)", (sender,)),
            GLib.VariantType.new("(a{sv})"), Gio.DBusCallFlags.NONE, 5_000, None, None)
        values = result.unpack()[0]
        pidfd = -1
        if "ProcessFD" in values:
            index = values["ProcessFD"]
            try:
                if (isinstance(index, bool) or not isinstance(index, int) or fds is None
                        or not 0 <= index < fds.get_length()):
                    raise IdentityError("the bus named a process descriptor it did not deliver")
                pidfd = fds.get(index)
            except GLib.Error as error:
                raise IdentityError("the bus delivered an invalid process descriptor") from error
            if not isinstance(pidfd, int) or pidfd < 0:
                raise IdentityError("the bus delivered an invalid process descriptor")
        uid, pid = values.get("UnixUserID"), values.get("ProcessID")
        if not isinstance(uid, int) or not isinstance(pid, int) or pid <= 0:
            if pidfd >= 0:
                os.close(pidfd)
            raise IdentityError("the bus did not report the caller's process")
        return uid, pid, pidfd

    def _start(self, pid: int) -> str | None:
        try:
            return (self.proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            return None

    def _held(self, pid: int, pidfd: int, start: str | None) -> bool:
        """The pid is still the process the bus named: by its pidfd, or, on a
        bus that offers none, by its start time."""
        if pidfd >= 0:
            return _pidfd_pid(pidfd) == pid
        return start is not None and self._start(pid) == start

    def _flatpak_app(self, pid: int) -> str:
        """The Flatpak's app ID; "" for a process that is not one. Anything
        but a plain absence fails closed: an unreadable or malformed
        .flatpak-info is never taken for a native process."""
        parser = configparser.ConfigParser(interpolation=None)
        try:
            with (self.proc / str(pid) / "root/.flatpak-info").open("r", encoding="utf-8") as stream:
                parser.read_file(stream)
        except FileNotFoundError:
            return ""
        except (OSError, configparser.Error, UnicodeError) as error:
            raise IdentityError("the caller's sandbox could not be read") from error
        name = parser.get("Application", "name", fallback="").strip()
        if not ids.is_app_id(name):
            raise IdentityError("the caller's sandbox names no application")
        return name

    def _same_host(self, pid: int, unit: str) -> bool:
        """The caller sees the host's own filesystem (root and mount namespace).
        Unreadable counts as foreign, whatever its unit. gnome-shell has no
        file capability (checked on published nightly commits: only its
        security.selinux label; Fedora's package sets no %caps), so it is
        dumpable and readable; an unreadable caller is never the Shell, and
        any program can run in a unit named like the Shell's and take
        org.gnome.Shell (owned with replacement allowed)."""
        process, own = self.proc / str(pid), self.proc / "self"
        try:
            root, host = (process / "root").stat(), (own / "root").stat()
            return (root.st_dev, root.st_ino) == (host.st_dev, host.st_ino) and \
                os.readlink(process / "ns/mnt") == os.readlink(own / "ns/mnt")
        except OSError:
            return False

    def forget(self, sender: str) -> None:
        self._verified.pop(sender, None)

    def _unit(self, pid: int) -> str:
        try:
            lines = (self.proc / str(pid) / "cgroup").read_text(encoding="utf-8").splitlines()
        except OSError:
            return ""
        for line in lines:
            if line.startswith("0::"):
                return line[3:].rstrip("/").rsplit("/", 1)[-1]
        return ""

    def _executable(self, pid: int) -> str:
        # An unreadable executable is no program at all: no command line, process
        # name or unit stands in for it (all can be chosen by the caller).
        try:
            return os.readlink(self.proc / str(pid) / "exe")
        except OSError:
            return ""

    def resolve(self, sender: str) -> Caller:
        uid, pid, pidfd = self._credentials(sender)
        try:
            start = self._start(pid) if pidfd < 0 else None
            caller = self._resolve(sender, uid, pid)
            if not self._held(pid, pidfd, start):
                raise IdentityError("the caller has gone")
            return caller
        finally:
            if pidfd >= 0:
                os.close(pidfd)

    def _resolve(self, sender: str, uid: int, pid: int) -> Caller:
        if uid != os.getuid():
            raise IdentityError("caller belongs to another user")
        flatpak = self._flatpak_app(pid)
        unit = self._unit(pid)
        if flatpak:
            if self._authenticate is not None and self._verified.get(sender) != flatpak:
                try:
                    verified = self._authenticate(self.connection, sender)
                except Exception as error:  # noqa: BLE001 -- unsigned, altered, unknown: not admitted
                    raise IdentityError("the application is not a signed Luma deployment") from error
                if verified != flatpak:
                    raise IdentityError("the application is not the deployment it names")
                self._verified[sender] = flatpak
            return Caller(sender, pid, uid, flatpak, True, unit, "")
        # A process in another filesystem is never named by its executable:
        # inside its own root /usr/bin/gnome-control-center is anything.
        executable = self._executable(pid) if self._same_host(pid, unit) else ""
        return Caller(sender, pid, uid, unit_app(unit), False, unit, executable)

    def is_portal_frontend(self, sender: str) -> bool:
        """xdg-desktop-portal itself: the owner of org.freedesktop.portal.Desktop,
        running the root-owned /usr/libexec/xdg-desktop-portal in its own unit
        on the host's filesystem."""
        try:
            caller = self.resolve(sender)
            owner = self.connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetNameOwner", GLib.Variant("(s)", ("org.freedesktop.portal.Desktop",)),
                GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NONE, 2_000, None).unpack()[0]
            program = os.stat(PORTAL_FRONTEND)
        except (IdentityError, GLib.Error, OSError):
            return False
        return (not caller.sandboxed and caller.executable == PORTAL_FRONTEND
                and caller.unit == "xdg-desktop-portal.service" and owner == sender
                and program.st_uid == 0 and not program.st_mode & 0o022)

    def is_trusted_host(self, caller: Caller) -> bool:
        """The Shell, Phosh, or Settings: the places a person flips the switch."""

        trusted = self.trusted
        if caller.sandboxed or caller.executable not in trusted:
            return False
        required_name = trusted[caller.executable]
        if not required_name:
            return True
        try:
            owner = self.connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetNameOwner", GLib.Variant("(s)", (required_name,)),
                GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NONE, 2_000, None).unpack()[0]
        except GLib.Error:
            return False
        return owner == caller.sender
