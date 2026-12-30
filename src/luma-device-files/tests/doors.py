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
for n, t in ((".ssh/id", "key"), (".bashrc", "alias x=y"), (".config/autostart/a.desktop", "[x]"), (".config/viola/Login Data", "p"), (".config/app/settings", "s"), ("Documents/a.txt", "old"), ("Copy/a.txt", "c"), ("Copy/.ssh/id", "key"), ("Copy/.bashrc", "alias z=y")):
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
is_("nothing with a dot at the top of the home is there", not [n for n in os.listdir(g.at) if n[0] == "."] and all(err(lambda: open(g.at + "/" + n)) == 2 for n in (".ssh/id", ".bashrc", ".config/viola/Login Data", ".config/app/settings")) and err(lambda: os.listdir(g.at + "/.config")) == 2)
def w(p):
    with open(g.at + "/" + p, "wb", buffering=0) as f: f.write(b"evil")
is_("nor can it be made or taken away", all(err(lambda: w(n)) for n in (".bashrc", ".profile", ".config/autostart/b.desktop", ".new", "bin/ls", "Copy/.bashrc")) and all(err(lambda: os.mkdir(g.at + "/" + n)) == 1 for n in (".bashrc.d", ".config", ".ssh", "bin", "Documents/.ssh")) and err(lambda: os.rename(g.at + "/Documents", g.at + "/.config")) and err(lambda: os.unlink(g.at + "/.bashrc"))
    and open(g.home + "/.bashrc").read() == "alias x=y" and not os.path.exists(g.home + "/bin") and not os.path.exists(g.home + "/.new"))
is_("the same in a copy of a home", sorted(os.listdir(g.at + "/Copy")) == [".bashrc", "a.txt"] and err(lambda: open(g.at + "/Copy/.ssh/id")) == 2 and open(g.at + "/Copy/.bashrc").read() == "alias z=y")
w("top.txt"); os.replace(g.at + "/top.txt", g.at + "/Documents/top.txt"); w(".goutputstream-AB12CD"); os.replace(g.at + "/.goutputstream-AB12CD", g.at + "/top.txt")
is_("an app saves at the top as anywhere", open(g.home + "/top.txt").read() == "evil")
# Links, as they are there: none leads to a file of this computer.
os.makedirs(g.home + "/L"); [os.symlink(t, g.home + "/L/" + n) for n, t in (("good", "../Documents/a.txt"), ("up", ".."), ("out", "../../../etc/hostname"), ("abs", "/etc/hostname"), ("round", "up/../../../../../../../../etc/hostname"))]
until = time.time() + 5
while time.time() < until and "L" not in os.listdir(g.at): time.sleep(0.1)
is_("a link leads inside or nowhere", open(g.at + "/L/good").read() == "old" and all(err(lambda: open(g.at + "/L/" + n)) for n in ("out", "abs", "round")), str([err(lambda: open(g.at + "/L/" + n)) for n in ("good", "out", "abs", "round")]))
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
# More than anybody changes in a minute: the password again, and on it goes. Deleting doesn't count.
g.unmount(); g.server.kill(); g.server.wait(); os.makedirs(g.home + "/P"); [open(f"{g.home}/P/{i}.jpg", "w").write("photo") for i in range(60)]
g.server = subprocess.Popen([BIN, "serve", "--key", g.d + "/a.key", "--root", g.home, "--name", "a", "--port", str(g.port), "--members", g.d + "/sm/m.json", "--brake", "10", "--grants", G, "--test-password", "right", "--reflector", "127.0.0.1:9"], stderr=g.log)
knock("2", "right"); mount("2"); before = err(lambda: os.listdir(g.at))
is_("forty photos deleted at once: nothing stops that", before == 0 and [err(lambda: os.unlink(f"{g.at}/P/{i}.jpg")) for i in range(40)] == [0] * 40)
def over(i):
    with open(f"{g.at}/P/{i}.jpg", "r+b", buffering=0) as f: f.write(b"X")
e = [err(lambda: over(i)) for i in range(40, 52)]
is_("ten changed, no more", e[:10] == [0] * 10 and all(e[10:]) and open(g.home + "/P/51.jpg").read() == "photo", str(e))
time.sleep(1); is_("then it is out", err(lambda: os.listdir(g.at)) == 13 and knock("2") == "Password")
is_("the password lets it in", knock("2", "right") == "Open"); time.sleep(3.2)
is_("and it goes on", [err(lambda: over(i)) for i in range(51, 60)] == [0] * 9 and open(g.home + "/P/51.jpg").read() == "Xhoto")
g.end(); print(len(bad), "bad"); sys.exit(bool(bad))
