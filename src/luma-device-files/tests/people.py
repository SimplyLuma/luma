#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""What people and viruses do. people.py PROGRAM"""
import os, sys, time
sys.argv = [sys.argv[0], sys.argv[1], "none"]
exec(open(os.path.join(os.path.dirname(__file__), "cuts.py")).read().split("# What an app does.")[0])
bad = []
def is_(what, ok, more=""): print("ok " if ok else "BAD", what, more, flush=True); ok or bad.append(what)
def enc(p):
    with open(p, "wb", buffering=0) as f: f.write(b"ENCRYPTED")
def tree(h): return {os.path.relpath(os.path.join(r, f), h): open(os.path.join(r, f), "rb").read() for r, _, fs in os.walk(h) if ".luma-files" not in r for f in fs}

# A virus on the opening device: stopped at 300, everything back with one call, also edits in place and renames over files.
g = Rig(patience=5); os.makedirs(g.home + "/fam")
for i in range(1000): open(f"{g.home}/fam/{i}.jpg", "wb").write(b"photo %d " % i * 50)
open(g.home + "/big.db", "wb").write(blob(3 * MB)); was = tree(g.home)
g.serve(); g.server.kill(); g.server.wait()
env = {**os.environ}; g.server = subprocess.Popen([BIN, "serve", "--key", g.d + "/a.key", "--root", g.home, "--name", "a", "--port", str(g.port), "--members", g.d + "/sm/m.json", "--brake", "300", "--members-suffice", "--reflector", "127.0.0.1:9"], stderr=g.log, env=env)
g.mount(); changed = refused = 0; t0 = time.time()
for n, f in enumerate(sorted(os.listdir(g.at + "/fam"))):
    p = g.at + "/fam/" + f
    try:
        if n % 4 == 0: enc(p)
        elif n % 4 == 1: enc(p + ".locked"); os.unlink(p)
        elif n % 4 == 2: fd = os.open(p, os.O_RDWR); os.pwrite(fd, b"ENCRYPTED", 3); os.close(fd)
        else: enc(p + ".x"); os.rename(p + ".x", p)
        changed += 1
    except OSError: refused += 1
    if n % 200 == 199: print(f"   {n + 1} files after {time.time() - t0:.1f} s, refused {refused}", flush=True)
is_("a virus is stopped", changed <= 310 and refused >= 680, f"changed {changed}, refused {refused}")
is_("the kept versions can't be seen or reached from there", not [x for x in os.listdir(g.at) if "luma" in x] and not os.path.exists(g.at + "/.luma-files-kept/log.jsonl"))
# Meanwhile somebody here worked on one of the changed files, and on nothing else.
time.sleep(1.1); mine = sorted(os.listdir(g.home + "/fam"))[0]; open(g.home + "/fam/" + mine, "wb").write(b"my own work"); was["fam/" + mine] = b"my own work"
look = subprocess.run([BIN, "undo", "--look", "--root", g.home], capture_output=True, text=True).stdout
t = time.time(); out = subprocess.run([BIN, "undo", "--root", g.home], capture_output=True, text=True); t = time.time() - t
now = {k: v for k, v in tree(g.home).items() if not k.endswith((".locked", ".x"))}
wrong = [k for k in was if now.get(k) != was[k]]
is_("the list before says the same as what is done then", look == out.stdout and json.loads(look)["left"] == ["fam/" + mine], look.strip()[:200])
is_("what the virus made is gone from there", not [k for k in tree(g.home) if k.endswith((".locked", ".x"))])
is_("everything put back,"+" also to the one here who worked on", not wrong, f"{out.stdout.strip()} in {1000 * t:.0f} ms, wrong {wrong[:3]} {out.stderr[-200:]}")
g.end()

# Two devices, one file: nobody's work is overwritten.
g = Rig(patience=5); open(g.home + "/report.odt", "wb").write(b"old"); g.serve(); g.mount()
f = open(g.at + "/report.odt", "wb", buffering=0); f.write(b"mine" * 1000); time.sleep(0.1)
open(g.home + "/report.odt", "wb").write(b"theirs"); f.close(); time.sleep(0.2)
x = {k: v[:6] for k, v in tree(g.home).items()}
is_("both versions are there", x == {"report.odt": b"theirs", "report (from another device).odt": b"minemi"}, str(x))
# Seen here soon after it was made there.
open(g.home + "/new.txt", "w").write("n"); t = time.time(); os.listdir(g.at)
while not os.path.exists(g.at + "/new.txt") and time.time() - t < 5: time.sleep(0.01)
is_("a file made there is here", time.time() - t < 1.5, f"{time.time() - t:.2f} s")

# Taken out of the account while it reads and while it saves.
open(g.home + "/film", "wb").write(blob(40 * MB)); fd = os.open(g.at + "/film", os.O_RDONLY); os.read(fd, MB)
s = open(g.at + "/half", "wb", buffering=0); s.write(blob(MB)); json.dump([], open(g.d + "/sm/new", "w")); os.rename(g.d + "/sm/new", g.d + "/sm/m.json"); t = time.time(); e = None
while e is None and time.time() - t < 10:
    try: os.lseek(fd, rnd.randrange(30) * MB, 0); os.posix_fadvise(fd, 0, 0, 4); os.read(fd, MB); time.sleep(0.02)
    except OSError as x: e = x
is_("reading ends at once", e is not None and time.time() - t < 1.5, f"{time.time() - t:.2f} s: {e}")
try: s.write(b"x"); s.close(); r = "saved?!"
except OSError as x: r = str(x)
is_("so does saving", "saved" not in r, r)
time.sleep(1.5)  # names are remembered for a second
try: os.stat(g.at + "/report.odt"); r = "still open"
except OSError as x: r = str(x)
is_("and it can't come back", r != "still open", r)
time.sleep(11); is_("nothing half stays there", "half" not in tree(g.home) and not g.left(), str(g.left()))

g.end(); print(len(bad), "bad"); sys.exit(bool(bad))
