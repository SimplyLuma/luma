# SPDX-License-Identifier: Apache-2.0
"""logind, GDM, systemd and journal calls used by luma-hop-auth."""

from __future__ import annotations

import json
import os
import socket
import time

from gi.repository import Gio, GLib

LOGIN1 = "org.freedesktop.login1"
GRAPHICAL = ("wayland", "x11")


def _bus() -> Gio.DBusConnection:
    return Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def _call(bus, name, path, iface, method, args=None, reply=None, timeout=10000, fds=None):
    if fds is None:
        return bus.call_sync(name, path, iface, method, args, reply, Gio.DBusCallFlags.NONE, timeout, None)
    result, _out = bus.call_with_unix_fd_list_sync(name, path, iface, method, args, reply,
                                                   Gio.DBusCallFlags.NONE, timeout, fds, None)
    return result


def _props(bus, path: str) -> dict:
    value = _call(bus, LOGIN1, path, "org.freedesktop.DBus.Properties", "GetAll",
                  GLib.Variant("(s)", ("org.freedesktop.login1.Session",)), GLib.VariantType("(a{sv})"))
    return value.unpack()[0]


def owner_session(uid: int, bus=None) -> tuple[str, dict] | None:
    """The owner's graphical session on seat0: (object path, properties), or None."""
    bus = bus or _bus()
    sessions = _call(bus, LOGIN1, "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                     "ListSessions", None, GLib.VariantType("(a(susso))")).unpack()[0]
    best = None
    for _sid, suid, _user, seat, path in sessions:
        if suid != uid or seat != "seat0":
            continue
        props = _props(bus, path)
        if props.get("Type") not in GRAPHICAL or props.get("Class") != "user":
            continue
        if props.get("State") == "closing" or props.get("Remote"):
            continue
        if best is None or props.get("Active"):
            best = (path, props)
    return best


def target_state(uid: int) -> str:
    """signed-out, locked, attended (unlocked, not idle) or active."""
    found = owner_session(uid)
    if found is None:
        return "signed-out"
    _path, props = found
    if props.get("LockedHint"):
        return "locked"
    if props.get("Active") and not props.get("IdleHint"):
        return "attended"
    return "active"


def unlock(uid: int, timeout: float = 5.0) -> bool:
    """Unlock through logind's Unlock, which GNOME Shell's screen shield follows."""
    bus = _bus()
    found = owner_session(uid, bus)
    if found is None:
        return False
    path, _props_ = found
    _call(bus, LOGIN1, path, "org.freedesktop.login1.Session", "Unlock")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _props(bus, path).get("LockedHint"):
            return True
        time.sleep(0.1)
    return False


def lock(uid: int, timeout: float = 20.0) -> str:
    """Lock the owner's session: "locked" once GNOME Shell's shield sets LockedHint.

    logind's Lock is only a signal, and a shell that is still starting misses it, so it is sent
    again until LockedHint is set. A session that is still open after ``timeout`` is ended:
    the screen is never left open after Hop (S-3). Returns "locked", "signed-out" or "".
    """
    bus = _bus()
    found = owner_session(uid, bus)
    if found is None:
        return ""
    path = found[0]
    deadline = time.monotonic() + timeout
    resend = 0.0
    try:
        while time.monotonic() < deadline:
            if time.monotonic() >= resend:
                _call(bus, LOGIN1, path, "org.freedesktop.login1.Session", "Lock")
                resend = time.monotonic() + 2.0
            if _props(bus, path).get("LockedHint"):
                return "locked"
            time.sleep(0.1)
    except GLib.Error:
        pass
    try:
        _call(bus, LOGIN1, path, "org.freedesktop.login1.Session", "Terminate")
    except GLib.Error:
        pass
    return "signed-out" if owner_session(uid, bus) is None else ""


def gdm_sign_in(username: str, password: memoryview, timeout: float = 60.0) -> str | None:
    """Ask GDM (patch 0004) to sign ``username`` in on seat0. None on success, else the error."""
    read_end, write_end = os.pipe()
    try:
        written = 0
        while written < len(password):
            written += os.write(write_end, password[written:])
        os.close(write_end)
        write_end = -1
        fds = Gio.UnixFDList.new()
        fds.append(read_end)
        _call(_bus(), "org.gnome.DisplayManager", "/org/projectluma/GdmHop", "org.projectluma.GdmHop1",
              "SignIn", GLib.Variant("(sh)", (username, 0)), None, int(timeout * 1000), fds)
        return None
    except GLib.Error as error:
        return Gio.DBusError.get_remote_error(error) or error.message
    finally:
        os.close(read_end)
        if write_end >= 0:
            os.close(write_end)


def wait_for_session(uid: int, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if owner_session(uid) is not None:
            return True
        time.sleep(0.5)
    return False


def set_units(enabled: bool, units: tuple[str, ...]) -> None:
    """Enable and start (or stop and disable) the Hop host units that are installed."""
    bus = _bus()
    manager = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager")
    for unit in units:
        try:
            if enabled:
                _call(bus, *manager, "EnableUnitFiles", GLib.Variant("(asbb)", ([unit], False, True)))
                _call(bus, *manager, "StartUnit", GLib.Variant("(ss)", (unit, "replace")))
            else:
                _call(bus, *manager, "StopUnit", GLib.Variant("(ss)", (unit, "replace")))
                _call(bus, *manager, "DisableUnitFiles", GLib.Variant("(asb)", ([unit], False)))
        except GLib.Error as error:
            if "NoSuchUnit" not in (Gio.DBusError.get_remote_error(error) or "") and \
               "not found" not in error.message.lower():
                raise


# -- audit (U-1) -------------------------------------------------------------

AUDIT_FIELDS = ("event", "device", "name", "route", "result", "connection", "detail")
AUDIT_DAYS = 90


class Audit:
    def __init__(self, path: str):
        self.path = path

    def write(self, event: str, **fields: str) -> dict:
        record = {"time": int(time.time() * 1_000_000), "event": event}
        for key in AUDIT_FIELDS[1:]:
            value = fields.get(key)
            if value:
                record[key] = str(value)[:128]
        self._journal(record)
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "a") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
        except OSError:
            pass
        return record

    def recent(self, limit: int) -> list[dict]:
        try:
            with open(self.path) as handle:
                lines = handle.readlines()[-max(1, min(limit, 500)):]
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def prune(self, now: float) -> None:
        cutoff = int((now - AUDIT_DAYS * 86400) * 1_000_000)
        try:
            with open(self.path) as handle:
                kept = [line for line in handle if json.loads(line).get("time", 0) >= cutoff]
        except (OSError, ValueError):
            return
        tmp = self.path + ".new"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.writelines(kept)
        os.replace(tmp, self.path)

    @staticmethod
    def _journal(record: dict) -> None:
        message = "Hop " + record["event"] + "".join(
            f" {k}={record[k]}" for k in ("name", "route", "result") if k in record)
        lines = ["SYSLOG_IDENTIFIER=luma-hop-audit", "PRIORITY=5", "MESSAGE=" + message]
        lines += [f"LUMA_HOP_{k.upper()}={v}" for k, v in record.items() if k != "time"]
        payload = "".join(line.replace("\n", " ") + "\n" for line in lines).encode()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.sendto(payload, "/run/systemd/journal/socket")
        except OSError:
            pass
