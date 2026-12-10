# SPDX-License-Identifier: Apache-2.0
"""luma-mods session NAME|prairie [--user USER] [--stay]: sign in to another desktop or shell.

Sets the person's saved session in AccountsService (what GDM signs in to next) to the Mod's session, or
to Prairie ("gnome"), and ends the current session, so the next sign-in (the PIN on a phone) lands
there. No reboot. The Mods app's Use now and Use Prairie run this. --user changes another person's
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
        raise SessionError(f"{name} is not a desktop or shell on this computer") from error
    sessions = manifest.get("desktop", {}).get("sessions", []) if engine.is_desktop(manifest) else []
    if not sessions:
        raise SessionError(f"{name} is not a desktop or shell")
    if not engine.enabled(manifest):
        raise SessionError(f"{engine.short_title(manifest)} is off. Turn it on in Mods first")
    present = [path for path in sessions if os.path.exists(path)]
    if not present:
        raise SessionError(f"{engine.short_title(manifest)} is not ready yet")
    return Path(present[0]).stem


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
