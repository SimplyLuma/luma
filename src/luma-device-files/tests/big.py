#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A big copy goes on where it stopped. big.py PROGRAM GIGABYTES FOLDER-ON-A-DISK
The line goes away for 15 s, the other program is killed and started again, then both at once; the copy must end without
an error, be the same bytes, and hardly anything may have been sent twice."""
import hashlib, os, subprocess, sys, threading, time
GB = float(sys.argv[2]); home = sys.argv[3] + "/home"
sys.argv = [sys.argv[0], sys.argv[1], "none"]
exec(open(os.path.join(os.path.dirname(__file__), "cuts.py")).read().split("# What an app does.")[0])
os.makedirs(home, exist_ok=True); g = Rig(patience=120, home=home); g.serve(); g.mount()
total, said = int(GB * 1e9), []
# The app is a process of its own: one that starts others while its file is open would wait for us, and we for it.
GEN = f"head -c {total} /dev/zero | openssl enc -aes-128-ctr -pass pass:x -nosalt 2>/dev/null"
t0 = time.time(); app = subprocess.Popen(["bash", "-c", GEN + ' > "$0"', g.at + "/film.mov"])
def there():
    try: return max([os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(home) for f in fs if f.endswith((".part", ".mov"))] or [0])
    except FileNotFoundError: return 0
for at, how in ((0.2, "cut"), (0.45, "killed"), (0.7, "both")):
    while there() < at * total and app.poll() is None: time.sleep(0.05)
    if how != "killed": g.relay.open = False
    if how != "cut": g.server.kill(); g.server.wait()
    time.sleep(15); before = there()
    if how != "cut": g.serve()
    g.relay.open = True; t = time.time()
    while there() <= before and app.poll() is None: time.sleep(0.01)
    said.append(f"{how} at {before / 1e9:.1f} GB: goes on {time.time() - t:.1f} s after it came back")
code = app.wait(); t = time.time() - t0
want = subprocess.check_output(f"{GEN} | sha256sum", shell=True); back = subprocess.check_output(["sha256sum", home + "/film.mov"])
print("\n".join(said)); print(f"{total / 1e9:.1f} GB in {t:.0f} s, the app ended with {code}; the same bytes: {want[:64] == back[:64]}; left over: {g.left()}")
print([l.strip()[-150:] for l in open(g.d + "/log") if "WARN" in l or "ERROR" in l][:8])
print([l.split("(", 1)[1].strip()[:90] for l in open(g.d + "/log") if "a save was cut" in l])
os.path.exists(home + "/film.mov") and os.unlink(home + "/film.mov"); g.end()
