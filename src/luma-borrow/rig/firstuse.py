#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The first use on two computers that never heard of it, by hand and with nothing but what is on the screen: a window's
menu, Show on, the other computer in the list, the password once, the window over there, Bring back. Over the VMs of vms.sh."""
import json, sys, time
import vmrun as v
from vmrun import app, do, hands, root, rows, shot, shown, until

def menu(m):
    try: return json.loads(do(m, "cat", "/run/user/1000/rig.json", check=False))["menu"]
    except (ValueError, KeyError): return []
def item(m, *words): return next((x for x in menu(m) if any(w.lower() in x["t"].lower() for w in words)), None)
def words(m): return [x["t"] for x in menu(m)]
def runs(m): return root(m, "pgrep -c -x luma-borrowd; true").strip() != "0"

T = time.time(); hands("pc", "key", "esc", "wait", .3, "key", "esc")
def step(what, f, seconds=30):
    r = until(what, f, seconds, quiet=True); print(f"ok   {time.time() - T:5.1f} s  {what}", flush=True); return r

for m in ("pc", "surface", "pc", "surface"):
    root(m, "systemctl --user -M tester@ stop luma-borrowd luma-glide 2>/dev/null; rm -rf /home/tester/.local/state/luma-borrow /home/tester/.config/luma-borrow; true")
    do(m, "gsettings", "set", "org.gnome.desktop.session", "idle-delay", "0")
    do(m, "gsettings", "set", "org.gnome.desktop.notifications", "show-banners", "false")
v.stop("One"); time.sleep(1); app("One", quiet=True); time.sleep(1.5)
import real
w = real.place("pc", "RigOne", 200, 120, 700, 460); time.sleep(1); w = next(x for x in rows("pc") if x["title"] == "One")
assert not runs("pc") and not runs("surface"), "it runs before anybody met it"
T = time.time(); hands("pc", "key", "esc", "wait", .3, "key", "esc")
hands("pc", "move", w["x"] + 230, w["y"] + 26, "wait", .5, "click", w["x"] + 200, w["y"] + 22, "right"); on = step("the window's menu has Show on", lambda: item("pc", "show on", "pokaż na"))
shot("pc", "use-1-menu"); print("     ", *dict.fromkeys(words("pc")))
hands("pc", "click", *on["at"]); there = step("the other computer is in the list", lambda: item("pc", "surface")); shot("pc", "use-2-list"); print("     ", *dict.fromkeys(words("pc")))
step("and says that it is near", lambda: item("pc", "nearby", "w pobliżu"), 40); shot("pc", "use-3-near")
hands("pc", "click", *item("pc", "surface")["at"]); t = time.time()
step("the password is asked for, here", lambda: item("pc", "password", "hasł")); time.sleep(.8); shot("pc", "use-4-password"); print("     ", *dict.fromkeys(words("pc")))
hands("pc", "type", v.PW, "wait", .3, "key", "ret")
step("the window is on the other computer", lambda: shown("One"), 40); time.sleep(1.5); shot("surface", "use-5-there"); shot("pc", "use-6-place"); print("     ", *dict.fromkeys(words("pc")))
s = shown("One"); hands("surface", "click", s["x"] + 300, s["y"] + 330, "type", "hello"); step("and takes keys", lambda: (v.said("One", "text") or [{}])[-1].get("text") == "hello")
b = item("pc", "bring back", "przywróć")
if b: hands("pc", "click", *b["at"]); step("Bring back, by hand", lambda: not shown("One") and any(x["title"] == "One" and not x["hidden"] for x in rows("pc")))
else: print("NO Bring back in sight")
time.sleep(1); shot("pc", "use-7-back")
# The second time there is no question.
T = time.time(); w = next(x for x in rows("pc") if x["title"] == "One")
hands("pc", "move", w["x"] + 230, w["y"] + 26, "wait", .5, "click", w["x"] + 200, w["y"] + 22, "right"); hands("pc", "click", *step("menu", lambda: item("pc", "show on", "pokaż na"))["at"]); step("near", lambda: item("pc", "nearby", "w pobliżu"))
hands("pc", "click", *item("pc", "surface")["at"]); step("the second time without a question", lambda: shown("One"), 15); shot("surface", "use-8-again")
v.call("surface", "GiveBack", v.session("surface")); step("given back from there", lambda: not shown("One")); print("done")
