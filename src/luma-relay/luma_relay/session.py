from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import dotnet
from .config import load_config
from .display import display_scale
from .engine import WineEngine
from .errors import RelayError
from .native_notifications import NotificationBroker
from .prefix import person_folders, prepare_start
from .registry import capsule_root, read_manifest
from .sandbox import sandbox_command
from .shortcuts import host_path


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
    return [part.replace('"', "") for part in re.findall(r'(?:[^\s"]|"[^"]*"?)+', line)]


def _outside(root: Path, executable: str) -> Path:
    if executable.startswith("/relay/"):
        return root / executable.removeprefix("/relay/")
    return Path(executable)


def _add_dotnet(root: Path) -> None:
    dotnet.fetch()
    argv, environment = sandbox_command(
        root, ["/usr/bin/wine", "control.exe", "appwiz.cpl", "install_mono"], network=False)
    subprocess.run(argv, env=environment, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    argv, environment = sandbox_command(root, ["/usr/bin/wineserver", "-w"], network=False)
    subprocess.run(argv, env=environment, check=False)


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
    raise RelayError("This program is still closing. Try again in a moment.", "failed")


def _note(root: Path, code: str, status: int) -> None:
    """How the last start went, for whoever explains it to the person."""
    path = root / "logs/last-start.json"
    path.write_text(json.dumps({"code": code, "status": status}) + "\n", encoding="utf-8")


def run(app_id: str) -> int:
    manifest = read_manifest(app_id)
    root = capsule_root(app_id)
    lock = _claim(root)
    if lock is None:
        return 0
    WineEngine(load_config()).prepare(root)
    executable = str(manifest["executable"])
    folders = person_folders()
    bound = list(folders.values())
    program = Path(executable)
    if program.is_absolute() and not executable.startswith("/relay/"):
        if not program.is_file():
            raise RelayError(f"{program.name} is no longer where it was.", "file-changed")
        # Beside its own files, wherever they lie: a stick, a folder of the home.
        if not any(program.is_relative_to(folder) for folder in bound):
            bound.append(program.parent)
    prefix = root / "prefix"
    prepare_start(
        prefix, scale=display_scale(), folders=folders,
        wayland=bool(os.environ.get("WAYLAND_DISPLAY")),
    )
    if manifest.get("dotnet") and not dotnet.installed(prefix) and dotnet.is_dotnet(
            host_path(prefix, executable) or _outside(root, executable)):
        _add_dotnet(root)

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

    command = [
        "/bin/sh",
        "-c",
        # The loop opens the program again when it is started a second time.
        'case $1 in /*) cd "${1%/*}" ;; esac; '
        'while read -r _ </relay/run/again; do /usr/bin/wine "$@" & done & '
        '/usr/bin/wine "$@"; status=$?; /usr/bin/wineserver -w; exit "$status"',
        "luma-relay-session",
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
        folders=bound,
    )
    started = time.monotonic()
    log = root / "logs/last-start.log"
    log.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        with log.open("w", encoding="utf-8") as output:
            status = subprocess.run(
                argv, env=environment, check=False, stdout=output, stderr=subprocess.STDOUT).returncode
        # A program that ends by itself with an error in its first seconds did not open.
        _note(root, "start-failed" if status and time.monotonic() - started < 15 else "", status)
        return status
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
            raise RelayError("Windows programs cannot run on this device.", "runtime-missing")
        return run(arguments.app_id)
    except RelayError as error:
        try:
            _note(capsule_root(arguments.app_id), error.code, 1)
        except (OSError, RelayError):
            pass
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
