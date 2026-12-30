#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""One account with two devices for vms.sh, with the real luma-connect-syncd and the Hub of its tests.
hub: the Hub, on the pc. door: the surface's way to it (a registration may only name this machine without TLS).
first, second WORDS: sign in and make the account, join it with its recovery key."""
import json, os, socket, subprocess, sys, threading, time, urllib.request
from pathlib import Path

PORT, URL, OUT = 8099, "http://127.0.0.1:8099", Path.home() / ".rig"
OUT.mkdir(exist_ok=True)
sys.path[:0] = ["/var/w/sync-tests"]


def away(run):
    if os.fork(): return
    os.setsid(); (OUT / f"{sys.argv[1]}.pid").write_text(str(os.getpid())); f = os.open(str(OUT / f"{sys.argv[1]}.log"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    [os.dup2(f, n) for n in (1, 2)]; os.dup2(os.open("/dev/null", os.O_RDONLY), 0)
    run()


def hub():
    import fake_hub
    from http.server import ThreadingHTTPServer
    h = fake_hub.FakeHub()
    fake_hub.serve(h, PORT)
    pump("10.77.0.1", 8098, "127.0.0.1", PORT)


def pump(ip, port, to, to_port):
    s = socket.create_server((ip, port), backlog=64)
    def copy(a, b):
        try:
            while d := a.recv(65536): b.sendall(d)
        except OSError: pass
        for x in (a, b):
            try: x.shutdown(socket.SHUT_RDWR)
            except OSError: pass
    while True:
        a, _ = s.accept()
        try: b = socket.create_connection((to, to_port), 10)
        except OSError: a.close(); continue
        threading.Thread(target=copy, args=(a, b), daemon=True).start(); threading.Thread(target=copy, args=(b, a), daemon=True).start()


def sign_in(name):
    body = json.dumps({"account": "rig", "name": name}).encode()
    v = json.loads(urllib.request.urlopen(urllib.request.Request(URL + "/__test/devices", data=body, method="POST", headers={"Content-Type": "application/json"})).read())
    d = Path.home() / ".local/share/luma/connect"
    d.mkdir(parents=True, exist_ok=True); d.chmod(0o700)
    (d / "device.json").write_text(json.dumps({"device_id": v["device_id"], "token": v["token"], "hub": URL, "name": name})); (d / "device.json").chmod(0o600)


def sync(*a): return subprocess.run(["luma-sync", *a], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=200)
def restart(): subprocess.run(["systemctl", "--user", "restart", "luma-connect-syncd.service"])


what = sys.argv[1]
if what == "hub": away(hub)
elif what == "door": away(lambda: pump("127.0.0.1", PORT, "10.77.0.1", 8098))
elif what == "first":
    sign_in("Gaming PC"); r = sync("setup", "--words-file", str(OUT / "words")); print("setup", r.returncode, r.stderr[-300:]); restart()
elif what == "second":
    sign_in("Surface"); w = OUT / "words"; w.write_text(sys.argv[2]); r = sync("recover", "--words-file", str(w)); print("join", r.returncode, r.stdout[-200:], r.stderr[-300:]); restart()
