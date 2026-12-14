#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Real-GStreamer proof that a hard load never hangs on a gapless hand-off.

playbin3 emits 'about-to-finish' on a streaming thread once a source has
been read to the end, which for a song streamed from a fast server is a
second or so after it starts. Tide sets the next URI from that signal. A
load() (pick another song, Next) takes the pipeline to NULL on the main
thread at the same moment; before the guard in GStreamerEngine the two
waited on each other and Tide's main loop hung for good (seen on a Pi 5 TV).

The fixtures are served over HTTP, as a server's songs are (souphttpsrc,
whose download ends early). Each round loads one of two fixtures while the
other is offered as the next track, then loads again after a random delay inside the window in
which about-to-finish fires. A watchdog fails the run if any load() takes
longer than WATCHDOG seconds, with every thread's stack on stderr.
"""
import faulthandler
import functools
import http.server
import os
import random
import sys
import tempfile
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst

Gst.init(None)

from gapless_fixtures import SAMPLES_PER_BUFFER, encode_fixture  # noqa: E402
from luma_tide.playback import GStreamerEngine  # noqa: E402

ROUNDS = int(os.environ.get("TIDE_HANDOFF_ROUNDS", "300"))
WATCHDOG = 10.0


def main() -> int:
    random.seed(7)
    root = Path(tempfile.mkdtemp(prefix="tide-handoff-"))
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *_args: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.handle_error = lambda *_args: None  # a load drops its previous request
    threading.Thread(target=server.serve_forever, daemon=True).start()
    uris = []
    for index, freq in enumerate((440, 660)):
        path = root / f"t{index}.flac"
        encode_fixture(path, freq=freq, samples=SAMPLES_PER_BUFFER * 200, rate=44100, suffix="flac")
        uris.append(f"http://127.0.0.1:{server.server_port}/{path.name}")

    engine = GStreamerEngine(audio_sink="fakesink")
    engine._audio_sink.set_property("sync", False)
    handoffs = [0]
    current = [0]

    def next_uri():
        handoffs[0] += 1
        return uris[1 - current[0]]

    engine.set_next_track_provider(next_uri)
    engine.set_event_handler(lambda *_args: None)

    started = [None]

    def watchdog():
        while True:
            time.sleep(0.5)
            began = started[0]
            if began is not None and time.monotonic() - began > WATCHDOG:
                print(f"FAIL load() hung for more than {WATCHDOG:.0f} s", file=sys.stderr, flush=True)
                faulthandler.dump_traceback(all_threads=True)
                os._exit(1)

    threading.Thread(target=watchdog, daemon=True).start()
    context = GLib.MainContext.default()
    for round_ in range(ROUNDS):
        current[0] = round_ % 2
        started[0] = time.monotonic()
        engine.load(uris[current[0]], play=True)
        started[0] = None
        end = time.monotonic() + random.uniform(0.0, 0.08)
        while time.monotonic() < end:
            context.iteration(False)
            time.sleep(0.002)
    started[0] = time.monotonic()
    engine.close()
    started[0] = None
    server.shutdown()
    print(f"PASS {ROUNDS} loads against {handoffs[0]} about-to-finish hand-offs, none hung")
    return 0


if __name__ == "__main__":
    sys.exit(main())
