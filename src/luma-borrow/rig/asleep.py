#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""One of the two goes to sleep for real (systemctl suspend, QEMU's wake-up), or the line goes: asleep.py pc|surface WHAT...
WHAT: SECONDS asleep; nSECONDS: another address afterwards; xSECONDS: afterwards a network without the other computer, for
100 s; lSECONDS: no sleep, the line gone while the surface is locked. The window waits, nothing is lost, keys go on. The 9p
share doesn't survive a suspend, so it is off that machine first: start it again afterwards."""
import json, re, socket, subprocess, sys, time
import vmrun as v
from vmrun import borrow, do, hands, prop, root, rows, said, shot, shown, states, until
who = sys.argv[1]
def qmp(*words):
    s = socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect(f"{v.VM}/{who}/qmp"); f = s.makefile("rw"); f.readline()
    for c in ("qmp_capabilities",) + words:
        f.write(json.dumps({"execute": c}) + "\n"); f.flush(); r = f.readline()
        while '"event"' in r: r = f.readline()
    s.close(); return r
def asleep(): return "suspended" in qmp("query-status")
def wake(): assert asleep(); qmp("system_wakeup")
if asleep(): wake(); time.sleep(8)
root("surface", "loginctl unlock-session $(loginctl show-user tester -p Display --value); true"); time.sleep(5)
for x in re.findall(r"'session': <'(\w+)'>", prop("surface", "Sessions")): v.call("surface", "PutAway", x); time.sleep(2)
v.stop("One"); root("pc", "cp /var/w/app.py /home/tester/app.py; chown tester: /home/tester/app.py")
do("pc", "systemd-run", "--user", "--collect", "-q", "--unit=rig-One", "--working-directory=/home/tester", "python3", "/home/tester/app.py", "One", "/run/user/1000/One.log")
w = until("One runs", lambda: next((w for w in rows("pc") if w["title"] == "One"), None)); time.sleep(1.5); borrow(w); until("borrowed", lambda: shown("One")); time.sleep(1)
root(who, "umount -l /var/w; true"); s = shown("One"); hands("surface", "click", s["x"] + 300, s["y"] + 330, "type", "before"); want = "before"; SH = v.shells()
def lock(on): root("surface", f"loginctl {'' if on else 'un'}lock-session $(loginctl show-user tester -p Display --value); true")
def line(q): subprocess.run(["bash", f"{v.HERE}/vms.sh", "line", q], check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
for a in sys.argv[2:]:
    how, n = (a[0], int(a[1:])) if a[0] in "nxl" else ("", int(a))
    if how == "l":  # no sleep: locked, the line gone for longer than a connection lasts, back while it is still locked
        lock(True); time.sleep(2); line("cut"); time.sleep(n); line("clean"); time.sleep(20); assert states("surface") == ["waiting"], states("surface"); lock(False)
        until(f"line gone for {n} s behind the lock, unlocked: shown again", lambda: states("surface") == ["shown"] and shown("One"), 30); continue
    time.sleep(1); subprocess.run(["bash", f"{v.HERE}/vms.sh", "root", who, "systemctl suspend"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60) if n else None
    if who == "pc": until("the surface says that it sleeps", lambda: "'why': <'asleep'>" in prop("surface", "Sessions"), 40); time.sleep(1); shot("surface", f"asleep-{n}"); print("     tab:", v.tabs("surface"))
    until("it sleeps", asleep, 90); time.sleep(n); wake(); t = time.time()
    def back():
        # It locks when it sleeps, and a locked viewer sees nothing: right so.
        try: root("surface", "loginctl unlock-session $(loginctl show-user tester -p Display --value); true"); return states("surface") == ["shown"] and states("pc") == ["shown"] and shown("One")
        except (SystemExit, subprocess.TimeoutExpired): return False
    if how:  # n: another address on that line afterwards. x: a network the other computer isn't on, for 100 s
        time.sleep(4); root(who, "nmcli -t con mod line ipv4.addresses 10.77.0.%d/24 && nmcli con %s line; true" % (20 + n % 50, "down" if how == "x" else "up")); print("     network changed", flush=True)
        if how == "x":
            time.sleep(50); root("surface", "loginctl unlock-session $(loginctl show-user tester -p Display --value); true"); time.sleep(3)
            assert states("surface") == ["waiting"], states("surface"); hands("surface", "move", 300, 300, "wait", .5, "move", 340, 320); time.sleep(3); shot("surface", "away"); shot("pc", "away-pc"); print("     it waits, and says so:", v.tabs("surface")); time.sleep(45); root(who, "nmcli con up line"); t = time.time()
    until(f"after {n} s: shown again", back, 90); print(f"     {time.time() - t:.1f} s after the wake-up", flush=True)
    for m in ("pc", "surface"): root(m, "loginctl unlock-session $(loginctl show-user tester -p Display --value); true")
    time.sleep(1); s = shown("One"); hands("surface", "click", s["x"] + 300, s["y"] + 330, "key", "end", "type", f" after{n}"); want += f" after{n}"
    until("nothing lost, keys arrive", lambda: (said("One", "text") or [{}])[-1].get("text") == want, 15)
v.call("surface", "GiveBack", v.session("surface")); until("given back", lambda: not shown("One") and any(x["title"] == "One" and not x["hidden"] for x in rows("pc"))); assert v.shells() == SH; print("done")
