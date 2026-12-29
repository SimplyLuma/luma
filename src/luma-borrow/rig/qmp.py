#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A VM's screen and hands, from outside: nothing in the VM knows of the test.
qmp.py SOCKET STEP…   shot FILE.png · move X Y · click X Y [left|right] · down|up BUTTON · key ctrl+n … · type TEXT ·
wait SECONDS"""
import json, os, socket, sys, time

s = socket.socket(socket.AF_UNIX); s.settimeout(20); s.connect(sys.argv[1]); f = s.makefile("rw")
W, H = map(int, os.environ.get("SCREEN", "1280x800").split("x"))
KEYS = {" ": "spc", "-": "minus", ".": "dot", ",": "comma", "/": "slash", "\n": "ret", "'": "apostrophe", ";": "semicolon", "=": "equal"}


def do(cmd, **args):
    f.write(json.dumps({"execute": cmd, "arguments": args}) + "\n"); f.flush()
    while True:
        r = json.loads(f.readline())
        if "error" in r: raise SystemExit(f"{cmd}: {r['error']}")
        if "return" in r: return r["return"]


def send(*events): do("input-send-event", events=[{"type": t, "data": d} for t, d in events])
def at(x, y):
    last[:] = x, y; open(sys.argv[1] + ".at", "w").write(f"{x} {y}"); send(("abs", {"axis": "x", "value": int(x * 32767 / W)}), ("abs", {"axis": "y", "value": int(y * 32767 / H)}))
def button(b, down): send(("btn", {"button": b, "down": down}))
def key(q, down): send(("key", {"key": {"type": "qcode", "data": q}, "down": down}))
def press(combo):
    keys = combo.split("+")
    for k in keys: key(k, True)
    for k in reversed(keys): key(k, False)


FILM, last = {"dir": None, "n": 0, "log": None}, [640., 400.]
try: last = [float(n) for n in open(sys.argv[1] + ".at").read().split()]
except OSError: pass
def picture():
    """One frame of the film, with its time."""
    if not FILM["dir"]: return
    FILM["n"] += 1; name = f"{FILM['dir']}/{FILM['n']:05d}.ppm"
    FILM["log"].write(f"{time.monotonic():.4f} {name}\n"); FILM["log"].flush(); do("screendump", filename=name)
def rest(seconds):
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        if FILM["dir"]: picture()
        time.sleep(min(max(end - time.monotonic(), 0), .02) if FILM["dir"] else left)
def glide(x, y, seconds):
    """The pointer goes there as a hand does: slow, fast, slow."""
    (x0, y0), t0 = last, time.monotonic()
    while (t := (time.monotonic() - t0) / seconds) < 1:
        k = t * t * (3 - 2 * t); at(x0 + (x - x0) * k, y0 + (y - y0) * k); picture(); time.sleep(.012)
    at(x, y)


json.loads(f.readline()); do("qmp_capabilities")
a = sys.argv[2:]
while a:
    k = a.pop(0)
    n = lambda: float(a.pop(0))
    if k == "shot": do("screendump", filename=a.pop(0), format="png")
    elif k == "wait": rest(n())
    elif k == "glide": glide(n(), n(), n())
    elif k == "film":
        FILM["dir"] = a.pop(0); os.makedirs(FILM["dir"], exist_ok=True); FILM["log"] = open(FILM["dir"] + "/times", "a")
        FILM["n"] = sum(1 for x in os.listdir(FILM["dir"]) if x.endswith(".ppm"))
    elif k == "move": at(n(), n())
    elif k == "click":
        at(n(), n()); time.sleep(.06); b = a.pop(0) if a and a[0] in ("left", "right", "middle") else "left"
        button(b, True); time.sleep(.05); button(b, False)
    elif k in ("down", "up"): button(a.pop(0), k == "down")
    elif k == "key": press(a.pop(0))
    elif k == "type":
        for c in a.pop(0):
            press(("shift+" if c.isupper() else "") + KEYS.get(c, c.lower())); time.sleep(.03)
    else: raise SystemExit(f"what is {k}?")
    time.sleep(.05)
