# SPDX-License-Identifier: Apache-2.0
"""Voice recordings in a note.

A recording is the file attachment older Notes already shows as a file card
(notes_files: content-addressed, private, local), with three more fields:

    {"style": "file", "src": "<sha256>.ogg", "name": "Recording 7 Dec 14.02.ogg", "size": n,
     "kind": "recording", "seconds": 12.4, "peaks": "<base64, up to 64 levels 0-255>"}

This version shows it as a LumaUI VoiceClip that plays in place; an older one
shows the card and opens the file. Recording uses the same route as Voice Memos
(audio_backend: the microphone through PipeWire/Pulse, Opus in Ogg).
"""
from __future__ import annotations

import base64
from datetime import datetime
import math
import os
from pathlib import Path
from threading import Thread
from typing import Callable

PEAK_BINS = 64
KIND = "recording"


def pack_peaks(peaks) -> str:
    """Levels 0..1 as one byte each, reduced to at most PEAK_BINS."""
    values = [min(1.0, max(0.0, float(v))) for v in peaks if isinstance(v, (int, float)) and math.isfinite(v)]
    if len(values) > PEAK_BINS:
        step = len(values) / PEAK_BINS
        values = [max(values[int(k * step):max(int(k * step) + 1, int((k + 1) * step))]) for k in range(PEAK_BINS)]
    return base64.b64encode(bytes(int(round(v * 255)) for v in values)).decode("ascii")


def unpack_peaks(text) -> tuple[float, ...] | None:
    if not isinstance(text, str) or len(text) > 4 * PEAK_BINS:
        return None
    try:
        data = base64.b64decode(text.encode("ascii"), validate=True)
    except (ValueError, UnicodeError):
        return None
    return tuple(b / 255 for b in data[:PEAK_BINS]) or None


def recording_fields(metadata) -> tuple[float, tuple[float, ...] | None] | None:
    """(seconds, peaks) for a recording's file metadata; None for any other file."""
    if not isinstance(metadata, dict) or metadata.get("kind") != KIND:
        return None
    seconds = metadata.get("seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
        seconds = 0.0
    return max(0.0, float(seconds)), unpack_peaks(metadata.get("peaks"))


def recording_name(when: datetime | None = None) -> str:
    when = when or datetime.now()
    return f"Recording {when.day} {when:%b %H.%M}.ogg"


def keep_recording(path: Path, peaks, seconds: float, *, when: datetime | None = None,
                   directory: Path | None = None) -> dict:
    """Copy a finished recording into Notes' files and return its file metadata (a `file` run without
    start/end). The recorder's own file and sidecar are removed."""
    from .notes_files import store_file, validate_file
    metadata = store_file(path, directory)
    metadata.update(name=recording_name(when), kind=KIND, seconds=round(float(seconds), 2),
                    peaks=pack_peaks(peaks))
    validate_file(metadata)
    from .memo_library import sidecar
    for leftover in (path, sidecar(path)):
        try:
            leftover.unlink()
        except OSError:
            pass
    return metadata


def recordings_scratch() -> Path:
    """Where a recording is written before it is kept: private, inside Notes' data."""
    from .notes_backend import notes_data_directory
    folder = notes_data_directory() / "recording"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


class NoteRecorder:
    """One recording in progress. `start()` raises RuntimeError with a sentence a person can read;
    `finish(done)` stops on a worker thread and calls done(metadata, error) on the main loop."""

    def __init__(self, source: str | None = None, on_error: Callable[[str], None] | None = None) -> None:
        self.source = source or os.environ.get("NOTES_RECORD_SOURCE") or "pulsesrc"
        self.on_error = on_error
        self.session = None
        self.level = 0.0

    def start(self) -> None:
        from . import audio_backend as audio
        if self.source == "pulsesrc":
            capability = audio.inspect_recording_capability()
            if not capability.available:
                raise RuntimeError(capability.reason)
        self.session = audio.start_recording(recordings_scratch(), source=self.source,
                                             on_level=self._level, on_error=self.on_error)

    def _level(self, value: float) -> None:
        self.level = value

    def cancel(self) -> None:
        session, self.session = self.session, None
        if session is None:
            return
        session._dispose()
        try:
            session.partial.unlink()
        except OSError:
            pass

    def finish(self, done: Callable[[dict | None, str | None], None]) -> None:
        from gi.repository import GLib
        from . import audio_backend as audio
        session, self.session = self.session, None
        if session is None:
            done(None, "Nothing is being recorded.")
            return

        def work() -> None:
            try:
                path = session.stop()
                try:
                    peaks, seconds = audio.decode_peaks(path)
                except RuntimeError:
                    peaks, seconds = (), 0.0
                metadata, error = keep_recording(path, peaks, seconds), None
            except (OSError, RuntimeError, ValueError) as failure:
                metadata, error = None, str(failure)
            GLib.idle_add(lambda: done(metadata, error) and False)
        Thread(target=work, daemon=True).start()


def recording_clip(metadata: dict, path: Path | None, on_problem: Callable[[str], None]):
    """The recording as it sits in the note: a LumaUI VoiceClip (its peaks, play key, time) that plays
    the attachment in place. `path` None or missing: the clip shows, and playing says why it cannot."""
    from gi.repository import GLib, Gtk
    from luma_appkit import VoiceClip
    seconds, peaks = recording_fields(metadata) or (0.0, None)
    state = {"session": None, "timer": 0}
    box = Gtk.Box(halign=Gtk.Align.START, width_request=300)
    box.add_css_class("notes-recording")

    def stop_timer() -> None:
        if state["timer"]:
            GLib.source_remove(state["timer"])
            state["timer"] = 0

    def tick() -> bool:
        session = state["session"]
        if session is None or not session.playing:
            state["timer"] = 0
            return GLib.SOURCE_REMOVE
        clip.set_position(session.position)
        return GLib.SOURCE_CONTINUE

    def ended() -> None:
        stop_timer()
        clip.set_playing(False)
        clip.set_position(0)

    def failed(message: str) -> None:
        ended()
        on_problem(message)

    def toggle(playing: bool) -> None:
        if path is None or not Path(path).is_file():
            clip.set_playing(False)
            on_problem("This recording is not on this device yet.")
            return
        from . import audio_backend as audio
        try:
            if state["session"] is None:
                state["session"] = audio.PlaybackSession(Path(path), on_error=failed, on_end=ended,
                                                          sink=os.environ.get("NOTES_PLAYBACK_SINK"))
            if playing:
                state["session"].play()
                if not state["timer"]:
                    state["timer"] = GLib.timeout_add(100, tick)
            else:
                state["session"].pause()
                stop_timer()
        except RuntimeError as error:
            failed(str(error))

    def seek(position: float) -> None:
        if state["session"] is not None:
            state["session"].seek(position)

    def release(*_args) -> None:
        stop_timer()
        session, state["session"] = state["session"], None
        if session is not None:
            session.stop()

    clip = VoiceClip(seconds, peaks=peaks or (), label="Recording", time_mode="remaining",
                     on_toggle=toggle, on_seek=seek)
    clip.set_hexpand(True)
    box.append(clip)
    box.update_property([Gtk.AccessibleProperty.LABEL], [str(metadata.get("name") or "Recording")])
    box.connect("unrealize", release)
    box.clip = clip
    return box
