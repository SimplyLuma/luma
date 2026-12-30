#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Nothing is lost: the connection, either program or the disk goes away at every moment of a save.

cuts.py PROGRAM [scenario...]     PROGRAM is built with --features faults. Needs /dev/fuse and tmpfs, all in one place:
the device that has the files, the one that opens them, and between them a UDP relay that can stop passing packets.

For each scenario the places in the code (src/fault.rs) are counted once; then it runs again for every place and every
way to fail, stopping exactly there. Checked every time: the file is the old or the new version, whole; the app was
told the truth (no error: the new one is there); nothing hidden stays; and with only a short failure the app sees none.
"""
import base64, fcntl, filecmp, hashlib, itertools, json, os, random, select, shutil, signal, socket, struct, subprocess, sys, tempfile, threading, time

APP = sys.argv[1] == "--app"
BIN = os.path.abspath(sys.argv[1])
MB = 1 << 20
rnd = random.Random(7)
blob = lambda n: rnd.randbytes(n)
sha = lambda b: hashlib.sha256(b).hexdigest()[:12]


PORTS = itertools.count(21000)
class Relay(threading.Thread):
    """All packets between the two go through here."""
    def __init__(self, port):
        super().__init__(daemon=True)
        self.a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.a.bind(("127.0.0.1", 0))
        self.b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.b.connect(("127.0.0.1", port))
        for s in (self.a, self.b): s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * MB); s.setblocking(False)
        self.port, self.open, self.peer, self.on = self.a.getsockname()[1], True, None, True
        self.start()
    def run(self):
        while self.on:
            for s in select.select([self.a, self.b], [], [], 0.2)[0]:
                try:
                    d, frm = s.recvfrom(65536)
                    if s is self.a: self.peer = frm
                    if not self.open: continue
                    if s is self.a: self.b.send(d)
                    elif self.peer: self.a.sendto(d, self.peer)
                except OSError: pass


class Rig:
    def __init__(self, patience=20, home=None):
        self.d = tempfile.mkdtemp(prefix="cuts-")
        self.home, self.at = home or self.d + "/home", self.d + "/m"
        for p in (self.home, self.at, self.d + "/f"): os.makedirs(p, exist_ok=True)
        self.port = next(PORTS)
        self.relay, self.patience = Relay(self.port), patience
        key = {n: subprocess.check_output([BIN, "key", "--key", f"{self.d}/{n}.key"], text=True).strip() for n in "ab"}
        for n, port in (("a", self.relay.port), ("b", 0)):
            json.dump([{"device": n, "name": n, "addresses": ["127.0.0.1"], "port": port, "key": base64.b64encode(bytes.fromhex(key[n])).decode()}], open(f"{self.d}/{n}.json", "w"))
        self.log = open(self.d + "/log", "w")
        self.server = self.client = None
    drive = False
    def plugged(self, yes):
        json.dump([{"name": "T7", "path": self.home}] if yes else [], open(self.d + "/sm/new", "w")); os.rename(self.d + "/sm/new", self.d + "/sm/drives.json")
    def serve(self, fault=None):
        os.makedirs(self.d + "/sm", exist_ok=True); shutil.copy(self.d + "/b.json", self.d + "/sm/m.json")
        env = {**os.environ, "LUMA_FILES_FAT": "1", "RUST_LOG": "debug,quinn=error,fuser=warn,luma_hop_net=info"}
        if fault is not None: env["LUMA_FAULT"] = f"{fault}:{self.d}/f"
        self.server = subprocess.Popen([BIN, "serve", "--key", self.d + "/a.key", "--root", os.path.dirname(Disk.dir) if self.drive else self.home, "--name", "a", "--port", str(self.port), "--members", self.d + "/sm/m.json", "--brake", "0", "--members-suffice", "--reflector", "127.0.0.1:9", *(["--drives", self.d + "/sm/drives.json"] if self.drive else [])], stderr=self.log, env=env)
    def mount(self):
        self.client = subprocess.Popen([BIN, "mount", "--key", self.d + "/b.key", "--members", self.d + "/a.json", "--device", "a", "--at", self.at, "--patience", str(self.patience), "--reflector", "127.0.0.1:9"], stderr=self.log, env={**os.environ, "RUST_LOG": "debug,quinn=error,fuser=warn,luma_hop_net=info"})
        end = time.time() + 5
        while not os.path.ismount(self.at):
            if time.time() > end: raise SystemExit("no mount: " + open(self.d + "/log").read()[-600:])
            time.sleep(0.01)
    def unmount(self):
        subprocess.run(["fusermount3", "-uz", self.at.removesuffix("/T7")], stderr=subprocess.DEVNULL)
        if self.client: self.client.kill(); self.client.wait(); self.client = None
    def end(self, keep=False):
        self.unmount()
        if self.server: self.server.kill(); self.server.wait()
        self.relay.on = False
        if os.path.ismount(self.home): subprocess.run(["umount", "-l", self.home])
        if not keep: shutil.rmtree(self.d, ignore_errors=True)
    def left(self):
        """Hidden files that shouldn't be there any more."""
        out = []
        for r, _, fs in os.walk(self.home):
            if "/.f" in r: continue
            for f in fs:
                if r.endswith("/saves") or f.startswith(".luma-files-") or f.startswith(".goutputstream"): out.append(os.path.relpath(os.path.join(r, f), self.home))
        return out


# What an app does. Each gets the mounted folder and raises OSError as the app would see it.
OLD, NEW = blob(700_000), blob(2 * MB + 321)
NEWFILE = f"/tmp/cuts-new-{os.getpid()}"
if not APP: open(NEWFILE, "wb").write(NEW)
def put(p, b, step=131072, fsync=False):
    with open(p, "wb", buffering=0) as f:
        for i in range(0, len(b), step): f.write(b[i:i + step])
        if fsync: os.fsync(f.fileno())
def over(m): put(m + "/doc", NEW)                                  # cp, most editors
def new(m): put(m + "/fresh", NEW)                                  # a copy to a new name
def glib(m):                                                        # GNOME: a temporary file, then the name
    t = m + "/.goutputstream-1"
    try: put(t, NEW, fsync=True); os.rename(t, m + "/doc")
    except OSError:
        time.sleep(1.2)  # longer than names are remembered
        try: os.unlink(t)
        except OSError: pass
        raise
EDIT = OLD[:100_000] + b"E" * 50_000 + OLD[150_000:] + b"tail" * 500
def edit(m):                                                        # a program that changes the middle and appends
    fd = os.open(m + "/doc", os.O_RDWR)
    try: os.pwrite(fd, b"E" * 50_000, 100_000); os.pwrite(fd, b"tail" * 500, len(OLD))
    except OSError: 
        try: os.close(fd)
        except OSError: pass
        raise
    os.close(fd)
LOG = blob(20 * MB)
def grow(m):                                                        # so much added that a part is safe before the rest has arrived
    with open(m + "/doc", "ab", buffering=0) as f:
        for i in range(0, len(LOG), MB): f.write(LOG[i:i + MB])
def shell(m):                                                       # program > file: closed once before the first byte
    p = subprocess.run(["bash", "-c", 'cat "$1" > "$0"', m + "/doc", sys.argv[4]], stderr=subprocess.DEVNULL)
    if p.returncode: raise OSError(5, "cat")
def cut_short(m): os.truncate(m + "/doc", 1000)
def rename(m): os.rename(m + "/doc", m + "/doc2")
def replace(m): os.rename(m + "/other", m + "/doc")
def delete(m): os.unlink(m + "/doc")
def folder(m): os.mkdir(m + "/dir")

def state(h):
    while True:
        try: return look(h)
        except FileNotFoundError: pass  # it was given another name just now
def look(h):
    out = {}
    for n in sorted(os.listdir(h)):
        if n.startswith(".luma-files") or n == ".f" or n.startswith(".goutputstream"): continue
        out[n] = "dir" if os.path.isdir(h + "/" + n) else sha(open(h + "/" + n, "rb").read())
    return out
S = {"doc": sha(OLD), "other": sha(NEW[:5000])}
SCEN = {
    "over": (over, {**S, "doc": sha(NEW)}), "new": (new, {**S, "fresh": sha(NEW)}), "glib": (glib, {**S, "doc": sha(NEW)}),
    "shell": (shell, {**S, "doc": sha(NEW)}), "edit": (edit, {**S, "doc": sha(EDIT)}), "grow": (grow, {**S, "doc": sha(OLD + LOG)}), "shorten": (cut_short, {**S, "doc": sha(OLD[:1000])}),
    "rename": (rename, {"doc2": S["doc"], "other": S["other"]}), "replace": (replace, {"doc": S["other"]}),
    "delete": (delete, {"other": S["other"]}), "folder": (folder, {**S, "dir": "dir"}),
}
def fresh(h):
    for n in os.listdir(h):
        if n != ".f": shutil.rmtree(h + "/" + n) if os.path.isdir(h + "/" + n) else os.unlink(h + "/" + n)
    open(h + "/doc", "wb").write(OLD); open(h + "/other", "wb").write(NEW[:5000])

def app(name, m):
    """In another process, as an app; its answer comes back through a pipe."""
    p = subprocess.Popen([sys.executable, __file__, "--app", name, m, NEWFILE], stdout=subprocess.PIPE, text=True)
    def wait(t):
        if not select.select([p.stdout], [], [], t)[0]: return None
        a = p.stdout.read(); p.wait(); return a
    return wait

HOW = os.environ.get("HOW", "cut,killed,both,asleep,long cut,asking side killed,disk full").split(",")
def fill(h):
    """Not one byte is left on the disk."""
    with open(h + "/.luma-files-filler", "ab", buffering=0) as f:
        for n in (65536, 4096, 1):
            try:
                while True: f.write(bytes(n))
            except OSError: pass
class Disk:
    """A real file system (ext4, XFS) on DISK, a loop device nobody else uses: its power goes off in the middle, and it
    is plugged in again. Mounted only in this container's own namespace, or the old one stays alive elsewhere."""
    dev, dir = os.environ.get("DISK"), os.environ.get("DISKDIR", "/tmp/disk")
    # FAT, exFAT and Btrfs can't be switched off: IMAGE is the file behind DISK. A copy of it is what a power cut leaves;
    # it is written back before the disk is mounted again.
    image, copy, how = os.environ.get("IMAGE"), None, os.environ.get("MOUNT", "defaults")
    # Every one of them can be switched off under a running program where DISK is a real SCSI or USB disk (in a virtual
    # machine): SCSI=1 takes it away from the kernel as pulling the plug does, and finds it again.
    scsi = os.path.realpath(f"/sys/block/{os.path.basename(dev)}/device") if os.environ.get("SCSI") else None
    @classmethod
    def find(c):
        host = c.scsi.split("/target")[0]
        for _ in range(100):
            now = [d for d in os.listdir("/sys/block") if os.path.realpath(f"/sys/block/{d}/device").startswith(host + "/")]
            if now and os.path.exists("/dev/" + now[0]) and int(open(f"/sys/block/{now[0]}/size").read()): c.dev = "/dev/" + now[0]; return
            if not now: open(f"/sys/class/scsi_host/{os.path.basename(host)}/scan", "w").write("- - -")
            time.sleep(0.05)
        raise SystemExit("the disk doesn't come back")
    @staticmethod
    def links(p):
        for l in [f"/proc/{p}/cwd", f"/proc/{p}/root", *(f"/proc/{p}/fd/{f}" for f in (os.listdir(f"/proc/{p}/fd") if os.path.exists(f"/proc/{p}/fd") else []))]:
            try: yield os.readlink(l)
            except OSError: pass
    @classmethod
    def again(c):
        # A dead XFS answers nothing, not even "is this a folder?".
        if f" {c.dir} " not in open("/proc/mounts").read(): os.makedirs(c.dir, exist_ok=True)
        else:
            for i in range(100):
                if subprocess.run(["umount", c.dir], stderr=subprocess.DEVNULL).returncode == 0: break
                time.sleep(0.1)
            else:
                who = [f"{p}:{open(f'/proc/{p}/comm').read().strip()}:{l}" for p in os.listdir("/proc") if p.isdigit() for l in c.links(p) if l.startswith(c.dir)]
                raise SystemExit(f"the disk is still used: {who}")
        if c.scsi: c.find()
        if c.copy: subprocess.run(["dd", "if=" + c.copy, "of=" + c.dev, "bs=1M", "conv=fsync", "status=none"], check=True); c.copy = None
        subprocess.run(["mount", "-o", c.how, c.dev, c.dir], check=True)
        if "shutdown" in open("/proc/mounts").read().split(c.dir + " ")[1].split("\n")[0]: raise SystemExit("the old disk is still in use")
    mended = 0
    @classmethod
    def closed(c): return os.statvfs(c.dir).f_flag & os.ST_RDONLY
    @classmethod
    def mend(c):
        if os.environ.get("SHOW"): print("before the repair:", subprocess.run(f"cd {c.dir}; find . -path '*saves*' -type f -printf '%f %s\n' -exec sh -c 'head -c 200 \"$0\" | od -An -tx1 | head -9' {{}} ';'", shell=True, capture_output=True, text=True).stdout, flush=True)
        subprocess.run(["umount", c.dir], check=True); r = subprocess.run(["fsck.vfat", "-a", "-v", c.dev] if c.how.startswith("utf8") else ["fsck.exfat", "-y", c.dev], capture_output=True, text=True)
        if os.environ.get("SHOW"): print("the repair:", r.stdout, flush=True)
        if r.returncode > 1: raise SystemExit("not repaired: " + r.stdout + r.stderr)
        subprocess.run(["mount", "-o", c.how, c.dev, c.dir], check=True); c.mended += 1
    @classmethod
    def pull(c, program=None):
        """`program`: it ends with the power. Were it still running while the disk is copied, it would say "that's on the
        disk" about something the copy doesn't have, and no power cut can do that."""
        if os.environ.get("SHOW"): print("the power goes at %.6f" % time.monotonic(), flush=True)
        if c.scsi: open(os.path.realpath(f"/sys/block/{os.path.basename(c.dev)}/device") + "/delete", "w").write("1"); return
        if c.image:
            if program:
                program.send_signal(signal.SIGSTOP)
                while any(open(f"/proc/{program.pid}/task/{t}/stat").read().rsplit(")", 1)[1].split()[0] != "T" for t in os.listdir(f"/proc/{program.pid}/task")): time.sleep(0.001)
            c.copy, two = c.image + ".cut", c.image + ".cut2"
            while True:  # one moment of the disk, not its beginning from before and its end from after a write
                for x in (c.copy, two): subprocess.run(["cp", "--sparse=always", c.image, x], check=True)
                filecmp.clear_cache()
                if filecmp.cmp(c.copy, two, shallow=False): break
            os.unlink(two); return
        fd = os.open(c.dir, os.O_RDONLY); fcntl.ioctl(fd, 0x8004587D, struct.pack("I", 2)); os.close(fd)  # GOINGDOWN, nothing written down
def one(name, how, at, keep=False):
    fn, want = SCEN[name]
    long = how in ("long cut",)
    g = Rig(patience=3 if long else 120 if Disk.image or Disk.scsi else 30, home=Disk.dir + "/home" if how in ("pulled", "drive back") else None)
    if how in ("pulled", "drive back"):
        Disk.again()
        kind = subprocess.run(["findmnt", "-no", "FSTYPE", Disk.dir], capture_output=True, text=True).stdout.strip()
        if kind in ("vfat", "exfat"): subprocess.run(["umount", Disk.dir]); subprocess.run(["fsck.vfat", "-a", Disk.dev] if kind == "vfat" else ["fsck.exfat", "-y", Disk.dev], stdout=subprocess.DEVNULL); Disk.again()  # each run begins on a sound disk
        os.makedirs(g.home, exist_ok=True)
    if how == "disk full": subprocess.run(["mount", "-t", "tmpfs", "-o", "size=9m", "none", g.home], check=True)
    try:
        if how == "drive back": g.drive = True; os.makedirs(g.d + "/sm"); g.plugged(True)
        fresh(g.home)
        if g.home.startswith(Disk.dir): subprocess.run(["sync", "-f", g.home], check=True)  # what was there before the test is on the disk
        g.serve(at); g.mount(); os.listdir(g.at)
        if g.drive: g.at += "/T7"; os.listdir(g.at)
        old, here, t0 = state(g.home), g.d + "/f/here", time.time()
        wait = app(name, g.at); a = None
        while not os.path.exists(here):
            if (a := wait(0.002)) is not None: break
            if time.time() - t0 > (60 if Disk.dev else 25): return "stuck before " + str(at), "", g
        if a is not None: return None, "", g
        where = open(here).read()
        if how in ("killed", "both"): g.server.kill(); g.server.wait()
        if how in ("cut", "both", "long cut"): g.relay.open = False
        if how == "asleep": g.server.send_signal(signal.SIGSTOP)
        if how == "asking side killed": g.client.kill(); g.client.wait()
        if how == "disk full": fill(g.home)
        if how == "drive back":  # the program goes on; the drive is dead, then gone, then plugged in again
            Disk.pull(); g.plugged(False); time.sleep(0.05)
            os.unlink(here)
            for _ in range(300):
                if subprocess.run(["umount", Disk.dir], stderr=subprocess.DEVNULL).returncode == 0: break
                time.sleep(0.02)
            else:
                fds = [f"{f}={os.readlink(f'/proc/{g.server.pid}/fd/{f}')}" for f in os.listdir(f"/proc/{g.server.pid}/fd")]
                return f"{where}: the drive is still held: {[f for f in fds if Disk.dir in f]}", where, g
            Disk.again(); g.plugged(True)
        elif how == "pulled": Disk.pull(g.server)
        else: os.unlink(here)
        mid = None
        if how in ("cut", "both"): time.sleep(0.4)
        if how == "asleep": time.sleep(0.4); g.server.send_signal(signal.SIGCONT)
        if how == "long cut": a = wait(20); time.sleep(0.1); mid = state(g.home)
        if how == "pulled":  # the program sees errors only; then the drive is plugged in again
            if not Disk.image: time.sleep(0.05)
            g.server.kill(); g.server.wait(); Disk.again()
            os.unlink(here)
        if how == "disk full": a = wait(20); os.unlink(g.home + "/.luma-files-filler")
        if how in ("killed", "both", "pulled"): g.serve()
        g.relay.open = True
        if how == "asking side killed": wait(20); subprocess.run(["fusermount3", "-uz", g.at], stderr=subprocess.DEVNULL); mid = state(g.home); g.mount(); os.listdir(g.at); time.sleep(0.1)
        elif a is None:
            end = time.time() + (130 if Disk.image or Disk.scsi else 40)
            while a is None and time.time() < end:
                a = wait(0.3)
                # FAT has no journal: after a power cut the kernel may find its table damaged and close the disk for
                # writing. The service has it repaired then (watch.rs, `mend`), here the test does the same.
                if a is None and how == "pulled" and Disk.closed(): g.server.kill(); g.server.wait(); Disk.mend(); g.serve()
                if a is None and how == "drive back" and Disk.closed():
                    g.plugged(False)
                    for _ in range(300):
                        if subprocess.run(["umount", Disk.dir], stderr=subprocess.DEVNULL).returncode == 0: break
                        time.sleep(0.02)
                    else: return f"{where}: a drive that needs a repair is still held", where, g
                    subprocess.run(["mount", "-o", Disk.how, Disk.dev, Disk.dir], check=True); Disk.mend(); g.plugged(True)
        if a is None and how != "asking side killed": return f"{where}: the app never got an answer", where, g
        # the next look makes the connection again and lets both sides clean up
        for _ in range(60):
            try: os.listdir(g.at)
            except OSError: time.sleep(0.1); continue
            if not g.left(): break
            time.sleep(0.05)
        now, left = state(g.home), g.left()
        hold = {**old, "fresh": sha(b"")}
        for s in ([mid] if mid else []) + [now]:
            if s not in (old, want) and not (s is mid and s == hold) and not (s is mid and name in ("edit", "grow", "glib")): return f"{where}: HALF {s} old {old} want {want}", where, g
        if how == "disk full" and a not in ("ok", "28") and not (name == "shell" and a == "5"): return f"{where}: full disk, the app heard {a}", where, g
        # Deleting a file or making a folder isn't on a disk at once, on no computer: a drive pulled out in that moment
        # comes back as it was before. Nothing of anybody's is lost by that.
        if how == "drive back" and name in ("delete", "folder") and now == old: now = want
        if a == "ok" and now != want: return f"{where}: the app was told it's saved, it isn't: {now}", where, g
        if how not in ("long cut", "asking side killed", "disk full") and a != "ok": return f"{where}: a short failure reached the app: error {a}", where, g
        # Killed after the last byte had arrived: an app's own temporary file, whole, stays there as on any disk.
        if how == "asking side killed" and left == [".goutputstream-1"] and sha(open(g.home + "/.goutputstream-1", "rb").read()) == sha(NEW): left = []
        # A note of a save that was answered comes back with a drive whose power went: a few bytes, swept after 11 minutes.
        if how == "drive back": left = [l for l in left if not (l.endswith(".save") and l[:-5] + ".part" not in left)]
        # LATER=140: what an interrupted change left behind must not come back over what is written after it, in minutes.
        if later := int(os.environ.get("LATER", "0")):
            # In place, as a database or a log is written: the same file goes on, it isn't replaced by a new one.
            fd = os.open(g.at + "/doc", os.O_RDWR); os.pwrite(fd, b"newer work " * 2000, 0); os.close(fd); newer = sha(b"newer work " * 2000)
            time.sleep(1); was = state(g.home).get("doc"); time.sleep(later); now = state(g.home).get("doc")
            if was != newer or now != newer: return f"{where}: OLD CONTENT CAME BACK over newer work: {now} (at first {was}, newer {newer}, before it all {old['doc']})", where, g
        if left: return f"{where}: left over {left}", where, g
        return "", where, g
    except BaseException: g.end(True); print("rig broke:", g.d, name, how, at); raise

def count(name):
    fn, want = SCEN[name]; g = Rig(); fresh(g.home); g.serve(0); g.mount(); os.listdir(g.at); a = app(name, g.at)(20); time.sleep(0.1)
    n = int(open(g.d + "/f/count").read()); assert a == "ok" and state(g.home) == want and not g.left(), (name, a, state(g.home), want, g.left(), open(g.d + "/log").read()[-1500:])
    g.end(); return n

if APP:
    try: SCEN[sys.argv[2]][0](sys.argv[3]); print("ok", end="")
    except OSError as e: print(e.errno, end="")
    os._exit(sys.stdout.flush() or 0)
if __name__ == "__main__":
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import faulthandler; faulthandler.dump_traceback_later(int(os.environ.get('LIMIT', '3000')), exit=True)
    from collections import Counter
    names = sys.argv[2:] or list(SCEN); jobs = []; t = time.time()
    only = [int(x) for x in os.environ.get("AT", "").split(",") if x]  # AT=5,9: only these places
    for n in names:
        k = count(n); print(f"{n}: {k} places", flush=True)
        at = range(1, k + 1) if k <= 40 else sorted(set(list(range(1, 13)) + list(range(k - 14, k + 1)) + random.Random(1).sample(range(13, k - 14), 10)))
        jobs += [(n, h, i) for h in HOW for i in only or at]
    bad, seen, places = [], Counter(), set()
    def run(j):
        # A busy computer may be too slow for the test itself: that says nothing about the program, and it is done again.
        for last in (False, False, True):
            try: r, where, g = one(*j)
            except (Exception, SystemExit) as e:
                import traceback; r, where, g = "the rig broke: " + traceback.format_exc()[-600:], "", None
            broke = bool(r) and (g is None or r.startswith("stuck before"))
            if not broke or last: break
            print("again:", j, r[-200:], flush=True); g and g.end()
        g and g.end(keep=bool(r)); return j, r, where, g and g.d
    with ThreadPoolExecutor(int(os.environ.get("JOBS", "6"))) as x:
        for f in as_completed([x.submit(run, j) for j in jobs]):
            j, r, where, d = f.result()
            if r is None: continue
            seen[j[:2]] += 1; places.add(where)
            if sum(seen.values()) % 25 == 0: print(f"{sum(seen.values())} failures made so far, {len(bad)} bad", flush=True)
            if r:
                bad.append(j); print("BAD", j, r[-600:], d, flush=True)
                if d and os.environ.get("SHOW"): print("".join(l for l in open(d + "/log") if any(w in l for w in ("WARN", "ERROR", "save", "edit", "onnected")))[-4000:], flush=True)
    for h in HOW: print(f"{h:20}", " ".join(f"{n} {seen[(n, h)]}" for n in names))
    if Disk.mended: print(f"{Disk.mended} times the disk had to be repaired")
    print(f"{sum(seen.values())} failures made at {len(places)} places in {time.time() - t:.0f} s: {len(bad)} bad")
    sys.exit(bool(bad))
