from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import dotnet
from .config import load_config
from . import addresses, base, inside, on_screen, registry
from .look import set_up
from .engine import WineEngine, program_place
from .errors import RelayError
from .links import Door
from .native_notifications import NotificationBroker
from .registry import capsule_root, read_manifest
from .sandbox import sandbox_command
from .shortcuts import host_path, place, split_arguments


START = Path("/usr/share/luma-relay/windows") / (
    # luma-wine builds the same source for ARM.
    "luma-start.exe" if platform.machine() == "x86_64" else "luma-start-arm64.exe")
#: How long a program that is open gets for an address before its window comes to the front.
ANSWERS_SECONDS = 1.5
# In the sandbox: opens the program, and again when it is started a second time.
# An address of its own goes to what the program entered for it instead, as one
# word: open-SCHEME has a word on each line, with %1 for the address.
SESSION = r'''
opens() {
  if [ -z "$address" ]; then PROGRAM; return; fi
  set --
  while IFS= read -r word; do
    case $word in *'%1'*) word=${word%%'%1'*}$address${word#*'%1'};; esac
    set -- "$@" "$word"
  done <"/relay-run/open-${address%%:*}"
  /usr/bin/wine "$@"
}
cd "$1"; first=$2; shift 2
while IFS= read -r address; do opens "$@" & done <>/relay-run/again &
address=$first; opens "$@"; status=$?
/usr/bin/wineserver -w
exit "$status"
'''


def _create_notification_broker(
    socket_path: Path, manifest: dict[str, object]
) -> NotificationBroker | None:
    """Keep application launch independent from the desktop notification service."""
    try:
        return NotificationBroker(socket_path, manifest)
    except (OSError, RelayError):
        return None


def _to_read(root: Path, executable: str) -> Path | inside.File:
    """The program's file, for looking at it from outside."""
    if executable.startswith("/relay/"):
        return inside.File(root, executable.removeprefix("/relay/"))
    if executable.startswith("/"):
        return Path(executable)
    found = place(root / "prefix", executable)
    if found is None:
        raise RelayError("This program is no longer installed.", "file-changed")
    return inside.File(root / "prefix", found)


def _claim(app_id: str, address: str = "") -> object | None:
    """Own this environment for one session, or ask the session that does to open the program again,
    or the address for it.

    Two Wine servers must never share an environment: the second would write
    its registry over the first one's.
    """
    folder = registry.state_root(app_id, make=True) / "run"
    folder.mkdir(mode=0o700, exist_ok=True)
    again = folder / "again"
    for _attempt in range(50):
        lock = registry.lock(app_id)
        if lock is None:
            try:
                descriptor = os.open(again, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:  # the other session is only just starting, or ending
                time.sleep(0.1)
                continue
            try:
                os.write(descriptor, address.encode("ascii") + b"\n")  # in one piece
            except OSError:
                pass  # it was asked often enough and has not answered yet
            finally:
                os.close(descriptor)
            return None
        again.unlink(missing_ok=True)
        os.mkfifo(again, 0o600)
        return lock
    raise RelayError("This program is still closing. Try again in a moment.", "failed")


def _note(app_id: str, code: str, status: int) -> None:
    """How the last start went, for whoever explains it to the person."""
    path = registry.state_root(app_id, make=True) / "last-start.json"
    path.write_text(json.dumps({"code": code, "status": status}) + "\n", encoding="utf-8")


def _working_folder(root: Path, executable: str) -> str:
    """Programs look for their own files where they start: beside the program."""
    if executable.startswith("/"):
        return executable.rsplit("/", 1)[0] or "/"
    program = host_path(root / "prefix", executable)
    return f"/relay/{program.parent.relative_to(root)}" if program else "/relay"


def _in_windows(executable: str) -> str:
    return "Z:" + executable.replace("/", "\\") if executable.startswith("/") else executable


def ordinary_user(executable: str) -> list[str]:
    """What goes before a program so that it doesn't run as an administrator (windows/luma-start.c)."""
    if not executable.lower().endswith(".exe") or not START.is_file():
        return []
    return [str(START)]


def _console_script(folder: Path, executable: str, name: str) -> bool:
    """A batch file that runs the program and waits; its name needs no quoting on a command line."""
    if any(ord(character) < 32 or character in '"\\' for character in executable):
        return False
    path = _in_windows(executable).replace("%", "%%")
    # Without "call" one list of commands ends the other, and nobody could read what it said.
    call = "call " if executable.lower().endswith((".bat", ".cmd")) else ""
    title = "".join(character for character in name if character.isalnum() or character in " .-_()+")
    (folder / "console.cmd").write_text(
        f'@chcp 65001 >nul\r\n@title {title}\r\n@{call}"{path}"\r\n@pause\r\n', encoding="utf-8", newline="")
    return True


def run(app_id: str, address: str = "") -> int:
    read_manifest(app_id)
    if address:
        try:
            address = addresses.prepare(app_id, capsule_root(app_id) / "prefix", address, ordinary_user)
        except ValueError as error:
            raise RelayError("This address is not for this program.") from error
    lock = _claim(app_id, address)
    if lock is None:
        if address:
            # The browser is in front, and the program is what the person wants to see now.
            time.sleep(ANSWERS_SECONDS)
            on_screen.bring_forward(addresses.window_class(app_id, address))
        return 0
    try:
        return _run(app_id, address)
    except OSError as error:
        raise RelayError(f"This program's own space can't be used: {error.strerror or error}.") from error
    finally:
        lock.close()


def _end_session() -> None:
    """At once, with everything it started, when it has a process group of its own (``launch`` gives it one)."""
    if os.getpgrp() == os.getpid():
        os.killpg(0, signal.SIGKILL)


def _run(app_id: str, address: str = "") -> int:
    """One session, for the owner of the environment."""
    manifest = read_manifest(app_id)
    root = capsule_root(app_id)
    inside.check(root)
    ours = registry.state_root(app_id) / "run"
    waiting = None
    longer = base.takes_longer(root)
    if longer:
        from .open import say_it_takes_longer
        waiting = say_it_takes_longer(str(manifest["name"]), longer, _end_session)
    relay = WineEngine(load_config())
    try:
        relay.prepare(app_id, held=True)
    except BaseException:
        if waiting:
            from .open import close_note
            close_note(waiting)
        raise
    if waiting:
        from .open import close_when_open
        close_when_open(waiting)
    grants = list(manifest.get("grants", []))
    executable = program_place(manifest)
    if not executable.startswith("/relay/") and executable.startswith("/") and not Path(executable).is_file():
        raise RelayError(f"{executable.rsplit('/', 1)[1]} is no longer where it was.", "file-changed")
    prefix = root / "prefix"
    set_up(prefix, grants)
    if manifest.get("dotnet") and not dotnet.installed(prefix) and dotnet.is_dotnet(_to_read(root, executable)):
        raise RelayError("This program needs .NET, which is missing on this computer.", "dotnet-missing")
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
    door = Door(app_id, str(manifest["name"]), str(manifest.get("icon", "")), network=bool(manifest.get("network", True)))
    has_door = door.start()

    # A program made for the command line gets a console window that stays
    # until the person has read it.
    program = '/usr/bin/wine "$@"'
    folder = _working_folder(root, executable)
    before = ordinary_user(executable)
    if before:
        executable = _in_windows(executable)
    if manifest.get("console") and _console_script(ours, executable, str(manifest["name"])):
        program = r"/usr/bin/wineconsole cmd.exe /c 'Z:\relay-run\console.cmd'"
    command = [
        "/bin/sh",
        "-c",
        SESSION.replace("PROGRAM", program),
        "luma-relay-session",
        folder,
        address,
        *before,
        executable,
        *split_arguments(str(manifest.get("arguments", ""))),
    ]
    held: list[int] = []
    argv, environment = sandbox_command(
        root,
        command,
        network=bool(manifest.get("network", True)),
        grants=grants,
        notification_socket="/relay-notify/notify.sock" if broker is not None else None,
        notification_socket_host=socket_path if broker is not None else None,
        notifications_enabled=notifications_enabled,
        ours=ours,
        held=held,
        links=door.socket if has_door else None,
    )
    watch = addresses.Watch(prefix, lambda: relay.note_addresses(app_id))
    started = time.monotonic()
    log = registry.state_root(app_id) / "last-start.log"
    try:
        with log.open("w", encoding="utf-8") as output:
            status = subprocess.run(argv, env=environment, check=False, pass_fds=held, stdout=output,
                                    stderr=subprocess.STDOUT).returncode
        # A program that ends by itself with an error in its first seconds did not open.
        _note(app_id, "start-failed" if status and time.monotonic() - started < 15 else "", status)
        return status
    finally:
        for descriptor in held:
            os.close(descriptor)
        door.close()
        watch.close()
        try:  # what Wine wrote at its end
            relay.note_addresses(app_id, ended=True)
        except (OSError, RelayError):
            pass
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
    parser.add_argument("address", nargs="?", default="")
    arguments = parser.parse_args(argv)
    try:
        if not WineEngine(load_config()).available:
            raise RelayError("Windows programs cannot run on this device.", "runtime-missing")
        return run(arguments.app_id, arguments.address)
    except RelayError as error:
        try:
            _note(arguments.app_id, error.code, 1)
        except (OSError, RelayError):
            pass
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
