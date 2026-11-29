# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Project Luma contributors
"""luma-cast-roku: serve org.projectluma.Cast1.Backend.Roku, or list and probe Rokus with --list."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys

from luma_cast_backend import netprobe

from . import __version__, ecp


def list_devices(seconds: int, probe: bool) -> int:
    """Discovery only: one JSON line per Roku. Reads device-info (and /query/apps with
    --probe); never launches or sends keys."""
    seen = set()
    for sender, headers in netprobe.ssdp_search([ecp.SSDP_TARGET], wait=max(1, seconds)):
        if sender in seen or headers.get("st", "").lower() != ecp.SSDP_TARGET:
            continue
        seen.add(sender)
        try:
            info = ecp.device_info(sender)
        except (ecp.EcpError, netprobe.ProbeError) as e:
            print(json.dumps({"address": sender, "error": str(e)}), flush=True)
            continue
        record = dict(ecp.endpoint_info(info), id=info.endpoint_id, ecp_mode=info.ecp_mode)
        if probe:
            record["probe"] = netprobe.timed(lambda: ecp.probe(sender))
        print(json.dumps(record), flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="luma-cast-roku", description=__doc__)
    parser.add_argument("--list", action="store_true", help="print Rokus on this network as JSON lines, then exit")
    parser.add_argument("--probe", action="store_true", help="with --list: also run the capability probe")
    parser.add_argument("--seconds", type=int, default=3, help="with --list: how long to look")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args()

    if args.version:
        print(f"luma-cast-roku {__version__}")
        return 0
    if args.list:
        return list_devices(args.seconds, args.probe)

    logging.basicConfig(level=logging.DEBUG if os.environ.get("LUMA_CAST_DEBUG") == "1" else logging.INFO,
                        stream=sys.stderr, format="%(name)s: %(levelname)s: %(message)s")
    from gi.repository import GLib  # noqa: PLC0415 - --list runs without GObject

    from .backend import RokuBackend  # noqa: PLC0415

    loop = GLib.MainLoop()
    backend = RokuBackend(loop, idle_exit=os.environ.get("LUMA_CAST_ROKU_NO_IDLE_EXIT") != "1")
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (loop.quit(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (loop.quit(), False)[1])
    backend.run()
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
