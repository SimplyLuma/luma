#!/usr/bin/python3
# reap.py CMD...: run CMD as a child subreaper inside app-menus-insets-rig.
# The container PID 1 is `sleep infinity`, which never reaps: services that a
# run leaves behind (bus-activated xdg-desktop-portal, gvfsd, goa, evolution,
# dconf, at-spi, glycin loaders, the forked fixture system bus) reparent to it
# and stay as zombies, about 25 per capture run, until pids.max (2048) stops
# fork(). As subreaper this process adopts them, reaps them during the run,
# then stops and reaps whatever is still alive when CMD ends.
import ctypes, os, signal, sys, time
PR_SET_CHILD_SUBREAPER = 36
if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
    sys.exit("reap.py: prctl failed")
main = os.fork()
if main == 0:
    os.execvp(sys.argv[1], sys.argv[1:])
for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(s, lambda n, f: os.kill(main, n))
rc = None
while rc is None:
    pid, status = os.wait()
    if pid == main:
        rc = os.waitstatus_to_exitcode(status)
def children():
    me = str(os.getpid()); out = []
    for p in os.listdir("/proc"):
        if not p.isdigit(): continue
        try:
            with open(f"/proc/{p}/stat") as f: st = f.read().rsplit(")", 1)[1].split()
        except OSError: continue
        if st[1] == me and st[0] != "Z": out.append(int(p))
    return out
left = 0
for sig, pause in ((signal.SIGTERM, 2), (signal.SIGKILL, 1), (signal.SIGKILL, 1)):
    kids = children()
    if not kids: break
    left = max(left, len(kids))
    for p in kids:
        try: os.kill(p, sig)
        except ProcessLookupError: pass
    end = time.time() + pause
    while time.time() < end:
        try:
            if os.waitpid(-1, os.WNOHANG) == (0, 0): time.sleep(0.1)
        except ChildProcessError: break
while True:
    try: os.waitpid(-1, 0)
    except ChildProcessError: break
if left: print(f"reap.py: stopped {left} leftover processes", file=sys.stderr)
sys.exit(rc if rc >= 0 else 128 - rc)
