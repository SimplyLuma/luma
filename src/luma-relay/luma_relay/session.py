from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import load_config
from . import base, look
from .engine import WineEngine
from .errors import RelayError
from .native_notifications import NotificationBroker
from .registry import capsule_root, read_manifest
from .sandbox import sandbox_command
from .shortcuts import host_path
from .wine_integration import sync_relay_bridge


def _create_notification_broker(
    socket_path: Path, manifest: dict[str, object]
) -> NotificationBroker | None:
    """Keep application launch independent from the desktop notification service."""
    try:
        return NotificationBroker(socket_path, manifest)
    except (OSError, RelayError):
        return None


def split_arguments(line: str) -> list[str]:
    """The arguments of a shortcut, split where Windows splits them."""
    return [part.replace('"', "") for part in re.findall(r'(?:[^\s"]|"[^"]*"?)+', line.split("\0", 1)[0])]


def _claim(root: Path) -> object | None:
    """Own this environment for one session, or ask the session that does to open the program again.

    Two Wine servers must never share an environment: the second would write
    its registry over the first one's.
    """
    folder = root / "run"
    folder.mkdir(mode=0o700, exist_ok=True)
    again = folder / "again"
    for _attempt in range(50):
        lock = (folder / "lock").open("w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            try:
                descriptor = os.open(again, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:  # the other session is only just starting, or ending
                time.sleep(0.1)
                continue
            os.write(descriptor, b"\n")
            os.close(descriptor)
            return None
        again.unlink(missing_ok=True)
        os.mkfifo(again, 0o600)
        return lock
    raise RelayError("This program is still closing. Try again in a moment.")


def _working_folder(root: Path, executable: str) -> str:
    """Programs look for their own files where they start: beside the program."""
    if executable.startswith("/"):
        return executable.rsplit("/", 1)[0] or "/"
    program = host_path(root / "prefix", executable)
    return f"/relay/{program.parent.relative_to(root)}" if program else "/relay"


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
    lock = _claim(root)
    if lock is None:
        return 0
    waiting = 0
    if not base.ready() or base.outdated(root):
        from .open import say_it_takes_longer
        waiting = say_it_takes_longer(str(manifest["name"]))
    base.refresh(root)
    base.update(root)
    if waiting:
        from .open import close_note
        close_note(waiting)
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
    program = '/usr/bin/wine "$@"'
    if manifest.get("console") and _console_script(root, manifest):
        program = r"/usr/bin/wineconsole cmd.exe /c 'Z:\relay\run\console.cmd'"
    executable = str(manifest["executable"])
    command = [
        "/bin/sh",
        "-c",
        # The loop opens the program again when it is started a second time.
        'cd "$1"; shift; '
        f'while read -r _ </relay/run/again; do {program} & done & '
        f'{program}; status=$?; /usr/bin/wineserver -w; exit "$status"',
        "luma-relay-session",
        _working_folder(root, executable),
        executable,
        *split_arguments(str(manifest.get("arguments", ""))),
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
        lock.close()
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
