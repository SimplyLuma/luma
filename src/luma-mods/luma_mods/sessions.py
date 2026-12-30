# SPDX-License-Identifier: Apache-2.0
"""luma-mods session NAME|prairie [--user USER] [--stay]: sign in to another desktop or shell.

Sets the person's saved session in AccountsService (what GDM signs in to next) to the Mod's session, or
to Prairie ("gnome"), and ends the current session, so the next sign-in (the PIN on a phone) lands
there. No reboot. The Mods app's Use now and Use Prairie do the same through the Mods service (UseDesktop:
use(), below), since its sandbox reaches neither AccountsService nor logind. --user changes another person's
session and ends theirs (an administrator, or root over SSH: the recovery path when a shell is broken).
--stay sets the session without ending the current one.

The session trial (session_trial.py) watches the first sign-in and sends the person back to Prairie if the
Mod's session does not start.
"""
from __future__ import annotations

import argparse
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

PRAIRIE = "gnome"
# luma-hold: desktops change under open apps. The Mod's name here, and the desktop's name there.
HOLD = Path(os.environ.get("LUMA_HOLD_DESKTOPS", "/usr/share/luma/desktops"))
HOLD_CONTROLLER = "/usr/libexec/luma-swap/swapd"
HOLD_SEAT = Path("/run/luma-swap/seat")
HELD = {"prairie": "prairie", "kde-plasma": "kde", "gnome": "gnome", "hyprland": "hyprland", "cosmic": "cosmic"}
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}


class SessionError(RuntimeError):
    pass


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(list(args), capture_output=True, text=True, check=False, timeout=60,
                            env={**os.environ, **ENV})
    if check and result.returncode != 0:
        raise SessionError((result.stderr or result.stdout).strip().splitlines()[-1:][0]
                           if (result.stderr or result.stdout).strip() else f"{args[0]} failed")
    return result


def session_name(name: str) -> str:
    """The AccountsService session for NAME: "gnome" for Prairie, else the turned-on desktop Mod's first
    session file."""
    if name.casefold() == "prairie":
        return PRAIRIE
    from . import builtin_engine as engine
    try:
        manifest = engine.load(name)
    except (engine.EngineError, OSError, ValueError) as error:
        if os.geteuid() == 0:
            raise SessionError(f"{name} is not a desktop or shell on this computer") from error
        # The engine's records are root's (/var/lib/luma/mods is 0700): a person asks the Mods service.
        title, on, sessions = listed(name)
    else:
        sessions = manifest.get("desktop", {}).get("sessions", []) if engine.is_desktop(manifest) else []
        title, on = engine.short_title(manifest), engine.enabled(manifest)
    if not sessions:
        raise SessionError(f"{name} is not a desktop or shell")
    if not on:
        raise SessionError(f"{title} is off. Turn it on in Mods first")
    present = [path for path in sessions if os.path.exists(path)]
    if not present:
        raise SessionError(f"{title} is not ready yet")
    return Path(present[0]).stem


def list_desktops() -> str:
    """ListDesktops' JSON, asked from this process: the service admits /usr/bin/luma-mods itself, not a helper."""
    from gi.repository import Gio, GLib
    from . import desktops
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    reply = bus.call_sync(desktops.BUS_NAME, desktops.OBJECT_PATH, desktops.INTERFACE, "ListDesktops", None,
                          GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NONE, 30000, None)
    return reply.unpack()[0]


def listed(name: str) -> tuple[str, bool, list[str]]:
    """A desktop Mod as the Mods service lists it (ListDesktops): title, whether it is on, session files."""
    from . import desktops
    try:
        listing = desktops.parse_listing(list_desktops())
    except Exception as error:  # noqa: BLE001 -- no bus, refused, or not a listing
        raise SessionError("Luma could not reach the Mods service") from error
    for desktop in listing.desktops:
        if desktop.name == name:
            # The listing names sessions by their file's stem.
            return desktop.title, desktop.on, [
                next((path for path in paths if os.path.exists(path)), paths[0]) for paths in
                ([f"/usr/share/wayland-sessions/{stem}.desktop", f"/usr/share/xsessions/{stem}.desktop"]
                 for stem in desktop.sessions)]
    raise SessionError(f"{name} is not a desktop or shell on this computer")


def set_session(uid: int, session: str) -> None:
    accounts = ("org.freedesktop.Accounts", "/org/freedesktop/Accounts", "org.freedesktop.Accounts")
    found = run("busctl", "--json=short", "call", *accounts, "FindUserById", "x", str(uid))
    try:
        path = json.loads(found.stdout)["data"][0]
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise SessionError("Luma could not find this person's account") from error
    run("busctl", "call", accounts[0], path, "org.freedesktop.Accounts.User", "SetSession", "s", session)


def log_out(user: str | None) -> None:
    if user is not None:
        run("loginctl", "terminate-user", user, check=False)
        return
    # GNOME's session manager (Prairie, and shells started by gnome-session): no prompt.
    if run("gdbus", "call", "--session", "--dest", "org.gnome.SessionManager", "--object-path",
           "/org/gnome/SessionManager", "--method", "org.gnome.SessionManager.Logout", "1",
           check=False).returncode == 0:
        return
    session = os.environ.get("XDG_SESSION_ID", "")
    if session.isalnum():
        run("loginctl", "terminate-session", session)
    else:
        raise SessionError("Luma could not end this session. Sign out to switch")


def held_name(name: str) -> str:
    """What luma-hold calls that desktop; "" where it can't change to it (not installed, or no computer)."""
    from . import builtin_engine as engine
    held = HELD.get(name.casefold(), "")
    if not held or not (HOLD / held / "conf").is_file() or engine.device_presentation() != "desktop":
        return ""
    return held


def held_seat() -> int | None:
    """Whose session luma-hold looks after now."""
    try:
        for line in HOLD_SEAT.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _tab, value = line.partition("\t")
            if key == "uid" and value.isdecimal():
                return int(value)
    except OSError:
        pass
    return None


def hold(uid: int, held: str) -> bool:
    return run("systemctl", "start", f"luma-hold-on@{uid}:{held}.service", check=False).returncode == 0


def keep_apps(uid: int) -> None:
    """From the Mods service: the same desktop at the next sign-in, but from then on it changes under open apps."""
    from . import builtin_engine as engine, session_trial
    saved = session_trial.saved_session(uid)
    if saved == "luma-hold":
        return
    names = ["prairie"] if saved in ("", PRAIRIE) else [
        name for name in engine.names() if saved in {Path(path).stem.casefold() for path in
                                                     engine.load_or_offer(name).get("desktop", {}).get("sessions", [])}]
    held = held_name(names[0]) if names else ""
    if not held or not hold(uid, held):
        raise SessionError("This desktop can't be changed with your apps open")


def use(name: str, uid: int) -> None:
    """From the Mods service (root), for the person who asked: their next sign-in is NAME ("prairie" or a
    turned-on desktop Mod). end_session() then ends the session they are in."""
    session, held = session_name(name), held_name(name)
    # From this sign-in on the desktop changes under open apps. That is what this session is for, so nobody
    # who never changed desktops runs it.
    if held and hold(uid, held):
        return
    set_session(uid, session)


def end_session(uid: int) -> bool:
    """From the Mods service: end the person's own graphical session, as signing out does. GNOME's session
    manager ends Prairie and the shells gnome-session started (no prompt); any other session is ended by
    logind."""
    from . import builtin_engine as engine
    if held_seat() == uid and run(HOLD_CONTROLLER, "signout", check=False).returncode == 0:
        return True
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        return False
    if engine.run("busctl", "--user", f"--machine={user}@.host", "--auto-start=no", "--timeout=10", "call",
                  "org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager", "Logout",
                  "u", "1", check=False, timeout=30).returncode == 0:
        return True
    session = run("loginctl", "show-user", str(uid), "-p", "Display", "--value", check=False).stdout.strip()
    return session.isalnum() and run("loginctl", "terminate-session", session, check=False).returncode == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-mods session", description=__doc__.splitlines()[0])
    parser.add_argument("name", help="a turned-on desktop or shell Mod, or prairie")
    parser.add_argument("--user", help="another person (administrators)")
    parser.add_argument("--stay", action="store_true", help="set the session, don't sign out")
    args = parser.parse_args(argv)
    try:
        try:
            uid = pwd.getpwnam(args.user).pw_uid if args.user else os.getuid()
        except KeyError as error:
            raise SessionError(f"there is no user {args.user}") from error
        session = session_name(args.name)
        set_session(uid, session)
        if not args.stay:
            log_out(args.user)
    except SessionError as error:
        print(f"luma-mods session: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
