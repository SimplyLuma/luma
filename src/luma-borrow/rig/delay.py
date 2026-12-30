#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""How long a letter takes, over the VMs of vms.sh with window One borrowed: delay.py MS…, the cable's delay each way.
By the pc's clock, from the key's arrival to the viewer's word that the letter is on its screen: the way there and the way
back are both in it once, as they are for the person. Needs luma-borrowd with its trace on (LUMA_BORROW_TRACE)."""
import random, re, statistics as st, sys, time
from vmrun import hands, root, said, shown, vms

def p(v, q): v = sorted(v); return v[min(int(len(v) * q), len(v) - 1)] if v else float("nan")

def run(ms, letters=60):
    vms("line", "slow", str(ms)); time.sleep(2)
    w = shown("One"); hands("surface", "click", w["x"] + 300, w["y"] + 330); time.sleep(.5)
    n, t0 = len(said("One", "text")), float(root("pc", "cut -d' ' -f1 /proc/uptime")); random.seed(4)
    hands("surface", *sum((["key", random.choice("abcdefgh"), "wait", f"{random.uniform(.12, .3):.3f}"] for _ in range(letters)), [])); time.sleep(1)
    texts = [x["b"] for x in said("One", "text")][n:]
    ev = [(int(t) / 1e6, k, a) for t, k, a in re.findall(r"HOST t=(\d+) (\w+) ?(.*)", root("pc", f"journalctl -b --no-pager -t luma-borrowd -o cat | tail -6000")) if int(t) / 1e6 >= t0]
    all_, app, wait, line = [], [], [], []
    for t in texts:
        came = max((e[0] for e in ev if e[1] == "input" and e[0] <= t), default=None)
        pic = next(((e[0], int(e[2].split()[0])) for e in ev if e[1] == "picture" and e[0] > t), None)
        back = pic and next((e[0] for e in ev if e[1] == "shown" and int(e[2].split()[0]) >= pic[1]), None)
        if came and back: all_.append(back - came); app.append(t - came); wait.append(pic[0] - t); line.append(back - pic[0])
    out = [int(e[2].split()[-1]) for e in ev if e[1] == "shown"]
    span = texts[-1] - texts[0] if len(texts) > 1 else 1
    f = lambda v: f"{p(v, .5) * 1000:6.1f}/{p(v, .95) * 1000:6.1f}"
    print(f"{ms:3} ms each way: {len(all_)} of {letters} letters, p50/p95 {f(all_)}   app {f(app)}   its picture {f(wait)}   line and screen {f(line)}   {sum(e[1] == 'picture' for e in ev) / span:.0f} pictures a second, {st.mean(out) if out else 0:.1f} out", flush=True)

for ms in map(int, sys.argv[1:] or ["0", "10", "30"]): run(ms)
vms("line", "slow", "0")
