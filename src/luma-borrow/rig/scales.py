#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""A borrowed window between screens of different scales, over the VMs of vms.sh: its size, what the app draws at, clicks, its menu.
1920x1200 at 1.5 and at 2, where it leaves 960x600."""
import os, sys, time
from vmrun import app, borrow, call, do, hands, pick, root, rows as v_rows, said, session, shot, shown, states, stop, until

def scale(m, s):
    n = {"1": "1280x800", "1.5": "1920x1200", "2": "1920x1200"}[s]
    r = do(m, "sh", "-c", f"c=$(gdctl show | grep -o 'Virtual-[0-9]*' | head -1); r=$(gdctl show --modes 2>/dev/null | grep -o '{n}@[0-9.]*' | head -1); gdctl set --logical-monitor --primary --scale {s} --monitor $c --mode $r 2>&1; echo $r", check=False)
    print(f"     {m}: {r.strip()[-60:]}"); time.sleep(4)

for pc, surface in [a.split(":") for a in sys.argv[1:] or ("1:1.5", "1:2", "1.5:1", "2:1", "2:1.5")]:
    scale("pc", pc); scale("surface", surface); os.environ["SCREEN"] = "960x600" if surface == "2" else "1280x800"; stop("One"); time.sleep(.5)
    w = app("One", quiet=True); time.sleep(1.5); w = next(x for x in v_rows("pc") if x["title"] == "One"); borrow(w); until(f"{pc} -> {surface}: there", lambda: shown("One")); time.sleep(2)
    s = shown("One"); assert (s["w"], s["h"]) == (w["w"], w["h"]), f"size {s['w']}x{s['h']}, was {w['w']}x{w['h']}"
    drawn = said("One", "size")[-1]; print("     the app draws at", drawn["scale"], f"{drawn['w']}x{drawn['h']}")
    hands("surface", "click", s["x"] + 200, s["y"] + 100); p = until("a click lands", lambda: said("One", "press"), 8, quiet=True)[-1]
    assert abs(p["x"] - 200) < 4 and abs(p["y"] - 54) < 4, p
    hands("surface", "click", s["x"] + 300, s["y"] + 330, "wait", .3, "type", "sharp letters"); until("keys arrive", lambda: (said("One", "text") or [{}])[-1].get("text") == "sharp letters", 8, quiet=True)
    time.sleep(.6); shot("surface", f"scale-{pc}-{surface}"); pick(1); until("the menu works", lambda: said("One", "picked"), 8, quiet=True)
    call("surface", "GiveBack", session("surface")); until(f"{pc} -> {surface}: size, click, keys, menu, back", lambda: not states("pc"))
for m in ("pc", "surface"): scale(m, "1")
stop("One"); print("done")
