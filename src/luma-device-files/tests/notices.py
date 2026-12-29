#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""What changes on the other device is told to programs here by inotify, as anything else is; and a save that is begun
while the other device is away waits for it. notices.py PROGRAM"""
import ctypes, os, select, struct, sys, threading
P = sys.argv[1]; sys.argv = [sys.argv[0], P, "none"]
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cuts.py")).read().split("HOW = os")[0])
bad = []
def is_(what, ok, more=""): print("ok " if ok else "BAD", what, more if not ok else "", flush=True); ok or bad.append(what)
libc = ctypes.CDLL(None, use_errno=True)
NAMES = {0x2: "modify", 0x4: "attrib", 0x8: "written", 0x40: "from", 0x80: "to", 0x100: "new", 0x200: "gone"}
class Ear:
    def __init__(self, d): self.fd = libc.inotify_init1(0o2000000 | 0o4000); assert libc.inotify_add_watch(self.fd, d.encode(), 0x3CE) > 0
    def heard(self, t=1.5):
        out, end = [], time.time() + t
        while (left := end - time.time()) > 0:
            if not select.select([self.fd], [], [], left)[0]: break
            b, i = os.read(self.fd, 65536), 0
            while i < len(b):
                _, m, _, n = struct.unpack_from("iIII", b, i); out.append((NAMES.get(m & 0xFFF, hex(m)), b[i + 16:i + 16 + n].rstrip(b"\0").decode())); i += 16 + n
        return out
g = Rig(patience=30); D = g.home + "/d"
os.makedirs(D + "/sub"); [open(f"{D}/{n}", "w").write(n * 10) for n in "abcd"]
g.serve(); g.mount(); os.listdir(g.at); M = g.at + "/d"; os.listdir(M); [os.stat(f"{M}/{n}") for n in "abcd"]; time.sleep(0.5)
e = Ear(M)
def says(what, do, want):
    do(); h = e.heard(); is_(what, set(h) == want, h)
def put(n, t): open(f"{D}/{n}", "w").write(t)
put("new", "x"); h = e.heard(); is_("a new file", h[0] == ("new", "new") and {n for _, n in h} == {"new"}, h)
is_("it can be read", open(M + "/new").read() == "x")
says("a file written again", lambda: put("a", "other"), {("written", "a")})
is_("its new content", open(M + "/a").read() == "other")
says("deleted", lambda: os.unlink(D + "/b"), {("gone", "b")})
is_("and not there", not os.path.exists(M + "/b") and "b" not in os.listdir(M))
says("renamed", lambda: os.rename(D + "/c", D + "/c2"), {("gone", "c"), ("new", "c2")})
os.mkdir(D + "/f"); h = e.heard(); is_("a new folder", [n for _, n in h] == ["f"] and os.path.isdir(M + "/f"), h)
os.rmdir(D + "/f"); h = e.heard(); is_("a folder that goes", [n for _, n in h] == ["f"] and not os.path.exists(M + "/f"), h)
os.chmod(D + "/d", 0o400); h = e.heard(); is_("only its rights", {n for _, n in h} == {"d"} and os.stat(M + "/d").st_mode & 0o777 == 0o400, h)
os.chmod(D + "/d", 0o600); e.heard()
os.symlink("a", D + "/l"); h = e.heard(); is_("a link", h == [("new", "l")] and os.readlink(M + "/l") == "a", h)
before = sorted(os.listdir(D)); n0 = {n: open(f"{D}/{n}").read() for n in before if os.path.isfile(f"{D}/{n}")}
open(M + "/mine", "w").write("from here"); h = e.heard(); is_("what is done here is told once", h.count(("new", "mine")) == 1 and h.count(("written", "mine")) == 1 and not any(w == "gone" for w, _ in h), h)
os.unlink(M + "/mine"); h = e.heard(); is_("also a deletion", h == [("gone", "mine")], h)
is_("and nothing there was touched by a notice", sorted(os.listdir(D)) == before and n0 == {n: open(f"{D}/{n}").read() for n in n0})
t = time.time(); [put(f"many{i}", "m") for i in range(300)]; h = e.heard(4); is_("three hundred at once", len({n for w, n in h if w == "new"}) == 300, len(h))
# A program that writes all the time
stop = time.time() + 2; k = 0
while time.time() < stop: put("busy", str(k)); k += 1
h = e.heard(1); is_("a file that is written all the time is told of a few times a second", 1 <= len(h) < 60, (k, len(h)))
# The line goes, things change, the line comes back
g.relay.open = False; time.sleep(11); put("while away", "1"); os.unlink(D + "/many1"); t = time.time()
is_("away: what was known is still there, at once", os.path.exists(M + "/a") and os.path.exists(M + "/d"), "")
is_("in less than three seconds", time.time() - t < 3.5, time.time() - t)
got = {}
def save():
    t = time.time()
    try:
        with open(M + "/a", "r+") as f: f.seek(0); f.write("saved while away"); f.truncate()
        got["r"] = "ok"
    except OSError as x: got["r"] = x
    got["t"] = time.time() - t
s = threading.Thread(target=save); s.start()
t = time.time()
try: open(M + "/many7").read(); r = "read"
except OSError as x: r = x.errno
is_("who reads first after the line has gone waits ten seconds at most", r in (5, 113) and time.time() - t < 14, (r, time.time() - t)); t = time.time()
try: open(M + "/many8").read(); r = "read"
except OSError as x: r = x.errno
is_("after that reading fails soon", r in (5, 113) and time.time() - t < 3, (r, time.time() - t))
time.sleep(1); is_("the save waits", "r" not in got, got)
g.relay.open = True; s.join(15); is_("and is there when the line is back", got.get("r") == "ok" and open(D + "/a").read() == "saved while away", got)
h = e.heard(3); is_("what changed meanwhile is told, and nothing else", ("new", "while away") in h and ("gone", "many1") in h and {n for _, n in h} <= {"while away", "many1", "a", ""} and len(h) < 9, (len(h), h[:9]))
g.relay.open = False; time.sleep(11); s = threading.Thread(target=save); got.clear(); s.start(); s.join(60); is_("away for good: the app hears it", getattr(got.get("r"), "errno", 0) == 113 and 25 < got["t"] < 40, got)
g.relay.open = True; time.sleep(1); save(); is_("saving again works", got["r"] == "ok", got)
if bad: print("".join(l for l in open(g.d + "/log") if any(w in l for w in ("nobody told", "notice", "onnected", "folder", "no answer", "connect:", "save")))[-9000:])
g.end(bool(bad)); print("bad:", bad); sys.exit(bool(bad))
