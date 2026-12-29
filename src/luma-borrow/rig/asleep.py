#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The computer the window runs on goes to sleep and wakes up again, for real (systemctl suspend, QEMU's wake-up). Over the VMs of vms.sh."""
import json, socket, subprocess, time
import vmrun as v
from vmrun import app, borrow, do, hands, prop, root, said, shot, shown, states, tabs, until

def wake():
    s = socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect(f"{v.VM}/pc/qmp"); f = s.makefile("rw"); f.readline()
    for c in ("qmp_capabilities", "query-status", "system_wakeup"):
        f.write(json.dumps({"execute": c}) + "\n"); f.flush(); r = f.readline()
        while '"event"' in r: r = f.readline()
        print("     ", c, r.strip()[:120])

v.stop("One"); w = app("One", quiet=True); time.sleep(1.5); borrow(w); until("borrowed", lambda: shown("One")); time.sleep(1)
s = shown("One"); hands("surface", "click", s["x"] + 300, s["y"] + 330, "type", "before")
subprocess.run(["bash", f"{v.HERE}/vms.sh", "root", "pc", "systemctl suspend"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
until("the surface says that it sleeps", lambda: "'why': <'asleep'>" in prop("surface", "Sessions"), 40); time.sleep(1.5); shot("surface", "asleep"); print("     ", prop("surface", "Sessions")[:300])
time.sleep(8); wake()
until("it wakes: shown again", lambda: states("surface") == ["shown"] and shown("One"), 60); hands("surface", "type", " and after")
until("nothing lost, keys arrive", lambda: (said("One", "text") or [{}])[-1].get("text") == "before and after", 15)
v.call("surface", "GiveBack", v.session("surface")); until("given back", lambda: not shown("One")); print("done")
