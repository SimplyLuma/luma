# SPDX-License-Identifier: MPL-2.0
"""Media-server cast targets (Jellyfin) and the mpv player they drive.

These run as the bridge's child process: `python3 -m luma_beam_in.media.<name>`.
They print `beam-event <json>` lines on stdout; the bridge module's watch()
turns them into luma_beam_in.state events.
"""

import json
import sys


def event(kind: str, **fields) -> None:
    print("beam-event " + json.dumps(dict(fields, kind=kind), sort_keys=True), flush=True)


def log(message: str) -> None:
    print(message, file=sys.stdout, flush=True)
