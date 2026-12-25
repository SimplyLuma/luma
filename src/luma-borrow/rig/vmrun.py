#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The steps over the two VMs of vms.sh (up, install and account ran). vmrun.py STEP…, or all of them in order.
Hands are the VMs' own mouse, keyboard and touchscreen; what arrived is what app.py wrote down."""
import json, os, re, statistics, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
VM = os.environ.get("V", "/srv/ssd-build/borrow-c/vm")
PW, start = "rig pass 1", time.time()
B = ["gdbus", "call", "--session", "-d", "org.projectluma.Borrow1", "-o", "/org/projectluma/Borrow1", "-m"]


def vms(*a, check=True, t=100):
    r = subprocess.run(["bash", f"{HERE}/vms.sh", *a], capture_output=True, text=True, timeout=t, stdin=subprocess.DEVNULL)
    if check and r.returncode: raise SystemExit(f"FAILED: {' '.join(a)[:140]}: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout.strip()
def do(m, *c, **k): return vms("do", m, *c, **k)
def root(m, c, **k): return vms("root", m, c, **k)
def hands(m, *a): vms("hands", m, *map(str, a))
def shot(m, name): vms("shot", m, f"{VM}/out/{name}.png")
def rows(m):
    try: return json.loads(do(m, "cat", "/run/user/1000/rig.json", check=False))["windows"]
    except (ValueError, KeyError): return []
def call(m, method, *a): return do(m, *B, f"org.projectluma.Borrow1.{method}", *map(str, a))
def prop(m, name): return do(m, *B, "org.freedesktop.DBus.Properties.Get", "org.projectluma.Borrow1", name)
def states(m): return re.findall(r"'state': <'(\w+)'>", prop(m, "Sessions"))
def session(m): return re.search(r"'session': <'(\w+)'>", prop(m, "Sessions"))[1]
def failed(m, request): return re.findall(rf"request {request}: ([\w-]+)", root(m, "journalctl -b --no-pager -t luma-borrowd -o cat | tail -40"))
def log(name):
    out = []
    for l in do("pc", "cat", f"/run/user/1000/{name}.log", check=False).splitlines():
        try: out.append(json.loads(l))
        except ValueError: pass
    return out
def said(name, what): return [r for r in log(name) if r["what"] == what]


def until(what, f, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        r = f()
        if r:
            print(f"ok   {what} ({time.time() - start:.0f} s)", flush=True); return r
        time.sleep(.25)
    for m in ("pc", "surface"): print(f"--- {m}\n" + root(m, "journalctl -b --no-pager -t luma-borrowd -t luma-borrow-view -o cat | tail -8", check=False)); shot(m, f"failed-{m}")
    raise SystemExit(f"FAILED: {what}")


def app(name, *more):
    do("pc", "systemd-run", "--user", "--collect", "-q", f"--unit=rig-{name}", "python3", "/var/w/app.py", name, f"/run/user/1000/{name}.log", *more)
    return until(f"{name} runs on the pc", lambda: next((w for w in rows("pc") if w["title"] == name), None))
def shown(title): return next((w for w in rows("surface") if w["title"] == title and w["tag"].startswith("borrow:")), None)
def borrow(w, options="{}"): return int(re.search(r"uint32 (\d+)", call("surface", "Borrow", device("surface"), "", w["id"], options))[1])
def device(m): return re.search(r"'id': <'([\w-]+)'>", prop(m, "Devices"))[1]
def password(request, words): do("surface", "sh", "-c", f"echo '{request} {words}' > /run/user/1000/rig.password.new; mv /run/user/1000/rig.password.new /run/user/1000/rig.password")


def first():
    """The password, and a window crosses."""
    until("both know each other", lambda: all("'reachable': <true>" in prop(m, "Devices") for m in ("pc", "surface")))
    assert '"unsafe":false' in do("pc", "cat", "/run/user/1000/rig.json"), "Mutter runs in unsafe mode"
    assert "Enforcing" == root("pc", "getenforce")
    w = app("One")
    r = borrow(w)
    until("the password is asked for", lambda: failed("surface", r) == ["need-password"])
    password(r, "wrong"); until("a wrong one is refused", lambda: failed("surface", r)[-1:] == ["wrong-password"])
    assert not states("surface")
    password(r, PW)
    until("the window is on the surface, a real one of its own", lambda: shown("One"))
    until("both say so", lambda: states("pc") == ["shown"] and states("surface") == ["shown"])
    assert next(x for x in rows("pc") if x["id"] == w["id"])["hidden"], "it is still on the pc's screen"
    assert str(shown("One")["pid"]) in re.findall(r"'pid': <uint32 (\d+)>", prop("surface", "Sessions")), "another process than the session names"
    assert root("pc", "loginctl show-session $(loginctl list-sessions --no-legend | grep seat0 | awk '{print $1}') -p LockedHint").endswith("no")


def typing():
    w = shown("One"); hands("surface", "click", w["x"] + 300, w["y"] + 330); time.sleep(.5)
    hands("surface", "type", "the quick brown fox jumps over the lazy dog")
    until("every letter arrived, in order", lambda: (said("One", "text") or [{}])[-1].get("text") == "the quick brown fox jumps over the lazy dog")
    time.sleep(.6); shot("surface", "typed")


def menu():
    w = shown("One"); hands("surface", "click", w["x"] + w["w"] - 128, w["y"] + 24); time.sleep(1); shot("surface", "menu")
    n = len(rows("surface"))
    hands("surface", "key", "down", "key", "ret")
    until("an entry of the menu was picked", lambda: said("One", "picked"))


STEPS = [first, typing, menu]
if __name__ == "__main__":
    os.makedirs(f"{VM}/out", exist_ok=True)
    names = sys.argv[1:]
    for s in STEPS:
        if not names or s.__name__ in names: s()
    print("done")
