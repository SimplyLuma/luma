# SPDX-License-Identifier: MPL-2.0
"""luma-beam-web: serve a Beam browser-receiver room from this sender.

Status goes to stdout as JSON lines (one object per line) for the Beam service
and the Shell: {"event": "room", "url", "code", ...}, "code-changed",
"receiver-waiting", "receiver-joined", "receiver-left", "input", "error".
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_PORT = 47800


def web_root() -> Path:
    for candidate in (os.environ.get("LUMA_BEAM_WEB_ROOT"), Path(__file__).resolve().parent.parent / "web",
                      "/usr/share/luma-beam-web/web"):
        if candidate and (Path(candidate) / "index.html").is_file():
            return Path(candidate)
    raise SystemExit("luma-beam-web: receiver page not found")


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="luma-beam-web")
    sub = p.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="serve one browser-receiver room")
    serve.add_argument("--source", default="probe", help="probe | test | pipewire:FD:NODE | rtp:VPORT[:APORT]")
    serve.add_argument("--encoder", help="force one encoder element (vah264lpenc, openh264enc, vp8enc, ...)")
    serve.add_argument("--size", default="1280x720")
    serve.add_argument("--fps", type=int, default=30)
    serve.add_argument("--kbps", type=int, default=6000)
    serve.add_argument("--port", type=int, default=DEFAULT_PORT, help="0 picks a free port")
    serve.add_argument("--address", default="0.0.0.0")
    serve.add_argument("--host", help="host name or address to put in the join URL")
    serve.add_argument("--name", default=os.uname().nodename)
    serve.add_argument("--digits", type=int, default=6)
    serve.add_argument("--code", help="fixed room code (tests, room mode)")
    serve.add_argument("--allow-input", action="store_true")
    serve.add_argument("--approve", choices=("ask", "auto"), default="ask",
                       help="ask: wait for 'approve ID' or 'decline ID' on stdin; auto: admit every receiver that proves the code")
    serve.add_argument("--allow-origin", action="append", default=[], help="extra Origin allowed on the WebSocket")
    serve.add_argument("--no-advertise", action="store_true", help="do not publish _luma-beam-web._tcp over DNS-SD")
    serve.add_argument("--hls", action="store_true",
                       help="also serve HLS (H.264/AAC, 1 s segments) behind a token, for receivers without WebRTC")
    serve.add_argument("--qr", action="store_true", help="print the join QR code to stderr (needs qrencode)")
    return p


def serve(args) -> int:
    from gi.repository import GLib

    from . import gateway, server, session

    gateway.init()
    loop = GLib.MainLoop()
    pending: dict[str, tuple] = {}

    room = session.Room(digits=args.digits, sender_name=args.name, allow_input=args.allow_input,
                        on_code_changed=lambda code: emit({"event": "code-changed", "code": code}))
    if args.code:
        if not (args.code.isdigit() and len(args.code) == args.digits):
            raise SystemExit(f"luma-beam-web: --code must be {args.digits} digits")
        room.code = args.code

    def forward_input(receiver, text):
        def out(event):
            emit({"event": "input", "receiver": receiver.peer.peer_id, **event})
        handler = channels.get(receiver.peer.peer_id)
        if handler is None:
            from .inputs import InputChannel
            handler = channels[receiver.peer.peer_id] = InputChannel(out, receiver.send_string, room.allow_input)
        handler.receive(text)

    channels: dict = {}
    width, height = (int(v) for v in args.size.lower().split("x"))
    hls_dir = None
    if args.hls:
        hls_dir = Path(tempfile.mkdtemp(prefix="luma-beam-web-hls-", dir=os.environ.get("XDG_RUNTIME_DIR")))
    gw = gateway.Gateway(args.source, args.encoder, width, height, args.fps, args.kbps, on_input=forward_input,
                         on_error=lambda message: emit({"event": "error", "message": message}),
                         hls_dir=str(hls_dir) if hls_dir else None)

    def approve(peer, done):
        if args.approve == "auto":
            done(True)
            return
        pending[peer.peer_id] = (peer, done)
        emit({"event": "receiver-waiting", "receiver": peer.peer_id, "name": peer.name})

    web = server.WebServer(room, web_root(), port=args.port, gateway=gw, approve=approve,
                           allowed_origins=tuple(args.allow_origin), log=lambda line: emit(json.loads(line)))
    web.listen(args.address)
    gw.start()
    url = web.url(args.host)
    room_event = {"event": "room", "url": url, "join": f"{url}#{room.code}", "code": room.code, "port": web.port,
                  "encoder": gw.encoder, "encoding": gw.encoding, "source": args.source}
    if hls_dir:
        token = secrets.token_urlsafe(24)
        room_event["hls"] = url.rstrip("/") + web.enable_hls(hls_dir, token)
        room_event["remote"] = url.rstrip("/") + f"/beam/remote/{token}"
        web.on_remote = lambda event: room.allow_input and emit({"event": "input", "receiver": "hls", **event})
    emit(room_event)

    if args.qr and shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ANSIUTF8", f"{url}#{room.code}"], stdout=sys.stderr, check=False)

    avahi = None
    if not args.no_advertise and shutil.which("avahi-publish-service"):
        avahi = subprocess.Popen(["avahi-publish-service", args.name, "_luma-beam-web._tcp", str(web.port), "v=1"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def on_stdin(channel, _condition):
        line = channel.readline()
        if not line:
            return False
        words = line.split()
        if len(words) == 2 and words[0] in ("approve", "decline") and words[1] in pending:
            _peer, done = pending.pop(words[1])
            done(words[0] == "approve")
        elif words == ["rotate"]:
            room.rotate()
        elif words[:1] == ["allow-input"] and len(words) == 2:
            room.allow_input = words[1] == "on"
            for handler in channels.values():
                handler.allowed = room.allow_input
            for peer, _conn in web.peers.values():
                if peer.state == "approved":
                    peer.send_input_allowed(room.allow_input)
        elif words == ["quit"]:
            loop.quit()
        return True

    stdin = GLib.IOChannel.unix_new(sys.stdin.fileno())
    GLib.io_add_watch(stdin, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, on_stdin)
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: (loop.quit(), False)[1])
    try:
        loop.run()
    finally:
        for peer, _conn in list(web.peers.values()):
            peer.close("sender stopped")
        gw.stop()
        if avahi:
            avahi.terminate()
        if hls_dir:
            shutil.rmtree(hls_dir, ignore_errors=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "serve":
        return serve(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
