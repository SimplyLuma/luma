#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Two computers with their real service: the switch, the real password check, a restart, taking back.

session.py PROGRAM LUMA_HOP_AUTH_SOURCE      as root, in a container of its own: it makes the accounts maya and sam.
AWAY=TYPE,TYPE (needs NET_ADMIN and nft): each computer behind a router of its own (port, symmetric), and only that they reach
each other; REFLECTOR is luma-hop-rendezvous. DELAY=MS and RATE=TC_RATE make the line between them long and thin.
Real: luma-device-files as it is installed (setgid, no test options), luma-hop-auth with PAM and /etc/shadow, D-Bus.
Stand-ins: Connect (the list and the offers, here in this file) and polkit (its answer is decided by the test).
"""
import base64, glob, grp, json, os, pwd, shutil, subprocess, sys, threading, time
BIN, AUTH = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
if len(sys.argv) > 3 and sys.argv[3] == "--fakes":  # one stand-in Connect or polkit on the bus given
    from gi.repository import Gio, GLib
    who, folder = sys.argv[4], sys.argv[5]
    if who == "notices":  # the screen: writes down what is said, and presses the button when `answer` is there
        name, path, iface = "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications"
        xml = '<method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="in"/><arg type="a{sv}" direction="in"/><arg type="i" direction="in"/><arg type="u" direction="out"/></method><signal name="ActionInvoked"><arg type="u"/><arg type="s"/></signal>'
        def call(method, args):
            open(folder + "/told", "a").write(args[3] + "\n")
            if os.path.exists(folder + "/answer"): GLib.timeout_add(300, lambda: bus.emit_signal(None, path, iface, "ActionInvoked", GLib.Variant("(us)", (7, args[5][0]))) and False)
            return GLib.Variant("(u)", (7,))
    elif who == "polkit":
        name, path, iface = "org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority", "org.freedesktop.PolicyKit1.Authority"
        xml = '<method name="CheckAuthorization"><arg type="(sa{sv})" direction="in"/><arg type="s" direction="in"/><arg type="a{ss}" direction="in"/><arg type="u" direction="in"/><arg type="s" direction="in"/><arg type="(bba{ss})" direction="out"/></method>'
        def call(method, args):
            open(folder + "/asked", "a").write(args[1] + "\n"); return GLib.Variant("((bba{ss}))", ((os.path.exists(folder + "/person"), False, {}),))
    else:
        name, path, iface = "org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1", "org.projectluma.ConnectSync1"
        xml = '<method name="ListDevices"><arg type="s" direction="out"/></method><method name="FilesPeers"><arg type="s" direction="out"/></method><method name="PublishFilesOffer"><arg type="u" direction="in"/><arg type="ay" direction="in"/><arg type="b" direction="in"/><arg type="s" direction="out"/></method><method name="WithdrawFilesOffer"/><signal name="FilesPeersChanged"/>'
        def read(f, d):
            try: return json.load(open(folder + "/" + f))
            except OSError: return d
        def call(method, args):
            if method == "ListDevices": return GLib.Variant("(s)", (json.dumps([{**m, "this_device": m["device"] == who} for m in read("members", [])]),))
            if method == "FilesPeers": return GLib.Variant("(s)", (json.dumps([o for m in read("members", []) if m["device"] != who for o in [read("offer." + m["device"], None)] if o]),))
            f = folder + "/offer." + who
            if method == "WithdrawFilesOffer": os.path.exists(f) and os.unlink(f); return None
            json.dump({"device": who, "name": who.title() + "'s PC", "addresses": ["127.0.0.1"], "port": args[0], "key": base64.b64encode(bytes(args[1])).decode(), "shares": base64.b64encode(bytes([args[2]])).decode(), "same_network": not os.path.exists(folder + "/away")}, open(f + ".new", "w")); os.rename(f + ".new", f)
            return GLib.Variant("(s)", ("published",))
    bus = Gio.DBusConnection.new_for_address_sync(sys.argv[6], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
    def on(c, sender, p, i, method, args, inv):
        if method == "PublishFilesOffer" and os.path.exists(folder + "/offline"):  # Connect's server isn't in reach: its answer takes time
            open(f"{folder}/trying.{who}", "w").close()
            return GLib.timeout_add(12000, lambda: os.unlink(f"{folder}/trying.{who}") or inv.return_dbus_error(name + ".Error.Offline", "Can't reach Luma's server.") and False)
        inv.return_value(call(method, args.unpack()))
    bus.register_object(path, Gio.DBusNodeInfo.new_for_xml(f'<node><interface name="{iface}">{xml}</interface></node>').interfaces[0], on, None, None)
    Gio.bus_own_name_on_connection(bus, name, 0, None, None)
    if who not in ("polkit", "notices"):  # the account's room on Connect's live relay: one file for each message
        said = set()
        def room(c, sender, p, i, method, args, inv):
            if method == "Join": return inv.return_value(GLib.Variant("(s)", ('{"room":"r"}',)))
            f = f"{folder}/room.{time.monotonic_ns()}.{who}"; open(f + ".new", "wb").write(bytes(args.unpack()[1])); os.rename(f + ".new", f); inv.return_value(None)
        def hear():
            for f in sorted(f for f in os.listdir(folder) if f.startswith("room.") and not f.endswith(".new") and f not in said):
                said.add(f); b = open(folder + "/" + f, "rb").read()
                if not f.endswith("." + who): bus.emit_signal(None, "/org/projectluma/Coedit1", "org.projectluma.Coedit1", "Message", GLib.Variant("(says)", ("signals", b, f.split(".")[-1])))
            return True
        bus.register_object("/org/projectluma/Coedit1", Gio.DBusNodeInfo.new_for_xml('<node><interface name="org.projectluma.Coedit1"><method name="Join"><arg type="s" direction="in"/><arg type="s" direction="out"/></method><method name="Send"><arg type="s" direction="in"/><arg type="ay" direction="in"/></method></interface></node>').interfaces[0], room, None, None)
        if os.path.exists(folder + "/away"): Gio.bus_own_name_on_connection(bus, "org.projectluma.Coedit1", 0, None, None); GLib.timeout_add(50, hear)
        # the push that a zone changed
        last = [None]
        def look():
            now = sorted((f, os.stat(folder + "/" + f).st_mtime_ns) for f in os.listdir(folder) if f.startswith(("offer.", "members")) and not f.endswith(".new"))
            if last[0] is not None and now != last[0]: bus.emit_signal(None, path, iface, "FilesPeersChanged", None)
            last[0] = now; return True
        GLib.timeout_add(100, look)
    GLib.MainLoop().run()

bad = []; T0 = time.time()
def is_(what, ok, more=""): print("ok " if ok else "BAD", f"{time.time() - T0:5.0f} s", what, "" if ok else f"[{time.monotonic():.1f}] {more}", flush=True); ok or bad.append(what)
def sh(*a, **k): return subprocess.run(a, capture_output=True, text=True, **k)
def until(f, t=15):
    end = time.time() + t
    while time.time() < end:
        try:
            if (r := f()): return r
        except OSError: pass
        time.sleep(0.1)
T = "/tmp/two"; shutil.rmtree(T, ignore_errors=True); os.makedirs(T + "/net"); os.chmod(T, 0o755); os.chmod(T + "/net", 0o777)
for g in ("luma-device-files", "luma-hop"): sh("groupadd", "-r", g)
ME = T + "/session.py"; shutil.copy(__file__, ME); os.chmod(ME, 0o644)
PROG = T + "/luma-device-files"; shutil.copy(BIN, PROG); os.chown(PROG, 0, grp.getgrnam("luma-device-files").gr_gid); os.chmod(PROG, 0o2755)
open("/etc/pam.d/luma-hop", "w").write("auth required pam_unix.so nodelay\naccount required pam_unix.so\n")
AWAY = [x for x in os.environ.get("AWAY", "").split(",") if x]
def nets():
    """net: the world, 203.0.113.0/24, with the reflector at .10. r1, r2: the routers. maya, sam: the computers behind them."""
    def ip(*a): r = sh("ip", *a); assert r.returncode == 0, (a, r.stderr)
    def on(ns, *a, **k): r = sh("ip", "netns", "exec", ns, *a, **k); assert r.returncode == 0, (a, r.stderr)
    sh("mount", "-o", "remount,rw", "/proc/sys")
    for n in ("net", "r1", "r2", "maya", "sam"): ip("netns", "add", n); on(n, "ip", "link", "set", "lo", "up")
    on("net", "ip", "link", "add", "br0", "type", "bridge"); on("net", "ip", "link", "set", "br0", "up"); on("net", "ip", "addr", "add", "203.0.113.10/24", "dev", "br0"); on("net", "ip", "addr", "add", "203.0.113.11/24", "dev", "br0")
    for i, (r, c, kind) in enumerate((("r1", "maya", AWAY[0]), ("r2", "sam", AWAY[1])), 1):
        ip("link", "add", "w" + r, "netns", "net", "type", "veth", "peer", "name", "wan", "netns", r); ip("link", "add", "lan", "netns", r, "type", "veth", "peer", "name", "eth0", "netns", c)
        on("net", "ip", "link", "set", "w" + r, "master", "br0", "up")
        on(r, "ip", "addr", "add", f"203.0.113.{i}/24", "dev", "wan"); on(r, "ip", "addr", "add", f"10.{i}.0.1/24", "dev", "lan"); on(r, "ip", "link", "set", "wan", "up"); on(r, "ip", "link", "set", "lan", "up")
        on(c, "ip", "addr", "add", f"10.{i}.0.2/24", "dev", "eth0"); on(c, "ip", "link", "set", "eth0", "up"); on(c, "ip", "route", "add", "default", "via", f"10.{i}.0.1")
        on(r, "sh", "-c", "echo 1 > /proc/sys/net/ipv4/ip_forward")
        on(r, "nft", "-f", "-", input=f"""table ip nat {{ chain post {{ type nat hook postrouting priority 100; oif wan masquerade {"fully-random" if kind == "symmetric" else ""}; }}
}}
table inet guard {{ chain i {{ type filter hook input priority 0; policy drop; ct state established,related accept; iif != wan accept; }}
chain f {{ type filter hook forward priority 0; policy drop; ct state established,related accept; iif lan accept; }}
}}
""")
        if os.environ.get("DELAY") or os.environ.get("RATE"): on(r, "tc", "qdisc", "add", "dev", "wan", "root", "netem", "delay", os.environ.get("DELAY", "0") + "ms", *(["rate", os.environ["RATE"]] if os.environ.get("RATE") else []))
    subprocess.Popen(["ip", "netns", "exec", "net", os.environ["REFLECTOR"], "--listen", "203.0.113.10:3478", "--reflector-only"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    open(T + "/net/away", "w").close(); os.environ["LUMA_FILES_REFLECTOR"] = "203.0.113.10:3478"
if AWAY: nets()
class Computer:
    """One account stands for one computer: its own home, bus, service and password."""
    def __init__(self, name, password):
        self.name = name; sh("useradd", "-m", name); self.password(password)
        u = pwd.getpwnam(name); self.uid, self.gid, self.home = u.pw_uid, u.pw_gid, u.pw_dir
        self.run = f"{T}/{name}"; os.makedirs(self.run); os.chown(self.run, self.uid, self.gid)
        self.env = {"HOME": self.home, "USER": name, "PATH": os.environ["PATH"], "XDG_RUNTIME_DIR": self.run, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={self.run}/bus", "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={self.run}/system", "LUMA_FILES_ANY_SYNC": "1", "LUMA_FILES_REFLECTOR": os.environ.get("LUMA_FILES_REFLECTOR", "off"), "LUMA_FILES_KEY": self.run + "/key", "LUMA_FILES_START": "1", "RUST_LOG": os.environ.get("RUST_LOG", "info,quinn=error,zbus=warn,tracing=warn")}
        self.log = open(self.run + "/log", "w"); self.p = None
        for b in ("bus", "system"): self.start(["dbus-daemon", "--session", f"--address=unix:path={self.run}/{b}", "--nofork"])
        until(lambda: os.path.exists(self.run + "/system") and os.path.exists(self.run + "/bus"))
        self.start([sys.executable, ME, BIN, AUTH, "--fakes", name, T + "/net", f"unix:path={self.run}/bus"]); self.start([sys.executable, ME, BIN, AUTH, "--fakes", "notices", self.run, f"unix:path={self.run}/bus"]); self.start([sys.executable, ME, BIN, AUTH, "--fakes", "polkit", self.run, f"unix:path={self.run}/system"])
        time.sleep(0.6)
    def password(self, p): sh("chpasswd", input=f"{self.name}:{p}\n")
    def start(self, a, **k):
        if AWAY: return subprocess.Popen(["nsenter", "--net=/run/netns/" + self.name, "setpriv", f"--reuid={self.uid}", f"--regid={self.gid}", "--clear-groups", *a], env=self.env, stderr=self.log, stdout=self.log, cwd="/", **k)
        return subprocess.Popen(a, env=self.env, user=self.uid, group=self.gid, extra_groups=[], stderr=self.log, stdout=self.log, cwd="/", **k)
    def service(self): self.p = self.start([PROG, "service"]); return until(lambda: self.list() is not None)
    def stop(self):
        self.p.terminate()
        try: self.p.wait(10)
        except subprocess.TimeoutExpired:
            for t in glob.glob(f"/proc/{self.p.pid}/task/*"): print("still there:", *[open(f"{t}/{f}").read().split(chr(10))[0] for f in ("comm", "wchan", "stat")])
            print(sh("ps", "-eo", "pid,ppid,stat,wchan:30,args").stdout)
            raise
    def person(self, there): f = self.run + "/person"; open(f, "w").close() if there else os.path.exists(f) and os.unlink(f)
    def call(self, method, *a, fd=None):
        """In a process of its own, as this person."""
        code = """import sys, json, os
from gi.repository import Gio, GLib
b = Gio.bus_get_sync(Gio.BusType.SESSION); m, a = json.loads(sys.argv[1])
v = {"List": lambda: None, "Do": lambda: GLib.Variant("(ss)", a), "SetAllowed": lambda: GLib.Variant("(b)", a), "SetShared": lambda: GLib.Variant("(sb)", a), "Users": lambda: None, "Stop": lambda: GLib.Variant("(s)", a), "GiveUp": lambda: GLib.Variant("(s)", a), "Authenticate": lambda: GLib.Variant("(sh)", (a[0], 0))}[m]()
l = None
if m == "Authenticate": r, w = os.pipe(); os.write(w, a[1].encode()); os.close(w); l = Gio.UnixFDList.new_from_array([r])
try: r, _ = b.call_with_unix_fd_list_sync("org.projectluma.Files1", "/org/projectluma/Files1", "org.projectluma.Files1", m, v, None, 1, 60000, l, None); print(json.dumps(r.unpack()))
except GLib.Error as e: print(json.dumps({"error": e.message}))"""
        r = subprocess.run([sys.executable, "-c", code, json.dumps([method, a])], env=self.env, user=self.uid, group=self.gid, extra_groups=[], capture_output=True, text=True, cwd="/")
        return json.loads(r.stdout) if r.stdout else None
    def list(self): r = self.call("List"); return r if isinstance(r, list) else None
    def device(self, id): return next((d for d in (self.list() or [[]])[0] if d["id"] == id), None)
    def py(self, code): r = subprocess.run([sys.executable, "-c", code], env=self.env, user=self.uid, group=self.gid, extra_groups=[], capture_output=True, text=True, cwd="/"); return r.stdout.strip() or r.stderr.strip().split("\n")[-1]
def members(*names): json.dump([{"device": n, "name": n.title() + "'s PC", "state": "member", "class": "computer", "last_sync": 1} for n in names], open(T + "/net/members.new", "w")); os.chmod(T + "/net/members.new", 0o644); os.rename(T + "/net/members.new", T + "/net/members")
members("maya", "sam")
os.makedirs("/run/luma-hop", exist_ok=True); os.makedirs("/var/lib/luma-hop", exist_ok=True)
hopd = lambda: subprocess.Popen([sys.executable, "-c", f"""
import sys, socket, os; sys.path.insert(0, {AUTH!r})
from luma_hop_auth import daemon
import threading
d = daemon.Daemon(state_dir="/var/lib/luma-hop", log_dir={T!r}, run_dir="/run/luma-hop"); d._emit_properties = lambda: None
s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET); os.path.exists("/run/luma-hop/auth.sock") and os.unlink("/run/luma-hop/auth.sock"); s.bind("/run/luma-hop/auth.sock"); os.chmod("/run/luma-hop/auth.sock", 0o666); s.listen(8)
while True: threading.Thread(target=d.serve_client, args=(s.accept()[0],)).start()
"""], stderr=open(T + "/hop.log", "a"))
hop = hopd(); until(lambda: os.path.exists("/run/luma-hop/auth.sock"))
def logs(*a):
    if d := os.environ.get("LOGS"):  # all of them, for looking closely
        for c in ("maya", "sam"): shutil.copy(f"{T}/{c}/log", f"{d}/{c}.log")
    a and sys.__excepthook__(*a)
    for f in (T + "/maya/log", T + "/sam/log", T + "/hop.log"): print("--", f, "\n", open(f).read()[-9000:], flush=True)
sys.excepthook = logs
maya, sam = Computer("maya", "right horse"), Computer("sam", "sams own")
os.makedirs(maya.home + "/Documents"); open(maya.home + "/Documents/a.txt", "w").write("hello"); sh("chown", "-R", "maya:maya", maya.home)
is_("both services start", maya.service() and sam.service(), open(maya.run + "/log").read()[-600:] if not maya.list() else "")
is_("the group is given up", all("luma-device-files" not in g and str(grp.getgrnam("luma-device-files").gr_gid) not in open(f"/proc/{c.p.pid}/status").read().split("Gid:")[1].split("Groups:")[0] for c in (maya, sam) for g in [""]))
is_("off: nobody sees Maya's PC, and nothing serves", sam.list()[0] == [] and maya.list()[2] is False and not sh("pgrep", "-f", "serve --feed").stdout)
is_("turning it on needs the person", "error" in (maya.call("SetAllowed", True) or {}) and maya.list()[2] is False)
maya.person(True); r = maya.call("SetAllowed", True)
is_("on", r == [] and maya.list()[2] is True and until(lambda: sam.device("maya")) is not None, f"{r} {sam.list()}")
at = sam.device("maya")["path"]
ls = lambda: sam.py(f"import os; print(sorted(n for n in os.listdir({at!r}) if n[0] != '.'))")
if AWAY == ["symmetric", "symmetric"]:  # two networks that let nobody through: that is said, soon
    t = time.time(); sam.call("Do", "maya", "open"); d = sam.device("maya")
    is_("no way between these two networks, and it says so", d["state"] == "no-route", str(d)); print(f"     after {time.time() - t:.0f} s")
    os.environ.get("LOGS") and logs(); os._exit(bool(bad))
is_("the first opening needs the password", until(lambda: sam.call("Do", "maya", "open") == ["password"]) and "Documents" not in ls(), str(sam.device("maya")))
is_("a wrong one", sam.call("Authenticate", "maya", "sams own") == ["password"] and "Documents" not in ls())
is_("the right one opens it", sam.call("Authenticate", "maya", "right horse") == ["none"] and "Documents" in ls(), ls())
is_("and it's the real files", sam.py(f"p={at!r}+'/Documents/a.txt'; print(open(p).read()); open(p,'w').write('changed')").startswith("hello") and until(lambda: open(maya.home + "/Documents/a.txt").read() == "changed") and os.stat(maya.home + "/Documents/a.txt").st_uid == maya.uid)
if AWAY:  # what is left to know: whether it is as good as at home, and what is said when there is no way
    d = sam.device("maya"); is_("it says that this goes over the internet", d["way"] == "internet", str(d))
    big = os.urandom(24 << 20); open(maya.home + "/Documents/film", "wb").write(big); sh("chown", "maya:maya", maya.home + "/Documents/film")
    t = time.time(); r = sam.py(f"import hashlib; print(hashlib.sha256(open({at!r}+'/Documents/film','rb').read()).hexdigest())"); t = time.time() - t
    import hashlib; is_("a big one arrives whole", r == hashlib.sha256(big).hexdigest(), r); print(f"     {24 / t:.1f} MB/s; it says {sam.device('maya')['pace'] / 1e6:.1f} MB/s")
    t = time.time(); is_("a save arrives", sam.py(f"import os; f=open({at!r}+'/Documents/new','wb'); f.write(b'x'*5000000); f.flush(); os.fsync(f.fileno()); print('ok')") == "ok" and os.path.getsize(maya.home + "/Documents/new") == 5000000); print(f"     {5 / (time.time() - t):.1f} MB/s")
    # the router there begins anew and has forgotten everybody (masquerade does, when its address goes)
    sh("ip", "netns", "exec", "r1", "ip", "addr", "del", "203.0.113.1/24", "dev", "wan"); time.sleep(12)
    is_("the line there is down: it says so", until(lambda: "Documents" not in ls() and sam.device("maya")["state"] in ("away", "no-route"), 40), str(sam.device("maya")))
    sh("ip", "netns", "exec", "r1", "ip", "addr", "add", "203.0.113.21/24", "dev", "wan")
    is_("up again with another address: it comes back by itself", until(lambda: sam.device("maya")["state"] == "here", 60) and "Documents" in ls(), str(sam.device("maya")))
    print(len(bad), "bad"); os.environ.get("LOGS") and logs(); os._exit(bool(bad))
# Drives. A real disk image cannot be plugged into a container: a small disk in memory, with udev's record of a USB stick.
def record(node, dev, props): open(f"/run/udev/data/b{dev}", "w").write("".join(f"E:{k}={v}\n" for k, v in props.items()))
def stick(name, uuid, more=None):
    """What /sys says of a stick, for the disk mounted at the same moment."""
    at = f"/run/media/maya/{name}"; os.makedirs(at, exist_ok=True); sh("mount", "-t", "tmpfs", "-o", f"uid={maya.uid},gid={maya.gid},mode=700", name, at)
    dev = next(l.split()[2] for l in open("/proc/self/mountinfo") if l.split()[4] == at); d = f"/sys/class/block/{name.lower()}1"
    os.makedirs(d); [open(f"{d}/{f}", "w").write(v) for f, v in (("dev", dev), ("size", "2000000"), ("removable", "1"))]
    record(name, dev, {"ID_FS_TYPE": "exfat", "ID_FS_USAGE": "filesystem", "ID_FS_UUID": uuid, "ID_FS_LABEL": name, "ID_BUS": "usb", **(more or {})})
    # A real one is known to udev before it is mounted. Here the record comes after it, so something else is mounted for a moment.
    os.makedirs("/tmp/two/poke", exist_ok=True); sh("mount", "-t", "tmpfs", "poke", "/tmp/two/poke"); sh("umount", "/tmp/two/poke")
    return at
sh("mount", "-t", "tmpfs", "sys", "/sys"); os.makedirs("/sys/class/block"); os.makedirs("/run/udev/data", exist_ok=True); os.makedirs("/run/media/maya/devices", exist_ok=True); sh("chown", "-R", "maya:maya", "/run/media/maya")
def pull(name): sh("umount", "-l", f"/run/media/maya/{name}"); shutil.rmtree(f"/sys/class/block/{name.lower()}1"); os.rmdir(f"/run/media/maya/{name}")
seen = lambda: {d["name"]: d for d in (sam.device("maya") or {}).get("drives", [])}
def opened(f, t=15): return until(lambda: sam.call("Do", "maya", "open") == ["none"] and f(seen()), t)
told = lambda: [l for l in open(maya.run + "/told").read().split("\n") if l] if os.path.exists(maya.run + "/told") else []
t = time.time(); p = stick("Films", "1111-2222"); open(p + "/film.txt", "w").write("film"); os.chown(p + "/film.txt", maya.uid, maya.gid)
is_("a stick that is plugged in is there on Sam's PC", opened(lambda d: d.get("Films", {}).get("here")), str(sam.device("maya")))
is_("with its files", until(lambda: sam.py(f"print(open({at!r} + '/Films/film.txt').read())") == "film"), f"{ls()} {sam.py(f'print(open({at!r} + chr(47) + chr(70))).read()')}")
is_("told once, with the way out", until(lambda: told() == ["Films is on your other devices too."]), str(told()))
local = lambda n: next((d for d in maya.list()[1] if d["name"] == n), {})
is_("and Filer there has its tick", local("Films").get("shared") is True and local("Films").get("path") == p, str(maya.list()[1]))
saved = []; writer = threading.Thread(target=lambda: saved.append(sam.py(f"import os, time\nf = open({at!r} + '/Films/film', 'wb')\nfor i in range(320): f.write(b'y' * 65536); f.flush(); time.sleep(.01)\nf.close(); print(os.path.getsize({at!r} + '/Films/film'))"))); writer.start(); time.sleep(1.2)
pull("Films"); is_("pulled out: not plugged in, not forgotten", opened(lambda d: "Films" in d and not d["Films"]["here"]), str(seen()))
p = stick("Films", "1111-2222"); is_("plugged in again: there, and nobody is told twice", opened(lambda d: d.get("Films", {}).get("here")) and len(told()) == 1, f"{seen()} {told()} {maya.list()[1]} {open(maya.run + chr(47) + 'log').read()[-500:]!r}")
writer.join(150); is_("what was being saved on the only stick goes on", saved == ["20971520"] and os.path.getsize(p + "/film") == 20971520, str(saved)); sam.py(f"import os; os.unlink({at!r} + '/Films/film')")
if "STOP" in os.environ: logs(); sys.exit()
stick("Phone", "3333-4444", {"ID_MTP_DEVICE": "1"})
is_("a gadget isn't shared by itself", until(lambda: local("Phone").get("why") == "gadget") and local("Phone")["shared"] is False and "Phone" not in seen(), str(maya.list()[1]))
is_("but when Maya says so", maya.call("SetShared", local("Phone")["id"], True) == [] and opened(lambda d: d.get("Phone", {}).get("here")), str(seen()))
maya.call("SetShared", local("Films")["id"], False); is_("Films taken back", opened(lambda d: "Films" not in d) and "error" not in str(ls()) and "Films" not in ls(), f"{seen()} {ls()}")
maya.stop(); maya.service(); is_("both remembered after a restart", opened(lambda d: "Films" not in d and d.get("Phone", {}).get("here")), str(seen()))
open(maya.run + "/answer", "w").close(); stick("Stick", "5555-6666"); is_("Don't Share in the notification", until(lambda: local("Stick").get("shared") is False) and opened(lambda d: "Stick" not in d), str(maya.list()[1]))
os.makedirs(maya.home + "/Music"); stick("Music", "7777-8888"); is_("a drive called like a folder doesn't hide it", opened(lambda d: "Music (drive)" in d) and "'Music'" in ls(), f"{seen()} {ls()}")
maya.stop(); print(sh("mount", "-i", "-o", "remount,ro", "/run/media/maya/Phone").stderr); maya.service()
is_("a drive that can only be read is there, and says it", opened(lambda d: d.get("Phone", {}).get("note") == "read-only"), str(seen()))
is_("and refuses to be changed", any(w in sam.py(f"open({at!r} + '/Phone/x', 'w').write('x')") for w in ("Read-only", "Permission denied")), sam.py(f"open({at!r} + '/Phone/x', 'w').write('x')"))
sam.py(f"import os; open({at!r} + '/Documents/used', 'w').write('x'); os.unlink({at!r} + '/Documents/used')")
is_("who was let in, and who uses files now", [(d["id"], d["using"]) for d in maya.call("Users")[0]] == [("sam", True)], str(maya.call("Users")))
for n in ("Phone", "Stick", "Music", "Films"): pull(n)
# A restart of Sam's computer.
sam.stop(); sam.env["LUMA_FILES_START"] = "2"; sam.person(False); sam.service()
is_("after a restart there it asks for the person", until(lambda: sam.call("Do", "maya", "open") == ["confirm"]) and "Documents" not in ls(), str(sam.device("maya")))
is_("not confirmed: shut", "error" in sam.call("Do", "maya", "confirm") and "Documents" not in ls())
sam.person(True); is_("finger or PIN: open", sam.call("Do", "maya", "confirm") == ["none"] and "Documents" in ls())
is_("the person was asked for that", "org.projectluma.files.open-device" in open(sam.run + "/asked").read())
# Cancel, while the other device answers nothing: the copy is inside a write that would wait two minutes.
import threading
out = []; th = threading.Thread(target=lambda: out.append(sam.py(f"""
try:
    with open({at!r} + '/Documents/copy', 'wb') as f:
        for i in range(150):
            f.write(b'x' * 1000000)
            if i == 5: open({T!r} + '/net/begun', 'w')
            if i > 5: __import__('time').sleep(0.02)
    print('written')
except OSError as e: print(e)
""")))
th.start(); until(lambda: os.path.exists(T + "/net/begun"))
pids = sh("pgrep", "-f", "serve --feed").stdout.split(); [os.kill(int(p), 19) for p in pids]
time.sleep(5); was = th.is_alive(); t = time.time(); r = sam.call("GiveUp", at + "/Documents/copy"); th.join(20); t = time.time() - t
[os.kill(int(p), 18) for p in pids]
is_("cancelling a copy that waits for the other device ends it at once", was and "error" not in (r or {}) and "Errno 125" in (out or [""])[0] and t < 3, f"waited: {was}, {r}, after {t:.1f} s: {out}")
is_("and nothing of it stays", until(lambda: "copy" not in os.listdir(maya.home + "/Documents"), 20) is not None, str(os.listdir(maya.home + "/Documents")))
r = sam.py(f"open({at!r} + '/Documents/copy', 'w').write('again'); print(open({at!r} + '/Documents/copy').read())"); is_("the next one goes", r == "again", f"{r} {os.listdir(maya.home + '/Documents')} {sam.device('maya')}")
maya.stop(); is_("the service there ends: off here", until(lambda: (sam.device("maya") or {}).get("state") in ("off", "away")) is not None, str(sam.device("maya")))
maya.service(); is_("it comes back on by itself, and needs no password", until(lambda: sam.call("Do", "maya", "open") == ["none"]) is not None, str(sam.device("maya")))
forget = lambda: maya.call("Stop", "sam")
t = time.time(); r = [forget(), until(lambda: "Documents" not in ls(), 5), round(time.time() - t, 1), until(lambda: sam.call("Do", "maya", "open") == ["password"])]
is_("taken back there: ends at once", r[0] == [] and all(x is not None for x in r[1:]), f"{r} {ls()} {sam.call('Do', 'maya', 'open')} {sam.device('maya')}")
maya.password("new horse")
r = sam.call("Authenticate", "maya", "right horse"); is_("after a new password the old one is wrong", r == ["password"], str(r))
r = sam.call("Authenticate", "maya", "new horse"); is_("and the new one right", r == ["none"], str(r))
forget(); until(lambda: sam.call("Do", "maya", "open") == ["password"])
is_("five wrong ones", [sam.call("Authenticate", "maya", "x") for _ in range(5)][-1] == ["wait"] and sam.call("Authenticate", "maya", "new horse") == ["wait"])
maya.stop(); maya.service(); until(lambda: sam.call("Do", "maya", "open") == ["password"])
is_("a restart there doesn't give five more", sam.call("Authenticate", "maya", "new horse") == ["wait"])
# As if the quarter of an hour had passed.
st = "/var/lib/luma-hop/auth-state-%d.json" % maya.uid; hop.kill(); hop.wait(); os.path.exists(st) and os.unlink(st); os.unlink("/run/luma-hop/auth.sock"); hop = hopd(); until(lambda: os.path.exists("/run/luma-hop/auth.sock")); maya.stop(); maya.service()
asks = until(lambda: sam.call("Do", "maya", "open") == ["password"]); r = sam.call("Authenticate", "maya", "new horse"); is_("later the right one opens it", asks and r == ["none"], f"{asks} {r} {sam.device('maya')}")
# Killed: what it had mounted answers nobody any more, and is cleared away.
sam.p.kill(); sam.p.wait(); is_("a killed one leaves a dead folder", "fuse.luma-device" in open("/proc/self/mountinfo").read())
sam.service(); is_("and the next one opens the device again", until(lambda: sam.call("Do", "maya", "open") == ["none"]) and "Documents" in ls(), f"{sam.device('maya')} {ls()}")
sam.p.kill(); sam.p.wait(); sam.start([PROG, "clear"]).wait(); is_("cleared away without a next one", "fuse.luma-device" not in open("/proc/self/mountinfo").read()); sam.service(); until(lambda: sam.call("Do", "maya", "open") == ["none"])
maya.call("SetAllowed", False)
is_("switched off: ends at once", until(lambda: "Documents" not in ls(), 5) and not sh("pgrep", "-f", "serve --feed").stdout)
maya.call("SetAllowed", True); until(lambda: sam.call("Do", "maya", "open") == ["none"]) 
members("maya"); t = time.time()
is_("a removed device is out", until(lambda: "Documents" not in ls(), 8), f"after {time.time() - t:.1f} s")
until(lambda: maya.call("Users") == [], 8); members("maya", "sam"); sam.p.poll() is None or sam.service()  # it comes back to the account: a stranger's laptop, for all anybody knows
is_("a device that had left must give the password again", until(lambda: sam.call("Do", "maya", "open") == ["password"], 30) and "Documents" not in ls(), str(sam.device("maya")))
r = sam.call("Authenticate", "maya", "new horse"); is_("and with it, it is in", r == ["none"] and "Documents" in ls(), f"{r} {ls()} {sam.device('maya')}")
# No internet, and the two are in one network: nothing here waits for Connect's server.
trying = lambda: os.path.exists(T + "/net/trying.maya")
open(T + "/net/offline", "w").close(); maya.stop(); maya.service(); was = until(trying); stick("Late", "9999-0000")
here = until(lambda: "Late is here" in open(maya.run + "/log").read(), 5); is_("without internet a stick is there at once", was and here and trying(), f"{was} {here} {trying()}")
until(lambda: not trying()); until(trying, 25); t = time.time(); let = [d["id"] for d in maya.call("Users")[0]]; r = maya.call("Stop", "sam"); t = time.time() - t
is_("and Stop acts at once", let == ["sam"] and r == [] and maya.call("Users") == [[]] and t < 3 and trying(), f"{let} {r} {maya.call('Users')} after {t:.1f} s, {trying()}")
os.unlink(T + "/net/offline"); pull("Late")
# One computer in the account, and nothing shared: it answers and ends, also while somebody listens.
maya.call("SetAllowed", False); sam.stop(); members("maya"); maya.stop(); maya.service()
is_("one computer alone: nothing goes on running", until(lambda: maya.p.poll() == 0, 25), str(maya.p.poll()))
members("maya", "sam"); maya.service(); sam.service()
for c in (maya, sam):
    rss = [l.split()[1] for l in open(f"/proc/{c.p.pid}/status") if l.startswith("VmRSS")]; print("memory", c.name, rss, "kB")
print(len(bad), "bad"); hop.kill(); 
if bad: logs()
subprocess.run(["pkill", "-u", "maya"]); subprocess.run(["pkill", "-u", "sam"]); sys.exit(bool(bad))
