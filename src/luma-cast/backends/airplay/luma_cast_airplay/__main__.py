# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""Process entry point for luma-cast-airplay.

Run standalone for diagnostics:

    python3 -m luma_cast_airplay --discover        # list receivers, then exit
    python3 -m luma_cast_airplay --serve           # run as the backend service

As the backend service it implements ``org.projectluma.Cast1.Backend``
(docs/architecture/luma-cast-backends.md) on the session bus. Codes a receiver
shows reach the person through luma-cast (``AuthRequested`` → the session's
``CodeRequested``); this process never opens a UI and never captures.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys


def _discover(timeout: float) -> int:
    from .backend import AirPlayBackend

    backend = AirPlayBackend()
    found = []
    backend.on_device_found = found.append
    backend.start_discovery()
    try:
        import time

        time.sleep(timeout)
    finally:
        backend.stop_discovery()
    for r in found:
        c = r.caps
        print(
            f"{r.name}  [{r.model}]  {r.host}:{r.port}  "
            f"screen={c.supports_screen} hevc={c.supports_hevc_mirror} "
            f"audio={c.supports_audio} hls={c.supports_hls_video} "
            f"pairing={c.pairing} present-via-playurl={c.can_present_via_playurl}"
        )
    print(f"\n{len(found)} AirPlay receiver(s).")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="luma-cast-airplay")
    parser.add_argument("--discover", action="store_true", help="list receivers and exit")
    parser.add_argument("--serve", action="store_true", help="run as backend service")
    parser.add_argument("--timeout", type=float, default=4.0)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.discover:
        return _discover(args.timeout)
    if args.serve:
        from .dbus_service import run_service

        return run_service()
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
