# SPDX-License-Identifier: Apache-2.0
"""Whether a running Android is in use, read without waking it more than once.

The broker stops an unused Android after a while (stop_after_idle_minutes).
Android counts as used while any of its windows is open on the desktop or
any of its processes is playing sound.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess

LOGGER = logging.getLogger(__name__)
ANDROID_AUDIO_CLIENT = "Waydroid"
PROBE_SECONDS = 15


def _output(command: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=PROBE_SECONDS,
            env=dict(os.environ, LC_ALL="C"),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout if completed.returncode == 0 else None


def android_windows_open(run=_output) -> bool:
    """Android's composer publishes how many host windows it has open.

    Unknown counts as open: an unreadable count never stops Android.
    """
    value = run(["waydroid", "prop", "get", "waydroid.open_windows"])
    try:
        return int((value or "").strip().splitlines()[-1]) > 0
    except (ValueError, IndexError):
        return True


def android_sound_playing(run=_output) -> bool:
    """An uncorked playback stream from Android's audio HAL.

    Waydroid's HAL is the one PulseAudio client of every Android app; it
    names itself "Waydroid" and closes its stream a few seconds after the
    sound ends. Its process ID is the container's own and the sound server
    sees only itself as the peer, so the name is the identity. A host app
    using the same name can only keep Android running. Unknown counts as
    playing.
    """
    if not shutil.which("pactl"):
        return False
    value = run(["pactl", "--format=json", "list", "sink-inputs"])
    if value is None:
        return True
    try:
        streams = json.loads(value or "[]")
    except ValueError:
        return True
    return any(
        isinstance(stream, dict)
        and not stream.get("corked")
        and (stream.get("properties") or {}).get("application.name") == ANDROID_AUDIO_CLIENT
        for stream in (streams if isinstance(streams, list) else [])
    )


def android_in_use() -> bool:
    try:
        return android_windows_open() or android_sound_playing()
    except Exception:  # never stop Android on an unexpected probe failure
        LOGGER.exception("Android use could not be determined")
        return True
