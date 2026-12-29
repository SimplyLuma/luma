#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Many small files over a slow line. small.py PROGRAM ROUND-TRIP-MS [FOLDER-ON-A-DISK]: read in the list's order, by name and at random, made one
after another and 16 at a time; each time all bytes are compared."""
import heapq, os, sys
P, ms = sys.argv[1], float(sys.argv[2]); disk = sys.argv[3] + "/small" if len(sys.argv) > 3 else None; sys.argv = [sys.argv[0], P, "none"]
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cuts.py")).read().split("HOW = os")[0])
from concurrent.futures import ThreadPoolExecutor
class Slow(Relay):
    def run(self):
        q = []; n = 0
        while self.on:
            now = time.monotonic()
            while q and q[0][0] <= now:
                _, _, up, d = heapq.heappop(q)
                try: self.b.send(d) if up else self.peer and self.a.sendto(d, self.peer)
                except OSError: pass
            for s in select.select([self.a, self.b], [], [], max(0, min(0.2, q[0][0] - time.monotonic())) if q else 0.2)[0]:
                for _ in range(64):
                    try: d, frm = s.recvfrom(65536)
                    except OSError: break
                    if s is self.a: self.peer = frm
                    n += 1; heapq.heappush(q, (time.monotonic() + ms / 2000, n, s is self.a, d))
Relay = Slow
if disk: shutil.rmtree(disk, ignore_errors=True); os.makedirs(disk, exist_ok=True)
g = Rig(patience=20, home=disk); N = 400; os.makedirs(g.home + "/in"); want = {f"p{rnd.randrange(10**9)}-{i}": rnd.randbytes(rnd.randrange(5000, 15000)) for i in range(N)}
for n, b in want.items(): open(g.home + "/in/" + n, "wb").write(b)
g.serve(); 
def again(): g.unmount(); g.mount(); time.sleep(0.3)
bad = 0
def run(what, f, n=N):
    global bad
    t = time.time(); ok = f(); t = time.time() - t; bad += not ok; print(f"{what:32} {n / t:6.0f} a second{'' if ok else '   WRONG BYTES'}", flush=True)
rd = lambda names: all(open(g.at + "/in/" + n, "rb").read() == want[n] for n in names)
again(); run("read, as listed", lambda: rd([e.name for e in os.scandir(g.at + "/in")]))
again(); run("read, by name", lambda: rd(sorted(os.listdir(g.at + "/in"))))
again(); run("read, at random", lambda: (os.listdir(g.at + "/in"), rd(random.Random(3).sample(sorted(want), N)))[1])
def mk(d, jobs, n):
    os.mkdir(g.at + "/" + d); some = list(want.items())[:n]
    if jobs == 1: [put(f"{g.at}/{d}/{k}", b) for k, b in some]
    else:
        with ThreadPoolExecutor(jobs) as x: list(x.map(lambda kb: put(f"{g.at}/{d}/{kb[0]}", kb[1]), some))
    return all(open(f"{g.home}/{d}/{k}", "rb").read() == b for k, b in some)
again(); run("made, one after another", lambda: mk("one", 1, 100), 100)
run("made, 16 at a time", lambda: mk("many", 16, N))
g.end(); disk and shutil.rmtree(disk); sys.exit(bool(bad))
