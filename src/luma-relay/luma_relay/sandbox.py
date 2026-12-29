from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from . import dotnet
from .errors import RelayError
from . import base, display, fonts
from .wine_integration import relay_bridge_bindings, wine_runtime_root


def _runtime_socket(arguments: list[str], path: Path, runtime: Path) -> None:
    if path.exists():
        if path.parent != runtime:
            arguments.extend(("--dir", str(path.parent)))
        arguments.extend(("--bind", str(path), str(path)))


def _runtime_authority(arguments: list[str], runtime: Path) -> Path | None:
    value = os.environ.get("XAUTHORITY")
    if not value:
        return None
    authority = Path(value).absolute()
    try:
        authority.relative_to(runtime.absolute())
    except ValueError:
        return None
    if not authority.is_file():
        return None
    if authority.parent != runtime:
        arguments.extend(("--dir", str(authority.parent)))
    arguments.extend(("--ro-bind", str(authority), str(authority)))
    return authority


#: Where Wine looks for a home folder; empty, and nobody's name.
HOME = Path("/home/.windows")


def sandbox_command(
    capsule: Path,
    command: list[str],
    *,
    source: Path | None = None,
    network: bool = True,
    grants: list[dict[str, Any]] | None = None,
    notification_socket: str | None = None,
    notification_socket_host: Path | None = None,
    notifications_enabled: bool = True,
) -> tuple[list[str], dict[str, str]]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RelayError("Windows programs cannot run on this device.", "runtime-missing")
    uid = os.getuid()
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}"))
    capsule = capsule.absolute()
    arguments = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
    ]
    if network:
        arguments.append("--share-net")
    arguments.extend(
        (
            "--ro-bind", "/usr", "/usr",
            "--ro-bind", "/etc", "/etc",
            "--ro-bind", "/sys", "/sys",
            "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--dir", "/home",
            "--dir", str(HOME),
            "--dir", "/run",
            "--dir", "/run/user",
            "--dir", f"/run/user/{uid}",
            "--bind", str(capsule), "/relay",
        )
    )
    arguments.extend(base.mounts(capsule))
    arguments.extend(fonts.mounts())
    # Names on the network, printers and game controllers.
    for path in ("/run/systemd/resolve", "/run/cups/cups.sock"):
        if Path(path).exists():
            arguments.extend(("--ro-bind", path, path))
    for path in ("/dev/input", *sorted(str(node) for node in Path("/dev").glob("video[0-9]*"))):
        if Path(path).exists():
            arguments.extend(("--dev-bind", path, path))
    # Wine looks here for the parts it adds on demand; all programs read the same ones.
    parts = dotnet.shared_folder()
    if parts.is_dir():
        arguments.extend(("--ro-bind", str(parts), "/relay/cache/wine"))
    bridge_bindings = relay_bridge_bindings(capsule)
    wine_root = wine_runtime_root()
    if wine_root is not None:
        for architecture in ("x86_64-windows", "i386-windows"):
            override = Path("/usr/libexec/luma-relay/wine") / architecture / "explorer.exe"
            stock = wine_root / architecture / "explorer.exe"
            if override.is_file() and stock.is_file():
                arguments.extend(("--ro-bind", str(override), str(stock)))
    for bridge_source, destination in bridge_bindings:
        arguments.extend(("--ro-bind", str(bridge_source), str(destination)))
    if notification_socket_host is not None and notification_socket_host.exists():
        arguments.extend(
            (
                "--ro-bind", str(notification_socket_host.parent), "/relay-notify",
            )
        )
    if Path("/dev/dri").exists():
        arguments.extend(("--dir", "/dev/dri", "--dev-bind", "/dev/dri", "/dev/dri"))
    if Path("/dev/ntsync").exists():
        arguments.extend(("--dev-bind", "/dev/ntsync", "/dev/ntsync"))
    if Path("/run/udev").exists():
        arguments.extend(("--ro-bind", "/run/udev", "/run/udev"))
    if Path("/tmp/.X11-unix").exists():
        arguments.extend(("--ro-bind", "/tmp/.X11-unix", "/tmp/.X11-unix"))

    wayland = os.environ.get("WAYLAND_DISPLAY")
    if wayland:
        _runtime_socket(arguments, runtime / wayland, runtime)
    for relative in ("pipewire-0", "pipewire-0-manager", "pulse/native"):
        _runtime_socket(arguments, runtime / relative, runtime)
    xauthority = _runtime_authority(arguments, runtime)

    if source is not None:
        arguments.extend(("--dir", "/source"))
        # Under its own name: installers look at it.
        arguments.extend(("--ro-bind", str(source.absolute()), f"/source/{source.name}"))

    # Folders are where they really are, so a path the program shows means the
    # same everywhere. A folder comes before those inside it.
    # Whatever was written down earlier: decided again at each start, for the folder it is now.
    shared = {Path(str(grant.get("path", ""))).resolve(): grant for grant in grants or []
              if base.may_share(Path(str(grant.get("path", ""))))}
    for folder in sorted(shared, key=lambda path: len(path.parts)):
        option = "--bind" if shared[folder].get("mode") == "read-write" else "--ro-bind"
        arguments.extend((option, str(folder), str(folder)))
        for name, is_folder in base.hidden_in(folder):
            place = str(folder / name)
            arguments.extend(("--tmpfs", place) if is_folder else ("--ro-bind", "/dev/null", place))

    # /home is a link to /var/home: files dropped or pasted from other windows name the short path.
    home = Path.home()
    if home.resolve() != home and home.parent == Path("/home"):
        arguments.extend(("--symlink", str(home.resolve()), str(home)))

    arguments.extend(("--chdir", "/relay", "--"))
    arguments.extend(command)
    environment = {
        "HOME": str(HOME),
        "USER": os.environ.get("USER", "luma"),
        "LOGNAME": os.environ.get("LOGNAME", os.environ.get("USER", "luma")),
        "PATH": "/usr/bin:/bin",
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "XDG_RUNTIME_DIR": str(runtime),
        "XDG_CACHE_HOME": "/relay/cache",
        "WINEPREFIX": "/relay/prefix",
        "WINEARCH": "win64",
        "WINEDEBUG": "-all",
        "WINEDLLOVERRIDES": "winemenubuilder.exe=d",
        "LUMA_RELAY_NOTIFICATIONS": "1" if notifications_enabled else "0",
    }
    if notification_socket:
        environment["LUMA_RELAY_NOTIFY_SOCKET"] = notification_socket
    if xauthority is not None:
        environment["XAUTHORITY"] = str(xauthority)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "PULSE_SERVER"):
        if os.environ.get(name):
            environment[name] = os.environ[name]
    environment.update(display.environment(display.display_scale()))
    return arguments, environment
