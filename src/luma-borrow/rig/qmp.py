#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A VM's screen and hands, from outside: nothing in the VM knows of the test.
qmp.py SOCKET STEP…   shot FILE.png · move X Y · click X Y [left|right] · down|up BUTTON · key ctrl+n … · type TEXT ·
wait SECONDS"""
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
    else: raise SystemExit(f"what is {k}?")
    time.sleep(.05)
