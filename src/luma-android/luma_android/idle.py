# SPDX-License-Identifier: Apache-2.0
"""Whether a running Android is in use.

The broker stops an unused Android after a while (stop_after_idle_minutes).
Android counts as used while any of its windows is open on the desktop, while
it makes sound, and while an app the person installed runs a foreground
service or a media session is playing. Plain notifications do not count: a
stopped Android starts again when an app is opened.

Windows and sound are read once a minute, from the host, without touching
Android. Background work is asked from Android only when the limit is
reached, so a long idle period costs one query.
"""
from __future__ import annotations

import array
import json
import logging
import os
import re
import select
import shutil
import subprocess
import sys
import time

LOGGER = logging.getLogger(__name__)
ANDROID_AUDIO_CLIENT = "Waydroid"
PROBE_SECONDS = 15
# Sound is sampled from the stream itself at a low rate. AudioFlinger can
# keep its output open, writing digital silence, long after the last player
# stopped; anything above about -66 dBFS is sound someone can hear.
SAMPLE_RATE = 8000
SAMPLE_SECONDS = 1.0
AUDIBLE_PEAK = 16
PACKAGE_HELPER = "/usr/libexec/luma-waydroid-package-session"
PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")


def _output(command: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=PROBE_SECONDS,
            env=dict(os.environ, LC_ALL="C"),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout if completed.returncode == 0 else None


def _record(command: list[str], size: int, seconds: float) -> bytes | None:
    """Read up to size bytes of a recorder's output for at most seconds."""
    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(os.environ, LC_ALL="C"),
        )
    except OSError:
        return None
    data = bytearray()
    deadline = time.monotonic() + seconds + 2
    try:
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                break
            chunk = os.read(process.stdout.fileno(), size - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        process.kill()
        process.wait()
        process.stdout.close()
    return bytes(data) if data else None


def stream_peak(index: int, record=_record) -> int | None:
    """Loudest sample of one playback stream over SAMPLE_SECONDS, or None."""
    frames = int(SAMPLE_RATE * SAMPLE_SECONDS)
    data = record([
        "parec", f"--monitor-stream={index}", "--raw", "--format=s16le",
        "--channels=1", f"--rate={SAMPLE_RATE}", "--latency-msec=100",
        "--client-name=Luma Android idle check",
    ], frames * 2, SAMPLE_SECONDS)
    if not data or len(data) < 2:
        return None
    samples = array.array("h")
    samples.frombytes(data[: len(data) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    return max(abs(value) for value in samples)


def android_windows_open(run=_output) -> bool:
    """Android's composer publishes how many host windows it has open.

    Unknown counts as open: an unreadable count never stops Android.
    """
    value = run(["waydroid", "prop", "get", "waydroid.open_windows"])
    try:
        return int((value or "").strip().splitlines()[-1]) > 0
    except (ValueError, IndexError):
        return True


def android_streams(run=_output) -> list[int] | None:
    """Uncorked playback streams from Android's audio HAL, None if unknown.

    Waydroid's HAL is the one PulseAudio client of every Android app; it
    names itself "Waydroid". Its process ID is the container's own and the
    sound server sees only itself as the peer, so the name is the identity.
    A host app using the same name can only keep Android running.
    """
    value = run(["pactl", "--format=json", "list", "sink-inputs"])
    if value is None:
        return None
    try:
        streams = json.loads(value or "[]")
    except ValueError:
        return None
    found = []
    for stream in streams if isinstance(streams, list) else []:
        if (isinstance(stream, dict) and not stream.get("corked")
                and (stream.get("properties") or {}).get("application.name") == ANDROID_AUDIO_CLIENT):
            if not isinstance(stream.get("index"), int):
                return None
            found.append(stream["index"])
    return found


def android_sound_playing(run=_output, peak=stream_peak) -> bool:
    """Android is making sound someone can hear.

    An open stream alone is not enough: AudioFlinger may keep one open and
    silent with no player. The level decides; unknown counts as playing.
    """
    if not shutil.which("pactl"):
        return False
    streams = android_streams(run)
    if streams is None:
        return True
    if streams and not shutil.which("parec"):
        return True
    for index in streams:
        level = peak(index)
        if level is None or level >= AUDIBLE_PEAK:
            return True
    return False


def android_in_use() -> bool:
    """A window is open or Android is audible: checked every minute."""
    try:
        return android_windows_open() or android_sound_playing()
    except Exception:  # never stop Android on an unexpected probe failure
        LOGGER.exception("Android use could not be determined")
        return True


def _helper_output(arguments: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            ["/usr/bin/pkexec", PACKAGE_HELPER, *arguments], check=False,
            capture_output=True, text=True, timeout=60, env=dict(os.environ, LC_ALL="C"),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout if completed.returncode == 0 else None


def background_use(installed: set[str], run=_helper_output) -> list[str] | None:
    """What keeps Android in use with no window and no sound, None if unknown.

    A foreground service counts for apps the person installed: Android shows
    it as an ongoing notification and the app expects to keep running
    (navigation, a download, a messenger's connection). The image's own
    services never hold Android. A playing media session counts for every
    app: casting or buffering is playback without sound here.
    """
    value = run(["background-use"])
    if value is None:
        return None
    try:
        report = json.loads(value)
        services = report["foreground_services"]
        media = report["playing_media"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(services, list) or not isinstance(media, list):
        return None
    keeping = {
        package for package in services
        if isinstance(package, str) and package in installed
    } | {
        package for package in media
        if isinstance(package, str) and PACKAGE.fullmatch(package)
    }
    return sorted(keeping)
