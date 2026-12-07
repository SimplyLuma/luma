# SPDX-License-Identifier: Apache-2.0
"""Whether this session needs the agent: never in the GNOME session, whose Shell shows these approvals itself.

The session's provider is the one /usr/libexec/luma-os/session-shell picks for its desktop (loginctl's Desktop,
XDG_SESSION_DESKTOP, and XDG_CURRENT_DESKTOP), as the shell health check picks it. gnome.conf, which also answers for
every desktop no provider names, means GNOME Shell: the agent does not run. So it runs only where a session provider
other than GNOME's (a desktop Mod's plasma.conf, say) names the running desktop, no org.gnome.Shell owner is on the
session bus, and the session is not the greeter. A missing helper (an image older than the providers) is GNOME too.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable, Mapping

SESSION_SHELL = "/usr/libexec/luma-os/session-shell"
GNOME_SHELL_NAME = "org.gnome.Shell"


def session_provider(environ: Mapping[str, str], *, helper: str = SESSION_SHELL,
                     run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> str:
    """The provider file the session's desktops map to, or "" when the helper can't say."""
    desktops = [environ.get("XDG_SESSION_DESKTOP", ""), environ.get("XDG_CURRENT_DESKTOP", "")]
    try:
        result = run([helper, *desktops], capture_output=True, text=True, timeout=10, check=True,
                     env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = (result.stdout or "").strip().splitlines()
    return lines[-1] if lines else ""


def decide(environ: Mapping[str, str], *, provider: Callable[[Mapping[str, str]], str] = session_provider,
           name_has_owner: Callable[[str], bool]) -> tuple[bool, str]:
    """(run, why)."""
    if environ.get("XDG_SESSION_CLASS") == "greeter":
        return False, "the greeter shows no approvals"
    file = provider(environ)
    if not file or Path(file).name == "gnome.conf":
        return False, "GNOME session: GNOME Shell shows these approvals"
    if name_has_owner(GNOME_SHELL_NAME):
        return False, f"{GNOME_SHELL_NAME} is on the session bus and shows these approvals"
    return True, f"session provider {file}"


def name_has_owner(name: str) -> bool:
    """Whether the name has an owner on the session bus. Unanswerable counts as yes: when in doubt, stay out."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                              GLib.Variant("(s)", (name,)), GLib.VariantType("(b)"), Gio.DBusCallFlags.NONE, 5000, None)
        return bool(reply.unpack()[0])
    except Exception:  # noqa: BLE001 - no bus, no GI: don't run
        return True


def should_run(environ: Mapping[str, str] | None = None) -> tuple[bool, str]:
    return decide(os.environ if environ is None else environ, name_has_owner=name_has_owner)
