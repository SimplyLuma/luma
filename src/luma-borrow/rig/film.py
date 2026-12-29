#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The film: both screens side by side, a window pulled out of Hop onto this computer, used, given back. film.py [APP] TEXT.
Everything goes at half speed (the hand and the Shell) and is played twice as fast: a VM without a graphics card draws too few
pictures otherwise. Pictures and their times to $V/film/{pc,surface}; join.sh there makes the film."""
import os, shutil, subprocess, sys, time
import vmrun as v, real
from vmrun import do, hands, rows, shot, states, until

name, text = (sys.argv[1:] + ["notes", "Milk, eggs and coffee"][len(sys.argv) - 1:])[:2]
D = f"{v.VM}/film"; shutil.rmtree(D, ignore_errors=True); os.makedirs(D)
v.SHELLS = v.shells()
for m in ("pc", "surface"): do(m, "gsettings", "set", "org.gnome.desktop.notifications", "show-banners", "false")
real.hop_in(); time.sleep(2); h = real.place("surface", "Hop", 40, 60, 760, 512); time.sleep(1.5); h = real.window("surface", "Hop"); k = (h["w"] - 16) / 1280
start, part, grab = real.APPS[name]
if not any(part in (w["app"] or "") for w in rows("pc")): do("pc", "systemd-run", "--user", "--collect", "-q", f"--unit=rig-{name}", *start)
until("the app runs", lambda: next((w for w in rows("pc") if part in (w["app"] or "") and w["w"] > 200), None), 60); time.sleep(4)
real.place("pc", part, 280, 130, 720, 500); time.sleep(1.5); w = next(x for x in rows("pc") if part in (x["app"] or "")); shot("pc", "film-pc"); shot("surface", "film-surface")
if os.environ.get("LOOK"): raise SystemExit("looked")
gx = grab[0] if grab[0] > 0 else w["w"] + grab[0]
x, y = h["x"] + 8 + (w["x"] + gx) * k, h["y"] + 46 + (w["y"] + grab[1]) * k
there = lambda: next((s for s in rows("surface") if s["tag"].startswith("borrow:") and part in (s["app"] or "") and not s["parent"]), None)
hands("surface", "move", x + 60, y + 190)
for m in ("pc", "surface"): do(m, "sh", "-c", "echo 2 > /run/user/1000/rig.slow")
time.sleep(1)
other = subprocess.Popen([sys.executable, f"{v.HERE}/qmp.py", f"{v.VM}/pc/qmp", "film", f"{D}/pc", "wait", "60"], stdin=subprocess.DEVNULL)
F = ["film", f"{D}/surface"]; out = (h["x"] + h["w"] + 200, 210)
hands("surface", *F, "wait", 1, "glide", x, y, 1.4, "wait", .5, "down", "left", "wait", .2, "glide", x + 25, y + 12, .5, "glide", *out, 2.6, "wait", .7, "up", "left", "wait", 2.2)
b = until("it is here", there, 20); tx, ty = b["x"] + b["w"] * .55, b["y"] + b["h"] * .45
hands("surface", *F, "glide", tx, ty, 1.2, "wait", .3, "click", tx, ty, "wait", .3, "key", "ctrl+end", "wait", .5)
for c in text: hands("surface", *F, "type", c, "wait", .1)
tab = next(e for e in __import__("json").loads(do("surface", "cat", "/run/user/1000/rig.json"))["borrow"]["edges"] if e["tab"])["tab"].split()
hands("surface", *F, "wait", 1, "glide", int(tab[1]) + int(tab[3]) - 34, int(tab[2]) + int(tab[4]) / 2, 1.4, "wait", .4, "click", int(tab[1]) + int(tab[3]) - 34, int(tab[2]) + int(tab[4]) / 2, "wait", 2.4, "glide", x + 60, y + 190, 1.4, "wait", .6)
other.terminate()
for m in ("pc", "surface"): do(m, "sh", "-c", "echo 1 > /run/user/1000/rig.slow")
print("done", {m: len(os.listdir(f"{D}/{m}")) for m in ("pc", "surface")})
