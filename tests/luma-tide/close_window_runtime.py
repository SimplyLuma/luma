# SPDX-License-Identifier: Apache-2.0
"""Closing Tide's window while a song plays ends playback and the process.

The parent generates a 30 s test tone and starts the real TideApplication in
a child process with private XDG roots. The child scans a folder and plays the tone through the
production PlaybackController and GStreamerEngine (playbin3, with a clocked
fakesink in place of the audio device), closes the window the way the window
manager does, and reports the pipeline state. The parent asserts the audio
stopped at close, the pipeline reached NULL, the process exited and nothing
ran against the closed library.
"""
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time

import gi

gi.require_version('Gst', '1.0')
from gi.repository import Gst  # noqa: E402

TONE_SECONDS = 30
EXIT_SECONDS = 15


def write_tone(path: Path) -> None:
    pipeline = Gst.parse_launch(
        f'audiotestsrc wave=sine freq=440 num-buffers={TONE_SECONDS * 10} samplesperbuffer=4410 '
        f'! audio/x-raw,rate=44100,channels=1 ! audioconvert ! wavenc ! filesink location="{path}"')
    pipeline.set_state(Gst.State.PLAYING)
    message = pipeline.get_bus().timed_pop_filtered(
        30 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
    pipeline.set_state(Gst.State.NULL)
    assert message is not None and message.type == Gst.MessageType.EOS, 'test tone was not written'


def child(tone: Path) -> int:
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import GLib
    from luma_tide import application
    from luma_tide.model import MediaMetadata
    from luma_tide.playback import GStreamerEngine, PlaybackState

    engines = []
    failures = []
    original = sys.excepthook
    sys.excepthook = lambda kind, value, trace: (failures.append(repr(value)), original(kind, value, trace))

    def clocked_engine():
        engine = GStreamerEngine(audio_sink='fakesink')
        engine._audio_sink.set_property('sync', True)
        engines.append(engine)
        return engine

    application.GStreamerEngine = clocked_engine

    def report(event, **fields):
        print(json.dumps({'event': event, **fields}), flush=True)

    def pipeline_state(timeout=0):
        # A pending state change settles within the timeout; a pipeline left
        # playing answers at once.
        return phase['pipeline'].get_state(timeout)[1].value_nick

    # The production identity; the private session bus keeps it isolated.
    app = application.TideApplication()
    phase = {'queued': False, 'pipeline': None}

    def step():
        window = app.window
        if window is None or not window.get_mapped():
            return True
        if not phase['queued']:
            source = app.store.add_source('Test tone', 'local-folder', tone.parent, local=True)
            track, _copy = app.store.upsert_copy(source.id, MediaMetadata(
                uri=tone.as_uri(), content_digest='c' * 64, title='Test tone', artist='Tide',
                album='Close window', album_artist='Tide', track_number=1,
                duration_ns=TONE_SECONDS * Gst.SECOND, format='wav'))
            app.controller.replace_queue([track.id])
            phase['queued'] = True
            return True
        if app.controller.snapshot.state is not PlaybackState.PLAYING or engines[0].position() <= 0:
            return True
        # The engine lets go of its pipeline when it closes; this one must stop.
        phase['pipeline'] = engines[0]._pipeline
        report('playing', pid=os.getpid(), pipeline=pipeline_state(), position=engines[0].position())
        # A scan still running as the window closes ends while Tide shuts down.
        app.scan_source(app.store.sources()[0], force=True)
        # Gtk.Window.close() emits close-request, as the window manager's close does.
        window.close()
        report('closed', pipeline=pipeline_state(2 * Gst.SECOND), window_visible=window.get_visible())
        return False

    def give_up():
        report('timeout', queued=phase['queued'], state=app.controller.snapshot.state.value)
        app.quit()
        return False

    GLib.timeout_add(50, step)
    GLib.timeout_add_seconds(20, give_up)
    status = app.run([sys.argv[0]])
    # It is taken down on a thread of its own (GStreamerEngine._retire).
    deadline = time.monotonic() + 5
    while pipeline_state() != 'null' and time.monotonic() < deadline:
        time.sleep(0.01)
    report('exited', status=status, pipeline=pipeline_state(), failures=failures)
    return status


def parent() -> None:
    with tempfile.TemporaryDirectory(prefix='tide-close-window-') as temporary:
        root = Path(temporary)
        env = dict(os.environ)
        for kind in ('CONFIG', 'DATA', 'CACHE', 'STATE'):
            (root / kind.lower()).mkdir()
            env[f'XDG_{kind}_HOME'] = str(root / kind.lower())
        env.setdefault('GSETTINGS_BACKEND', 'memory')
        music = root / 'Music'
        music.mkdir()
        (root / 'config' / 'user-dirs.dirs').write_text(f'XDG_MUSIC_DIR="{music}"\n')
        tones = root / 'tones'
        tones.mkdir()
        tone = tones / 'tone.wav'
        write_tone(tone)

        process = subprocess.Popen([sys.executable, __file__, '--child', str(tone)], env=env,
                                   stdout=subprocess.PIPE, text=True)
        events = {}
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        deadline = time.monotonic() + 30
        try:
            while 'closed' not in events and 'timeout' not in events:
                remaining = deadline - time.monotonic()
                assert remaining > 0 and selector.select(remaining), f'no close reported: {events}'
                line = process.stdout.readline()
                assert line, f'child ended early: {events}'
                if line.startswith('{'):
                    event = json.loads(line)
                    events[event['event']] = event
            assert 'timeout' not in events, f'Tide never played the test tone: {events}'
            assert events['playing']['pipeline'] == 'playing', events
            closed = events['closed']
            assert closed['pipeline'] in ('paused', 'ready', 'null'), (
                f'audio kept playing after the window closed: {closed}')
            try:
                status = process.wait(EXIT_SECONDS)
            except subprocess.TimeoutExpired:
                raise AssertionError(
                    f'Tide process {events["playing"]["pid"]} kept running {EXIT_SECONDS}s '
                    f'after its window closed: {closed}') from None
            for line in process.stdout:
                if line.startswith('{'):
                    event = json.loads(line)
                    events[event['event']] = event
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        assert status == 0, f'Tide exited with {status}'
        assert events.get('exited', {}).get('pipeline') == 'null', f'pipeline not released: {events}'
        assert not events['exited']['failures'], f'callbacks failed at close: {events}'
        print(f"PASS closing the window stopped playback (pipeline {closed['pipeline']}) "
              f"and Tide exited with the pipeline at NULL")


if __name__ == '__main__':
    Gst.init(None)
    if len(sys.argv) == 3 and sys.argv[1] == '--child':
        sys.exit(child(Path(sys.argv[2])))
    parent()
