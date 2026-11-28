# SPDX-License-Identifier: MPL-2.0
"""The display-restore guard: puts the displays back if luma-cast dies.

The service starts one guard per changed display configuration and keeps the
write end of a pipe. The guard blocks on the read end. When it reads
"disarm", the service restored the displays itself and the guard exits. When
it reads end-of-file instead, the service is gone (crash, SIGKILL, OOM), so
the guard applies the snapshot in $XDG_RUNTIME_DIR/luma-cast/display-restore.json
and removes it. SIGTERM (the unit stopping) restores too.

The same restore runs from `luma-cast-service --restore-displays` (the unit's
ExecStopPost) and at service start, so a lost guard is covered as well.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time

from .state import runtime_dir

RESTORE_FILE = "display-restore.json"
AUDIO_FILE = "audio-restore.json"


def restore_path():
    return runtime_dir() / RESTORE_FILE


def log(message: str, priority: int = 5) -> None:
    try:
        from systemd import journal
        journal.send(message, SYSLOG_IDENTIFIER="luma-cast", PRIORITY=priority)
    except ImportError:
        print(f"<{priority}>luma-cast: {message}", file=sys.stderr, flush=True)


def restore_now(reason: str) -> bool:
    """Restore displays and the default sound output from runtime files, if present."""
    restored = False
    path = restore_path()
    if path.exists():
        try:
            snap = json.loads(path.read_text())
        except ValueError:
            path.unlink(missing_ok=True)
            snap = None
        if snap:
            from .displays import DisplayConfig
            # Give Mutter a moment to drop the virtual monitor of a dead capture session.
            for attempt in range(20):
                try:
                    config = DisplayConfig()
                    state = config.state()
                    from .displays import excluded_present
                    if excluded_present(snap, state) and attempt < 15:
                        time.sleep(0.1)
                        continue
                    restored = config.restore(snap)
                    log(f"Restored the display configuration ({reason})" if restored
                        else f"Display configuration already matches or monitors changed ({reason})")
                    path.unlink(missing_ok=True)
                    break
                except Exception as error:  # the compositor may be restarting
                    if attempt == 19:
                        log(f"Could not restore the display configuration ({reason}): {error}", 3)
                    time.sleep(0.25)
    audio = runtime_dir() / AUDIO_FILE
    if audio.exists():
        try:
            from .audio import restore_default_sink
            restore_default_sink(json.loads(audio.read_text()))
            log(f"Restored the default sound output ({reason})")
        except Exception as error:
            log(f"Could not restore the default sound output ({reason}): {error}", 3)
        audio.unlink(missing_ok=True)
    return restored


def main(argv: list[str] | None = None) -> int:
    stream = sys.stdin.buffer
    terminated = []

    def on_term(signum, _frame):
        terminated.append(signum)
        restore_now("service stopped")
        os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        os.setpgid(0, 0)  # a Ctrl+C or a process-group kill of the service must not reach the guard
    except OSError:
        pass
    while True:
        line = stream.readline()
        if not line:
            restore_now("service exited")
            return 0
        if line.strip() == b"disarm":
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
