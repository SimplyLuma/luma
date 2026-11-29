# SPDX-License-Identifier: MPL-2.0
"""Run the YouTube lounge receiver (started by the youtube bridge).

Events for luma-beam-in go to stdout as lines "@beam {json}"; the bridge's
watch() turns them into Beam events and state.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path

from . import dial as dial_mod
from .lounge import Identity, Receiver, Screen, format_code
from .player import Mpv, mpv_argv

PREFIX = "@beam "
CODE_REFRESH = 300  # YouTube pairing codes last about five minutes


def log(msg: str) -> None:
    print(msg, flush=True)


def emit(kind: str, **fields) -> None:
    print(PREFIX + json.dumps({"kind": kind, **fields}, sort_keys=True), flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="luma-beam-youtube")
    ap.add_argument("--name", required=True)
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--mode", choices=("open", "code"), required=True)
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--dial-port", type=int, default=0)
    ap.add_argument("--format", default="")
    ap.add_argument("--mpv", default="/usr/bin/mpv")
    ap.add_argument("--mpv-arg", action="append", default=[])
    args = ap.parse_args(argv)

    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Linked phones keep permanent access to a screen, so a screen linked while
    # the room was open is never the one used once a code is required.
    identity = Identity(args.state / f"screen-{args.mode}.json")
    identity.save()
    stop = threading.Event()
    screen = Screen(args.name, identity, log=log)

    receiver: Receiver
    player = Mpv(mpv_argv(args.state / "mpv.sock", args.fullscreen, args.format, args.mpv_arg, args.mpv),
                 args.state / "mpv.sock", on_event=lambda kind: receiver.player_event(kind), log=log)
    receiver = Receiver(screen, player, emit)

    def shutdown(signum, _frame):
        stop.set()
        player.terminate()
        os._exit(0)

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, shutdown)

    player.start()

    # "Link with TV code": announce the code when the screen is first ready and
    # again whenever the last remote leaves; otherwise refresh it silently.
    # In open mode the code is only kept in state.
    announce = threading.Event()
    refresh = threading.Event()
    if args.mode == "code":
        announce.set()

    def last_remote_gone():
        if args.mode == "code":
            announce.set()
        refresh.set()

    receiver.on_last_remote_gone = last_remote_gone

    def codes():
        while not stop.is_set():
            refresh.wait(CODE_REFRESH)
            refresh.clear()
            try:
                code = format_code(screen.pairing_code())
            except Exception as err:  # noqa: BLE001 - network or protocol; retry later
                log(f"youtube: pairing code: {err}")
                refresh.clear()
                stop.wait(30)
                refresh.set()
                continue
            if announce.is_set():
                announce.clear()
                emit("code", code=code, label="YouTube")
            else:
                emit("code-refresh", code=code, label="YouTube")

    bound_once = threading.Event()

    def on_bound():
        if not bound_once.is_set():
            bound_once.set()
            threading.Thread(target=codes, daemon=True).start()
            refresh.set()
            if args.mode == "open":
                d = dial_mod.Dial(args.name, identity.dial_uuid, launch=register, port=args.dial_port, log=log)
                d.start()

    def register(code: str) -> bool:
        try:
            screen.register_pairing_code(code)
            return True
        except Exception as err:  # noqa: BLE001
            log(f"youtube: DIAL pairing failed: {err}")
            return False

    log(f"youtube: screen '{args.name}' ({'open LAN' if args.mode == 'open' else 'TV code only'})")
    screen.run(receiver.handle, stop, on_bound=on_bound)
    player.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
