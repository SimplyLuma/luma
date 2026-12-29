from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path

from .config import load_config
from . import base, look
from .engine import WineEngine
from .errors import RelayError
from .native_notifications import NotificationBroker
from .registry import capsule_root, read_manifest
from .sandbox import sandbox_command
from .wine_integration import sync_relay_bridge


def _create_notification_broker(
    socket_path: Path, manifest: dict[str, object]
) -> NotificationBroker | None:
    """Keep application launch independent from the desktop notification service."""
    try:
        return NotificationBroker(socket_path, manifest)
    except (OSError, RelayError):
        return None


def _console_script(root: Path, manifest: dict[str, object]) -> bool:
    """A batch file that runs the program and waits; its name needs no quoting on a command line."""
    executable, name = str(manifest["executable"]), str(manifest["name"])
    if any(ord(character) < 32 or character in '"\\' for character in executable):
        return False
    path = ("Z:" + executable.replace("/", "\\")).replace("%", "%%")
    title = "".join(character for character in name if character.isalnum() or character in " .-_()+")
    (root / "run").mkdir(mode=0o700, exist_ok=True)
    (root / "run/console.cmd").write_text(
        f'@chcp 65001 >nul\r\n@title {title}\r\n@"{path}"\r\n@pause\r\n', encoding="utf-8", newline="")
    return True


def run(app_id: str) -> int:
    manifest = read_manifest(app_id)
    root = capsule_root(app_id)
    base.refresh(root)
    look.apply(root / "prefix")
    sync_relay_bridge(root)
    notifications_enabled = bool(manifest.get("notifications", True))
    stop = threading.Event()
    thread: threading.Thread | None = None
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    runtime_key = hashlib.sha256(app_id.encode("utf-8")).hexdigest()[:16]
    socket_directory = runtime / "luma-relay" / runtime_key
    socket_path = socket_directory / "notify.sock"
    broker: NotificationBroker | None = None
    if notifications_enabled:
        broker = _create_notification_broker(socket_path, manifest)
        if broker is not None:
            ready = threading.Event()
            thread = threading.Thread(
                target=broker.serve, args=(stop, ready), daemon=True
            )
            thread.start()
            ready.wait(timeout=1)
            if not socket_path.is_socket():
                broker = None

    # A program made for the command line gets a console window that stays
    # until the person has read it.
    program = '/usr/bin/wine "$1"'
    if manifest.get("console") and _console_script(root, manifest):
        program = r"/usr/bin/wineconsole cmd.exe /c 'Z:\relay\run\console.cmd'"
    command = [
        "/bin/sh",
        "-c",
        f'cd "${{1%/*}}" 2>/dev/null; {program}; status=$?; /usr/bin/wineserver -w; exit "$status"',
        "luma-relay-session",
        str(manifest["executable"]),
    ]
    argv, environment = sandbox_command(
        root,
        command,
        network=bool(manifest.get("network", True)),
        grants=list(manifest.get("grants", [])),
        notification_socket="/relay-notify/notify.sock" if broker is not None else None,
        notification_socket_host=socket_path if broker is not None else None,
        notifications_enabled=notifications_enabled,
    )
    try:
        return subprocess.run(argv, env=environment, check=False).returncode
    finally:
        stop.set()
        if thread is not None:
            thread.join(timeout=2)
        socket_path.unlink(missing_ok=True)
        try:
            socket_directory.rmdir()
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-relay-session")
    parser.add_argument("app_id")
    arguments = parser.parse_args(argv)
    try:
        if not WineEngine(load_config()).available:
            raise RelayError("Windows programs can't run on this computer yet.")
        return run(arguments.app_id)
    except RelayError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
