#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The drag with every part real, over the two VMs of vms.sh: hop in with luma-hop, pull a window over the edge of Hop, use
it, give it back. real.py [film DIR]. Needs the Shell with the drag, Hop's window with it, and Hop allowed on the pc."""
import os, re, sys, time
import vmrun as v
from vmrun import app, do, hands, prop, root, rows, said, shot, shown, states, until

HOP = ["gdbus", "call", "--session", "-d", "org.projectluma.Hop1", "-o", "/org/projectluma/Hop1", "-m"]
FILM = ["film", sys.argv[2]] if sys.argv[1:2] == ["film"] else []
def hop(m, method, *a): return do(m, *HOP, f"org.projectluma.Hop1.{method}", *a)
def sessions(m): return do(m, *HOP, "org.freedesktop.DBus.Properties.Get", "org.projectluma.Hop1", "Sessions")
def window(m, part): return next((w for w in rows(m) if part in (w["app"] or "") or part in (w["title"] or "")), None)


def hop_in():
    until("Hop knows the pc", lambda: "Gaming PC" in hop("surface", "Peers"), 90)
    device = re.search(r"'device': <'([\w-]+)'>", hop("surface", "Peers"))[1]
    if "'active'" not in sessions("surface"):
        sid = re.search(r"'(\w+)'", hop("surface", "Connect", device))[1]
        until("Hop asks for the password", lambda: "'authenticating'" in sessions("surface"))
        for _ in range(40):
            if "Error" not in do("surface", *HOP, "org.projectluma.Hop1.Authenticate", sid, v.PW, check=False): break
            time.sleep(.5)
    until("hopped in", lambda: "'active'" in sessions("surface") and "'incoming'" in sessions("pc"), 60)
    return until("Hop's window is there", lambda: next((w for w in rows("surface") if "Hop" in (w["app"] or "") and w["w"] > 200), None), 40), device


# How each is started, part of its id, and where its bar can be grabbed (from the window's corner; negative: from the right).
APPS = {"rig": (None, "RigOne", (200, 20)), "notes": (["flatpak", "run", "org.projectluma.Notes"], "Notes", (-170, 20)), "text": (["env", "LD_LIBRARY_PATH=/var/w/te/usr/lib64", "XDG_DATA_DIRS=/var/w/te/usr/share:/usr/share", "GSETTINGS_SCHEMA_DIR=/var/w/te/usr/share/glib-2.0/schemas", "/var/w/te/usr/bin/gnome-text-editor", "--standalone"], "TextEditor", (-230, 20)),
        "files": (["nautilus", "--new-window", "/usr/share"], "Nautilus", (-200, 20)), "firefox": ([*v.BROWSERS["firefox"], "about:blank"], "irefox", (-190, 16))}


def place(m, part, *n):
    do(m, "sh", "-c", f"echo '{part} {' '.join(map(str, n))}' > /run/user/1000/rig.place.new; mv /run/user/1000/rig.place.new /run/user/1000/rig.place")
    return until(f"{part} is in its place", lambda: next((w for w in rows(m) if part in (w["app"] or "") and not w["hidden"] and (w["x"], w["y"]) == n[:2]), None), quiet=True)


def end(name):
    flatpak = {"files": "org.gnome.Nautilus", "notes": "org.projectluma.Notes"}.get(name)
    if flatpak: do("pc", "sh", "-c", f"timeout 10 flatpak kill {flatpak} 2>/dev/null; true"); time.sleep(1)
    root("pc", f"timeout 15 systemctl --user -M tester@ stop rig-{'One' if name == 'rig' else name} 2>/dev/null; true")


def one(name, h, k):
    """One window out of Hop, used, and back. What went wrong, in words."""
    wrong = []
    def check(ok, what):
        if not ok: wrong.append(what)
    start, part, grab = APPS[name]
    # Only one window of it, or the hand takes one and the eye watches the other. Never SIGKILL a Flatpak's unit: systemd's
    # user manager was seen spinning after that, and nothing starts or stops any more.
    end(name)
    until(f"no window of {name} is left", lambda: not any(part in (w["app"] or "") for w in rows("pc")), quiet=True)
    if start: do("pc", "systemd-run", "--user", "--collect", "-q", f"--unit=rig-{name}", *start)
    else: app("One", quiet=True)
    until(f"{name} runs", lambda: next((w for w in rows("pc") if part in (w["app"] or "") and w["w"] > 200), None), 40, quiet=True); time.sleep(2.5)
    w = place("pc", part, 260, 170, 700, 460); time.sleep(1); w = next(x for x in rows("pc") if x["id"] == w["id"]); home = [w[q] for q in "xywh"]
    gx = grab[0] if grab[0] > 0 else w["w"] + grab[0]
    x, y = h["x"] + 8 + (w["x"] + gx) * k, h["y"] + 46 + (w["y"] + grab[1]) * k
    out, t0 = (h["x"] + h["w"] + 170, 330), time.time()
    hands("surface", *FILM, "move", x - 60, y + 60, "wait", .4, "glide", x, y, .5, "wait", .3, "down", "left", "glide", x + 20, y + 12, .3, "glide", *out, 1.1, "wait", .8)
    shot("surface", f"real-{name}-held"); hands("surface", *FILM, "move", *out, "up", "left", "wait", .2)
    there = lambda: next((s for s in rows("surface") if s["tag"].startswith("borrow:") and part in (s["app"] or "") and not s["parent"]), None)
    asked = lambda: re.findall(r"request (\d+): need-password", root("surface", f"journalctl -b --no-pager -t luma-borrowd -o cat --since @{int(t0)}"))
    until(f"{name}: something was asked for", lambda: there() or asked(), 15, quiet=True)
    if not there(): hands("surface", *FILM, "wait", .8, "type", v.PW, "wait", .3, "key", "ret")
    until(f"{name}: a window of the surface", there, 20, quiet=True); time.sleep(1.2); b = there(); shot("surface", f"real-{name}-there")
    want = (out[0] - gx, out[1] - grab[1])
    check(abs(b["x"] - want[0]) < 40 and abs(b["y"] - want[1]) < 40, f"it landed at {b['x']},{b['y']}, let go at {want[0]:.0f},{want[1]:.0f}")
    e = edge(b); check(e > .9, f"the orange edge is on {e:.0%} of its side")
    check(next(x for x in rows("pc") if x["id"] == w["id"])["hidden"], "it is still on the pc's screen")
    if name == "rig":
        hands("surface", *FILM, "glide", b["x"] + 200, b["y"] + b["h"] - 90, .6, "click", b["x"] + 200, b["y"] + b["h"] - 90, "wait", .3, "type", "pulled out of hop", "wait", .8)
        check((said("One", "text") or [{}])[-1].get("text", "").endswith("pulled out of hop"), "typing did not arrive")
    shot("surface", f"real-{name}-used")
    v.call("surface", "GiveBack", v.session("surface")); hands("surface", *FILM, "wait", 1.3)
    until(f"{name}: given back", lambda: states("pc") == [] and not there() and any(x["id"] == w["id"] and not x["hidden"] for x in rows("pc")), quiet=True); time.sleep(.8)
    now = next(x for x in rows("pc") if x["id"] == w["id"]); check([now[q] for q in "xywh"] == home, f"home at {[now[q] for q in 'xywh']}, was at {home}")
    shot("surface", f"real-{name}-back"); end(name); time.sleep(1)
    return wrong


def edge(b):
    """The orange line, on the screen itself: how much of the window's left side has it, 0 to 1. What the Shell says of its
    edge is no proof: it said yes while a mask hid it."""
    f = f"{v.VM}/out/edge.ppm"; v.vms("hands", "surface", "film", f"{v.VM}/out/edge.d", "wait", ".01"); d = f"{v.VM}/out/edge.d"
    name = sorted(x for x in os.listdir(d) if x.endswith(".ppm"))[-1]; data = open(f"{d}/{name}", "rb").read(); [os.unlink(f"{d}/{x}") for x in os.listdir(d)]
    head = data.split(b"\n", 3); w, h = map(int, head[1].split()); px = head[3]
    orange = lambda x, y: (lambda r, g, b: r > 190 and 80 < g < 190 and b < 110)(*px[(y * w + x) * 3:(y * w + x) * 3 + 3])
    ys = [y for y in range(b["y"] + 40, min(b["y"] + b["h"] - 40, 700), 4)]
    return sum(any(orange(x, y) for x in range(max(b["x"] - 5, 0), b["x"] + 4)) for y in ys) / len(ys)


def main():
    v.SHELLS = v.shells(); bad = 0
    # A banner may lie over the bar that is to be grabbed.
    for m in ("pc", "surface"): do(m, "gsettings", "set", "org.gnome.desktop.notifications", "show-banners", "false"); do(m, "gsettings", "set", "org.gnome.desktop.session", "idle-delay", "0")
    hop_in(); time.sleep(3); h = place("surface", "Hop", 30, 50, 760, 512); time.sleep(1.5); h = window("surface", "Hop")
    k = (h["w"] - 16) / 1280; shot("surface", "real-hop"); print(f"     Hop {h['x']},{h['y']} {h['w']}x{h['h']}, scale {k:.3f}")
    names = os.environ.get("APPS", "rig,notes,text,files,firefox").split(",")
    for n in range(int(os.environ.get("ROUNDS", 1))):
        for name in names:
            t = time.time(); wrong = one(name, h, k); bad += bool(wrong)
            if v.shells() != v.SHELLS: wrong.append("A SHELL STARTED AGAIN"); bad += 1; v.SHELLS = v.shells()
            print(f"{'FAIL' if wrong else 'ok  '} round {n + 1} {name} ({time.time() - t:.0f} s) {'; '.join(wrong)}", flush=True)
    if not FILM: v.others("the drags")
    print(f"done, {bad} with something wrong")


if __name__ == "__main__": main()
