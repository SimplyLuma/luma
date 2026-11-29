# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""luma-cast-dial: serve org.projectluma.Cast1.Backend.DIAL, or list and probe DIAL receivers with --list."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys

from luma_cast_backend import netprobe

from . import __version__, dial


def list_devices(seconds: int, probe: bool) -> int:
    """Discovery only: one JSON line per DIAL receiver. Reads descriptions (and the
    Luma app's status with --probe); never launches or stops apps."""
    seen = set()
    for sender, headers in netprobe.ssdp_search([dial.SSDP_TARGET], wait=max(1, seconds)):
        if sender in seen or headers.get("st", "").lower() != dial.SSDP_TARGET:
            continue
        seen.add(sender)
        try:
            receiver = dial.describe(sender, headers.get("location", ""), headers)
        except (dial.DialError, netprobe.ProbeError) as e:
            print(json.dumps({"address": sender, "error": str(e)}), flush=True)
            continue
        record = dict(dial.endpoint_info(receiver), id=receiver.endpoint_id, roku=receiver.is_roku,
                      app_url=receiver.app_url)
        if probe:
            record["probe"] = netprobe.timed(lambda: dial.probe(receiver))
        print(json.dumps(record), flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="luma-cast-dial", description=__doc__)
    parser.add_argument("--list", action="store_true", help="print DIAL receivers on this network as JSON lines, then exit")
    parser.add_argument("--probe", action="store_true", help="with --list: also run the capability probe")
    parser.add_argument("--seconds", type=int, default=3, help="with --list: how long to look")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args()

    if args.version:
        print(f"luma-cast-dial {__version__}")
        return 0
    if args.list:
        return list_devices(args.seconds, args.probe)

    logging.basicConfig(level=logging.DEBUG if os.environ.get("LUMA_CAST_DEBUG") == "1" else logging.INFO,
                        stream=sys.stderr, format="%(name)s: %(levelname)s: %(message)s")
    from gi.repository import GLib  # noqa: PLC0415 - --list runs without GObject

    from .backend import DialBackend  # noqa: PLC0415

    loop = GLib.MainLoop()
    backend = DialBackend(loop, idle_exit=os.environ.get("LUMA_CAST_DIAL_NO_IDLE_EXIT") != "1")
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (loop.quit(), False)[1])
    backend.run()
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
