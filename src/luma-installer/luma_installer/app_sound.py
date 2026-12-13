# SPDX-License-Identifier: Apache-2.0
"""Sound for every application format: play freely, record only with the microphone (ADR-052, Permissions 5).

An application reaches sound through PulseAudio, which every application made
before PipeWire speaks, and PulseAudio's protocol says nothing trustworthy
about who is speaking: a client names itself, and pipewire-pulse lets the
names it sends replace the ones the server set (``PULSE_PROP``). So the
session's PulseAudio socket identifies nobody, and the person's microphone
permission (the portal's devices / microphone row, keyed by the application's
ID) cannot be applied on it.

Each application therefore gets a PulseAudio server of its own,
``luma-application-sound@APP`` (``data/pipewire/luma-application-sound.conf.in``):
a socket-activated pipewire-pulse whose socket is the only PulseAudio socket
the application sees, whose rules give every client the application's ID after
whatever the client sent, and which connects to PipeWire on a socket no
application sees (``pipewire-0-application-pulse``). WirePlumber trusts that
ID on that socket only and applies the permission live
(``data/pipewire/application-sound.lua``): playback as before, recording
refused cleanly once the person switched the microphone off, which ends a recording
at once. The server also refuses module loading, which on the session's
socket let any application run modules (and write files) outside its sandbox.

* Capsules, store trees and AppImages: the launcher starts the socket and
  mounts it as the application's ``pulse/native`` (``session_boundary``); no
  application is given the session's PulseAudio socket.
* Flatpaks: ``flatpak run`` binds the socket over the path where
  ``--socket=pulseaudio`` would put the session's (``socket APP`` below
  starts it and prints its path). A Flatpak still on the session's socket is
  held to the same permission by the ID pipewire-pulse gives it, which the
  application can overwrite; the bind is what makes it binding.

The server starts on the first connection and stays until the session ends
or the application is removed; an application that makes no sound costs a
listening socket.

No application is asked about: its first recording is allowed and stored
(``app_in_use``), and Settings has the switch (ADR-052, Amendment 4).
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

UNIT = "luma-application-sound"
UNIT_DIRECTORIES = (Path("/usr/lib/systemd/user"), Path("/etc/systemd/user"))
FOLDER = "luma-sound"
_APP = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}\Z")

def valid(app: str) -> bool:
    return bool(_APP.fullmatch(app or "")) and not app.startswith(".")


def escape(app: str) -> str:
    """``systemd-escape APP``: the unit instance for an application ID."""
    out = []
    for index, character in enumerate(app):
        if character == "/":
            out.append("-")
        elif (character.isascii() and (character.isalnum() or character in ":_.")) and not (index == 0 and character == "."):
            out.append(character)
        else:
            out.extend(f"\\x{byte:02x}" for byte in character.encode("utf-8"))
    return "".join(out)


def unit(app: str, kind: str = "socket") -> str:
    return f"{UNIT}@{escape(app)}.{kind}"


def installed(directories=UNIT_DIRECTORIES) -> bool:
    """This system has the per-application server (the package that brings it is installed)."""
    return any((directory / f"{UNIT}@.socket").exists() for directory in directories)


def socket_path(app: str, runtime: Path) -> Path:
    return runtime / FOLDER / app / "native"


def start(app: str, runtime: Path, *, runner=subprocess.run, directories=UNIT_DIRECTORIES) -> Path | None:
    """The application's own PulseAudio socket, listening; None when this system has none."""
    if not valid(app) or not installed(directories):
        return None
    path = socket_path(app, runtime)
    try:
        runner(["systemctl", "--user", "start", unit(app)], capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return path if path.is_socket() else None


def disable(app: str, *, runner=subprocess.run) -> None:
    """The application was removed: its socket, server and folder go (the socket's ExecStopPost)."""
    if not valid(app):
        return
    try:
        runner(["systemctl", "--user", "disable", "--now", unit(app), unit(app, "service")], capture_output=True,
               text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def flatpak_asks(sockets: list[str], filesystems: list[str]) -> bool:
    """A Flatpak that can record today: the PulseAudio socket or PipeWire's."""
    return "pulseaudio" in sockets or any(item.split(":")[0] in {"xdg-run/pipewire-0", "xdg-run/pipewire-0/"}
                                         for item in filesystems)


def desktop_entry(app: str) -> dict[str, str]:
    """The [Desktop Entry] keys of an application's launcher (Luma's, a Flatpak's export or the system's)."""
    from .desktop import applications_root
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    for folder in (applications_root(), data / "flatpak/exports/share/applications",
                   Path("/var/lib/flatpak/exports/share/applications"), Path("/usr/share/applications")):
        try:
            text = (folder / f"{app}.desktop").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        entry: dict[str, str] = {}
        section = ""
        for line in text.splitlines():
            if line.startswith("["):
                section = line.strip()
            elif section == "[Desktop Entry]" and "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                entry.setdefault(key.strip(), value.strip())
        return entry
    return {}


def main(argv: list[str] | None = None) -> int:
    """``socket APP``: start APP's server socket and print its path (for flatpak run)."""
    import sys
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == "socket":
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        path = start(argv[1], runtime)
        if path is None:
            return 1
        print(path)
        return 0
    print("usage: python3 -m luma_installer.app_sound socket APP", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
