# SPDX-License-Identifier: Apache-2.0
"""luma-nearby-hand: run and drive Hand/1 on the stand-in transport (protocol.md §8)."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import socket
import struct
import sys
import threading
import time
from pathlib import Path

from .hand import REACHES, Receiver, Sender, State, default_state_dir
from .transport import Identity, TlsTransport

GROUP, DPORT, PORT = "239.255.53.31", 53531, 53532


def announce_loop(state: State, ident: Identity, port: int, stop: threading.Event):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
    while not stop.wait(2):
        reach = state.reach
        if reach == "nobody":
            continue
        msg = {"luma-hand": 1, "port": port}
        if reach == "everyone":
            msg.update(id=ident.id, name=state.d["name"], kind=state.d["kind"])
        key = state.d.get("account_key")
        if key:
            msg["token"] = hmac.new(bytes.fromhex(key), str(int(time.time() // 900)).encode(),
                                    hashlib.sha256).hexdigest()[:32]
        try:
            sock.sendto(json.dumps(msg).encode(), (GROUP, DPORT))
        except OSError:
            pass


def listen_peers(seconds: float):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", DPORT))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, struct.pack("4sl", socket.inet_aton(GROUP),
                                                                             socket.INADDR_ANY))
    sock.settimeout(0.5)
    seen, end = {}, time.time() + seconds
    while time.time() < end:
        try:
            data, addr = sock.recvfrom(4096)
            msg = json.loads(data)
            if msg.get("luma-hand") == 1:
                seen[(addr[0], msg["port"])] = msg
        except (socket.timeout, ValueError):
            pass
    return seen


def tell_daemon(a) -> bool:
    """The running service keeps its own copy of the settings and would write it over ours: ask it instead."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception:  # noqa: BLE001 - no PyGObject or no session: there is no service either
        return False
    name = "org.projectluma.Nearby1.Hand"

    def call(iface, method, params):
        return bus.call_sync(name, "/org/projectluma/Nearby1", iface, method, params, None,
                             Gio.DBusCallFlags.NO_AUTO_START, 10000, None)
    try:
        call("org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (name,)))
    except GLib.Error:
        return False
    if a.value:
        call(name, "SetReach", GLib.Variant("(s)", (a.value,)))
    if a.ask_first:
        call(name, "SetAskFirst", GLib.Variant("(b)", (a.ask_first == "on",)))
    props = call("org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (name,))).unpack()[0]
    print(json.dumps({"reach": props["Reach"], "reverts_at": props["ReachRevertsAt"], "ask_first": props["AskFirst"],
                      "name": props["DeviceName"]}))
    return True


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["daemon"]:
        from .daemon import main as daemon_main
        return daemon_main(argv[1:])
    ap = argparse.ArgumentParser(prog="luma-nearby-hand")
    ap.add_argument("--state", type=Path, default=default_state_dir())
    ap.add_argument("--form-factor", default="computer", choices=["phone", "tablet", "computer", "tv"])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=PORT)
    s.add_argument("--answer", choices=["ask", "accept", "decline", "block"], default="ask")
    s.add_argument("--dest", type=Path)
    s.add_argument("--show-code", action="store_true")
    s.add_argument("--once", action="store_true", help="exit after one finished offer")
    t = sub.add_parser("send")
    t.add_argument("to", help="host[:port]")
    t.add_argument("paths", nargs="*")
    t.add_argument("--text", action="append", default=[])
    t.add_argument("--link", action="append", default=[])
    t.add_argument("--peer", help="expected peer id (pinned)")
    t.add_argument("--code")
    t.add_argument("--save", choices=["", "device", "contact"], default="")
    t.add_argument("--offer", help="re-send this offer id (resume)")
    r = sub.add_parser("reach")
    r.add_argument("value", nargs="?", choices=REACHES)
    r.add_argument("--ask-first", choices=["on", "off"])
    r.add_argument("--name")
    sub.add_parser("id")
    p = sub.add_parser("peers")
    p.add_argument("--wait", type=float, default=5)
    a = ap.parse_args(argv)

    if a.cmd == "reach" and a.state == default_state_dir() and (a.value or a.ask_first) and tell_daemon(a):
        return 0
    state = State(a.state, a.form_factor)
    ident = Identity(a.state)
    if a.cmd == "id":
        print(ident.id)
        return 0
    if a.cmd == "reach":
        if a.value:
            state.set_reach(a.value)
        if a.ask_first:
            state.d["ask_first"] = a.ask_first == "on"
        if a.name:
            state.d["name"] = a.name
        state.save()
        print(json.dumps({"reach": state.reach, "reverts_at": state.d["reverts_at"],
                          "ask_first": state.d["ask_first"], "name": state.d["name"]}))
        return 0
    if a.cmd == "peers":
        for (host, port), msg in listen_peers(a.wait).items():
            print(f"{host}:{port}\t{msg.get('name', '(private)')}\t{msg.get('id', msg.get('token', ''))}")
        return 0
    transport = TlsTransport(ident, getattr(a, "port", 0) if a.cmd == "serve" else 0)
    if a.cmd == "serve":
        done = threading.Event()

        def ask(offer, peer):
            if a.answer != "ask":
                return a.answer
            print(f"Offer from {peer['name']}{'' if peer['verified'] else ' (not verified)'}: "
                  f"{len(offer['items'])} items, {offer['total']} bytes. accept/decline/block? ", end="", flush=True)
            return (sys.stdin.readline().strip() or "decline")

        def notify(title, body):
            print(json.dumps({"event": "received", "title": title, "body": body}), flush=True)
            if a.once:
                done.set()

        recv = Receiver(state, transport, ask, notify=notify, dest=a.dest)
        transport.serve(recv.on_stream)
        if a.show_code:
            print(json.dumps({"code": recv.show_code()}), flush=True)
        print(json.dumps({"serving": transport.port, "id": ident.id, "reach": state.reach}), flush=True)
        stop = threading.Event()
        threading.Thread(target=announce_loop, args=(state, ident, transport.port, stop), daemon=True).start()
        try:
            done.wait() if a.once else threading.Event().wait()
        except KeyboardInterrupt:
            pass
        time.sleep(0.5)
        return 0
    host, _, port = a.to.partition(":")
    sender = Sender(state, transport)
    last = [0.0]

    def prog(done, total):
        if time.time() - last[0] > 1:
            last[0] = time.time()
            print(json.dumps({"progress": done, "total": total}), flush=True)

    try:
        res = sender.send((host, int(port or PORT)), a.peer, a.paths, a.text, a.link, offer_id=a.offer,
                          code=a.code, save=a.save, on_progress=prog)
    except (ConnectionError, OSError) as e:
        res = {"outcome": "unreachable", "reason": str(e) or type(e).__name__}
    print(json.dumps(res), flush=True)
    return 0 if res["outcome"] in ("sent", "paired") else 1


if __name__ == "__main__":
    sys.exit(main())
