# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""luma-cast-dlna: serve org.projectluma.Cast1.Backend.DLNA, or list renderers with --list."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

from . import __version__, upnp  # noqa: E402
from .backend import DlnaBackend, endpoint_info, run_async  # noqa: E402
from .ssdp import Browser  # noqa: E402


def list_renderers(seconds: int) -> int:
    """Discovery only: print each renderer once as a JSON line. Never connects or plays."""
    loop = GLib.MainLoop()
    seen: set[str] = set()

    def described(location, renderer, error):
        if error is not None or renderer is None or not renderer.is_renderer:
            return
        if renderer.endpoint_uuid in seen:
            return
        seen.add(renderer.endpoint_uuid)
        info = endpoint_info(renderer)
        info["id"] = f"dlna:{renderer.endpoint_uuid}"
        info["location"] = location
        info["formats"] = renderer.sink_protocols[:20]
        print(json.dumps(info), flush=True)

    def alive(uuid, location, _max_age, sender):
        if uuid in seen:
            return
        from urllib.parse import urlparse
        if (urlparse(location).hostname or "").lower() != sender.lower():
            return
        run_async(lambda: upnp.describe(location), lambda r, e: described(location, r, e))

    browser = Browser(alive, lambda _uuid: None)
    browser.start(active=True)
    GLib.timeout_add_seconds(max(1, seconds), loop.quit)
    loop.run()
    browser.stop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="luma-cast-dlna", description=__doc__)
    parser.add_argument("--list", action="store_true", help="print renderers on this network as JSON lines, then exit")
    parser.add_argument("--seconds", type=int, default=8, help="with --list: how long to look")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args()

    if args.version:
        print(f"luma-cast-dlna {__version__}")
        return 0

    debug = os.environ.get("LUMA_CAST_DEBUG") == "1"
    logging.basicConfig(level=logging.DEBUG if debug else logging.INFO, stream=sys.stderr,
                        format="%(name)s: %(levelname)s: %(message)s")
    Gst.init(None)

    if args.list:
        return list_renderers(args.seconds)

    loop = GLib.MainLoop()
    backend = DlnaBackend(loop, idle_exit=os.environ.get("LUMA_CAST_DLNA_NO_IDLE_EXIT") != "1")
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (loop.quit(), False)[1])
    backend.run()
    loop.run()
    for session in list(backend.sessions.values()):
        session.on_stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
