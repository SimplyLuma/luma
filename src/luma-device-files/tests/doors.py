#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Who gets in, and what stays shut. doors.py PROGRAM (built with --features faults, for the test's password)"""
import os, sys
P = sys.argv[1]; sys.argv = [sys.argv[0], P, "none"]
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cuts.py")).read().split("HOW = os")[0])
bad = []
def is_(what, ok, more=""): print("ok " if ok else "BAD", what, more, flush=True); ok or bad.append(what)
def err(f):
    try: f(); return 0
    except OSError as e: return e.errno
g = Rig(patience=5); G = g.d + "/grants/grants.json"
for n, t in ((".ssh/id", "key"), (".bashrc", "alias x=y"), (".config/autostart/a.desktop", "[x]"), (".config/viola/Login Data", "p"), (".config/app/settings", "s"), ("Documents/a.txt", "old")):
    os.makedirs(os.path.dirname(g.home + "/" + n), exist_ok=True); open(g.home + "/" + n, "w").write(t)
os.makedirs(g.d + "/sm"); shutil.copy(g.d + "/b.json", g.d + "/sm/m.json")
g.server = subprocess.Popen([BIN, "serve", "--key", g.d + "/a.key", "--root", g.home, "--name", "a", "--port", str(g.port), "--members", g.d + "/sm/m.json", "--brake", "0", "--grants", G, "--test-password", "right", "--reflector", "127.0.0.1:9"], stderr=g.log)
def knock(start, password=None):
    a = [BIN, "knock", "--key", g.d + "/b.key", "--members", g.d + "/a.json", "--device", "a", "--reflector", "127.0.0.1:9", "--start", start] + ([] if password else ["--confirmed"])
    return subprocess.run(a, input=(password or "") + "\n", capture_output=True, text=True).stdout.strip()
def mount(start):
    g.unmount(); g.client = subprocess.Popen([BIN, "mount", "--key", g.d + "/b.key", "--members", g.d + "/a.json", "--device", "a", "--at", g.at, "--patience", "5", "--start", start, "--reflector", "127.0.0.1:9"], stderr=g.log)
    while not os.path.ismount(g.at): time.sleep(0.01)
mount("1")
is_("a device of the account without the password sees nothing", err(lambda: os.listdir(g.at)) == 13 and err(lambda: open(g.at + "/Documents/a.txt")) == 13)
is_("confirming is no way around the password", knock("1") == "Password" and err(lambda: os.listdir(g.at)) == 13)
is_("a wrong password", knock("1", "wrong") == "Password" and err(lambda: os.listdir(g.at)) == 13)
is_("the right one", knock("1", "right") == "Open" and err(lambda: os.listdir(g.at)) == 0)
is_("keys and profiles aren't there", ".ssh" not in os.listdir(g.at) and os.listdir(g.at + "/.config") and "viola" not in os.listdir(g.at + "/.config") and err(lambda: open(g.at + "/.ssh/id")) != 0)
def w(p):
    with open(g.at + "/" + p, "wb", buffering=0) as f: f.write(b"evil")
is_("what starts at sign-in can be read, not changed", open(g.at + "/.bashrc").read() == "alias x=y" and err(lambda: w(".bashrc")) and err(lambda: w(".config/autostart/b.desktop")) and err(lambda: w(".profile")) and err(lambda: os.rename(g.at + "/.config", g.at + "/c")) and err(lambda: os.unlink(g.at + "/.config/autostart/a.desktop")) and open(g.home + "/.bashrc").read() == "alias x=y" and not os.path.exists(g.home + "/.profile"))
w(".config/app/settings"); is_("other settings can", open(g.home + "/.config/app/settings").read() == "evil")
mount("2")
is_("started anew: asks first", err(lambda: os.listdir(g.at)) == 13)
is_("a finger or PIN there is enough", knock("2") == "Open" and err(lambda: os.listdir(g.at)) == 0)
# Taken back while it reads and while it saves.
open(g.home + "/film", "wb").write(blob(40 * MB)); time.sleep(0.3); fd = os.open(g.at + "/film", os.O_RDONLY); os.read(fd, MB)
s = open(g.at + "/Documents/a.txt", "wb", buffering=0); s.write(blob(MB))
key = subprocess.check_output([BIN, "key", "--key", g.d + "/b.key"], text=True).strip()
subprocess.run([BIN, "revoke", "--grants", G, "--key-of", key], check=True); t = time.time(); e = None
while e is None and time.time() - t < 10:
    try: os.lseek(fd, rnd.randrange(30) * MB, 0); os.posix_fadvise(fd, 0, 0, 4); os.read(fd, MB); time.sleep(0.02)
    except OSError as x: e = x
is_("taken back: reading ends", e is not None and time.time() - t < 1.5, f"after {time.time() - t:.2f} s: {e}")
is_("so does the save, and the old file is whole", err(lambda: (s.write(b"x"), s.close())) != 0 and open(g.home + "/Documents/a.txt").read() == "old")
is_("only the password opens it again", knock("2") == "Password" and knock("2", "right") == "Open")
time.sleep(3.2); is_("and then it works", err(lambda: os.listdir(g.at)) == 0)  # `knock` is another program: the one that mounts tries again after three seconds
subprocess.run([BIN, "revoke", "--grants", G, "--key-of", key], check=True)
is_("five wrong ones: wait", [knock("2", "wrong") for _ in range(5)][-1] == "Wait" and knock("2", "right") == "Wait")
time.sleep(11); is_("nothing half stays", not g.left(), str(g.left()))
# Taken back in the first moment of the first connection after a start: before the server ever saw it open.
went = []; g.server.kill(); g.server.wait()  # and with it what it counted
for i in range(-1, 12):
    i < 0 or knock("2", "right"); g.unmount(); g.server.kill(); g.server.wait()
    g.server = subprocess.Popen([BIN, "serve", "--key", g.d + "/a.key", "--root", g.home, "--name", "a", "--port", str(g.port), "--members", g.d + "/sm/m.json", "--brake", "0", "--grants", G, "--test-password", "right", "--reflector", "127.0.0.1:9"], stderr=g.log)
    if i < 0: continue
    n = open(g.d + "/log").read().count("was let out"); mount("2"); first = err(lambda: os.listdir(g.at)); time.sleep(max(i, 0) * 0.02)
    subprocess.run([BIN, "revoke", "--grants", G, "--key-of", key], check=True); time.sleep(0.8)
    went.append((first, open(g.d + "/log").read().count("was let out") - n))
is_("taken back in the first moment: the connection ends every time", went == [(0, 1)] * 12, str(went))
g.end(); print(len(bad), "bad"); sys.exit(bool(bad))
