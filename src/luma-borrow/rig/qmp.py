#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A VM's screen and hands, from outside: nothing in the VM knows of the test.
qmp.py SOCKET STEP…   shot FILE.png · move X Y · click X Y [left|right] · down|up BUTTON · key ctrl+n … · type TEXT ·
scroll N (wheel, down) · touch X Y · swipe X Y X2 Y2 · wait SECONDS"""
import json, socket, sys, time

s = socket.socket(socket.AF_UNIX); s.settimeout(20); s.connect(sys.argv[1]); f = s.makefile("rw")
W, H = 1280, 800
KEYS = {" ": "spc", "-": "minus", ".": "dot", ",": "comma", "/": "slash", "\n": "ret", "'": "apostrophe", ";": "semicolon", "=": "equal"}


def do(cmd, **args):
    f.write(json.dumps({"execute": cmd, "arguments": args}) + "\n"); f.flush()
    while True:
        r = json.loads(f.readline())
        if "error" in r: raise SystemExit(f"{cmd}: {r['error']}")
        if "return" in r: return r["return"]


def send(*events): do("input-send-event", events=[{"type": t, "data": d} for t, d in events])
def at(x, y): send(("abs", {"axis": "x", "value": int(x * 32767 / W)}), ("abs", {"axis": "y", "value": int(y * 32767 / H)}))
def button(b, down): send(("btn", {"button": b, "down": down}))
def key(q, down): send(("key", {"key": {"type": "qcode", "data": q}, "down": down}))
def press(combo):
    keys = combo.split("+")
    for k in keys: key(k, True)
    for k in reversed(keys): key(k, False)


def finger(kind, x=0, y=0):
    if kind == "end": send(("mtt", {"type": "end", "slot": 0, "tracking-id": -1, "axis": "x", "value": 0})); return
    if kind == "begin": send(("mtt", {"type": "begin", "slot": 0, "tracking-id": 7, "axis": "x", "value": 0}))
    for axis, v in (("x", x * 32767 / W), ("y", y * 32767 / H)): send(("mtt", {"type": "data", "slot": 0, "tracking-id": 7, "axis": axis, "value": int(v)}))


json.loads(f.readline()); do("qmp_capabilities")
a = sys.argv[2:]
while a:
    k = a.pop(0)
    n = lambda: float(a.pop(0))
    if k == "shot": do("screendump", filename=a.pop(0), format="png")
    elif k == "wait": time.sleep(n())
    elif k == "move": at(n(), n())
    elif k == "click":
        at(n(), n()); time.sleep(.06); b = a.pop(0) if a and a[0] in ("left", "right", "middle") else "left"
        button(b, True); time.sleep(.05); button(b, False)
    elif k in ("down", "up"): button(a.pop(0), k == "down")
    elif k == "key": press(a.pop(0))
    elif k == "type":
        for c in a.pop(0):
            press(("shift+" if c.isupper() else "") + KEYS.get(c, c.lower())); time.sleep(.03)
    elif k == "scroll":
        c = int(n())
        for _ in range(abs(c)): button("wheel-down" if c > 0 else "wheel-up", True); button("wheel-down" if c > 0 else "wheel-up", False); time.sleep(.03)
    elif k == "touch": x, y = n(), n(); finger("begin", x, y); time.sleep(.08); finger("end")
    elif k == "swipe":
        x, y, x2, y2 = n(), n(), n(), n(); finger("begin", x, y)
        for i in range(1, 21): finger("data", x + (x2 - x) * i / 20, y + (y2 - y) * i / 20); time.sleep(.016)
        finger("end")
    else: raise SystemExit(f"what is {k}?")
    time.sleep(.05)
