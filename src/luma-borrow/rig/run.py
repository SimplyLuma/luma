#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The steps of `rig.sh test`. Each one fails loudly; the numbers are printed at the end."""
import json, re, statistics, subprocess, sys, time

W, P, RIG, LINE = sys.argv[1:5]
B = ["--session", "-d", "org.projectluma.Borrow1", "-o", "/org/projectluma/Borrow1"]
start = time.time()


def do(m, *cmd, check=True):
    r = subprocess.run(["podman", "exec", "-e", "XDG_RUNTIME_DIR=/tmp/run", "-e", "DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/run/bus", f"{P}-{m}", *cmd], capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL)
    if check and r.returncode:
        raise SystemExit(f"FAILED: {m}: {' '.join(cmd)[:120]}: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def call(m, method, *args): return do(m, "gdbus", "call", *B, "-m", f"org.projectluma.Borrow1.{method}", *args)
def prop(m, name): return do(m, "gdbus", "call", *B, "-m", "org.freedesktop.DBus.Properties.Get", "org.projectluma.Borrow1", name)
def shell(js): return do("pc", "gdbus", "call", "--session", "-d", "org.gnome.Shell", "-o", "/org/gnome/Shell", "-m", "org.gnome.Shell.Eval", js)
def view():
    try: return json.loads(do("surface", "cat", "/tmp/state/view.json", check=False))
    except ValueError: return {"windows": {}, "frames": 0, "waiting": 0, "at": {}, "bytes": 0, "errors": 0}
def send(*lines): do("surface", "bash", "-c", "cat >> /tmp/state/view.in <<'E'\n" + "\n".join(json.dumps(x) for x in lines) + "\nE")


def until(what, f, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        r = f()
        if r:
            print(f"ok   {what} ({time.time() - start:.1f} s)", flush=True)
            return r
        time.sleep(.2)
    raise SystemExit(f"FAILED: {what}")


def state(m): return re.findall(r"'state': <'(\w+)'>", prop(m, "Sessions"))
def count(reason): return int(do("surface", "grep", "-c", f": {reason}$", "/w/out/surface-borrowd.log", check=False) or 0)


until("both know each other", lambda: "'reachable': <true>" in prop("surface", "Devices") and "'reachable': <true>" in prop("pc", "Devices"))
shell("Main.overview.hide()")
find = "global.get_window_actors().map(a=>a.meta_window).find(w=>w.get_window_type()===0)"
wid = until("the app has a window", lambda: re.search(r"(\d{2,})", shell(find + ".get_id()+''")))[1]
size = f"(()=>{{let r={find}.get_frame_rect(); return r.width+'x'+r.height}})()"
before = shell(size)

borrow = lambda: int(re.search(r"uint32 (\d+)", call("surface", "Borrow", "pc", "", wid, "{}"))[1])
req = borrow()
until("the password is asked for", lambda: count("need-password"))
assert "Error" in do("surface", "bash", "-c", f"gdbus call {' '.join(B)} -m org.projectluma.Borrow1.Authenticate {req} rig 2>&1 || true"), "anybody may give a password"
auth = lambda pw: do("surface", "python3", "-c", f"""
from gi.repository import Gio, GLib
b = Gio.bus_get_sync(Gio.BusType.SESSION); b.call_sync('org.freedesktop.DBus', '/', 'org.freedesktop.DBus', 'RequestName', GLib.Variant('(su)', ('org.projectluma.RigShell', 0)), None, 0, -1)
b.call_sync('org.projectluma.Borrow1', '/org/projectluma/Borrow1', 'org.projectluma.Borrow1', 'Authenticate', GLib.Variant('(us)', ({req}, '{pw}')), None, 0, -1)""")
auth("no")
until("a wrong one is refused", lambda: count("wrong-password"))
t = time.time()
auth("rig")
win = int(until("the window is on the other computer", lambda: next((w for w, i in view()["windows"].items() if i["kind"] == 0), None)))
until("in the size asked for there", lambda: view()["windows"][str(win)]["size"] == [900, 600])
assert state("pc") == ["shown"] and state("surface") == ["shown"], (state("pc"), state("surface"))
assert "false" in shell(f"{find}.showing_on_its_workspace() && !{find}.is_hidden()") or "true" in shell(f"{find}.is_hidden()"), "it is still on the host's screen"

# Typing: 40 letters. Late = from the key leaving to the first picture that knows it.
send({"do": "motion", "window": win, "x": 450, "y": 300}, {"do": "button", "down": True}, {"do": "button", "down": False}, {"do": "focus", "window": win})
time.sleep(1)
v0 = view()
base = v0["input"]
keys = [30, 48, 46, 32, 18, 33, 34, 35] * 5
do("surface", "python3", "-c", f"""
import json, time
f = open('/tmp/state/view.in', 'a')
for k in {keys}:
    for d in (True, False): f.write(json.dumps({{'do': 'key', 'key': k, 'down': d}}) + '\\n')
    f.flush(); time.sleep(.1)""")
until("every key arrived", lambda: view()["input"] >= base + 79)
v = view()
sent = v["sent"][-40:]
late = []
for i, s in enumerate(sent):
    seen = [t for n, t in v["at"].items() if int(n) >= base + 1 + 2 * i]
    if seen: late.append((min(seen) - s) * 1000)
send({"do": "png", "window": win, "path": f"/w/out/typed-{LINE}.png"})

sh = lambda *a: subprocess.run([RIG, *a], check=True, stdin=subprocess.DEVNULL, timeout=60)
sh("line", "cut")
until("a lost line: both wait", lambda: state("pc") == ["waiting"] and "'line': <'lost'>" in prop("surface", "Sessions"), 30)
n = view()["frames"]
sh("line", LINE)
until("the line is back: shown again", lambda: state("pc") == ["shown"] and view()["frames"] > n, 60)

do("surface", "sh", "-c", "echo locked > /tmp/state/lock")
until("the viewer locks: the window waits", lambda: state("pc") == ["waiting"])
n = view()["frames"]; time.sleep(1.5)
assert view()["frames"] <= n + 1, "pictures for a locked viewer"
do("surface", "sh", "-c", "echo unlocked > /tmp/state/lock")
until("unlocked: shown again", lambda: state("pc") == ["shown"] and view()["frames"] > n)

sid = re.search(r"'session': <'(\w+)'>", prop("surface", "Sessions"))[1]
call("surface", "GiveBack", sid)
until("given back", lambda: state("pc") == [] and state("surface") == [])
until(f"same size as before {before[8:-2]}", lambda: shell(size) == before)
borrow()
until("again without a password", lambda: state("surface") == ["shown"])
call("pc", "Revoke", "surface")
until("revoked: gone from there at once", lambda: state("pc") != ["shown"] and state("surface") != ["shown"], 5)
assert v["errors"] == 0, f"pictures that did not decode: {v['why'][:4]}"
late.sort()
print(f"\n{LINE}: typing p50 {statistics.median(late):.0f} ms, p95 {late[int(len(late) * .95) - 1]:.0f} ms ({len(late)} keys), {(v['bytes'] - v0['bytes']) * 8 / 4000:.0f} kbit/s; {v['frames']} frames, {v['late']} late, {v['errors']} broken")
