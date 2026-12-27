#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""The two halves of the phone installer together, in two virtual machines.

  run.py WORK TEST...      all tests: run.py WORK list

One VM is the computer: the real engine, as a program and as a page in
Chromium, and a web server with a release. The other one is the phone: storage
with a Pixel 9's partition table (../vm/mkphone.py), the real helper, and the
real slot step of the installed Luma. Only the bootloader is pretended. A USB 2
cable between the two can be pulled, and the phone's power cut, at any moment.

WORK holds
  tree/     this repository's src/
  target/   the engine's programs, built with --features testing
  bin/      the helper's, built with --features pretend-unit, and busybox
  site/     the page, and one folder for each release (tests/demo-release.sh)
  phone/    mkphone.py's storage
  kernel/   ../vm/build-kernel.sh's Image.x86_64 (Fedora's usbip falls over)
  ROOTFS    a link to a system with Chromium, busybox, python3 and udev
After every break and at the end each partition outside userdata is compared
with what it was.
"""
import glob, hashlib, json, os, re, shutil, signal, subprocess, sys, tempfile, time, tomllib

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.abspath(sys.argv[1])
os.environ.setdefault("KVER", os.uname().release)
KVER = os.environ["KVER"]
sys.path.insert(0, f"{HERE}/../vm")
import run as vm  # noqa: E402  the helper's own VM tests: disks, digests, the first bootloader stage

SERIAL = "PRETEND0001"
SHARE, CTL = f"{WORK}/share", f"{WORK}/ctl"
RELEASE = os.environ.get("RELEASE", "small")
SITE = f"{WORK}/site/{RELEASE}"
# A second WORK may link to the first one's folders, to run beside it.
FILES = os.path.dirname(os.path.realpath(f"{WORK}/site"))
SLOTS = ("boot_a", "boot_b", "devinfo")
SLOW = 1

# ARM=1: the phone's kernel, its programs as they go onto the phone, the helper
# as the first process, and the complete Luma from its own initramfs instead of
# the stand-in. Emulated, so it takes an hour. WORK then also has arm/ and
# kernel/Image, see ../vm/run.py.
ARM = os.environ.get("ARM") == "1"
if ARM:
    SLOW = 12

# Only in the VM: the cable of the installed Luma, and what it does.
WATCH = """#!/bin/sh
mkdir -p /run/systemd/system/multi-user.target.wants /run/vm /run/NetworkManager/conf.d
printf '[keyfile]\\nunmanaged-devices=mac:52:54:00:09:00:02\\n' > /run/NetworkManager/conf.d/99-vm.conf
cat > /run/vm/watch.sh <<'S'
#!/bin/sh
exec >/dev/ttyAMA0 2>&1
mkdir -p /run/vm/w; mount -t virtiofs share /run/vm/w
python3 -B /run/vm/w/cable.py &
echo "## Luma is up: $(sed -n 's/^PRETTY_NAME=//p' /usr/lib/os-release), kernel $(uname -r)"
dmesg -w | sed -un 's/.*luma-phone: /## log /p' &
while [ ! -e /var/lib/luma-phone/boot-slots.json ]; do sleep 2; done
echo "## record $(tr -d '\\n' < /var/lib/luma-phone/boot-slots.json)"
echo "## screen $(ps -eo comm | grep -E 'gnome-shell|phosh' | sort | uniq -c | tr '\\n' ' ')"
echo "## failed units: $(systemctl --failed --no-legend --plain | cut -d' ' -f1 | tr '\\n' ' ')"
sync; echo "## SLOTS DONE"; wait
S
printf '[Unit]\\nDefaultDependencies=no\\nAfter=local-fs.target\\n[Service]\\nExecStart=/bin/sh /run/vm/watch.sh\\n' > /run/systemd/system/vm-watch.service
ln -sf ../vm-watch.service /run/systemd/system/multi-user.target.wants/vm-watch.service
"""

PHONE_INIT = """#!/bin/busybox sh
b=/bin/busybox; $b ln -s busybox /bin/sh
$b mount -t proc p /proc; $b mount -t sysfs s /sys; $b mount -t devtmpfs d /dev
for m in /mod/*.ko; do [ -e $m ] && $b insmod $m; done
i=0; while [ ! -e /dev/sdd ] && [ $i -lt 100 ]; do $b sleep 0.1; i=$((i+1)); done; $b sleep 0.3
if [ -b /dev/sde ]; then $b mount -t ext4 -o ro,noload /dev/sde /usr; else $b mount -t virtiofs -o ro usr /usr; fi; $b mount -t virtiofs share /w
$b mount -t configfs c /sys/kernel/config; $b mount -t tmpfs t /run; $b mount -t tmpfs t /tmp
$b mkdir -p /dev/shm /dev/pts; echo on > /proc/sys/kernel/printk_devkmsg
export PATH=/usr/bin:/usr/sbin HOME=/tmp
if $b grep -q phone.first /proc/cmdline; then
	python3 -B /w/phone.py 2>&1 &
	while [ ! -e /run/ready ]; do $b sleep 0.5; done
	exec /programs/luma-phone-helper
fi
python3 -B /w/phone.py 2>&1
$b sync; echo o > /proc/sysrq-trigger; $b sleep 5
"""

COMPUTER_INIT = """#!/bin/busybox sh
/bin/busybox --install -s /bin
mount -t proc p /proc; mount -t sysfs s /sys; mount -t devtmpfs d /dev
for m in /mod/*.ko; do insmod $m; done
mount -t virtiofs -o ro rootfs /ro; mount -t tmpfs -o size=50% t /rw; mkdir /rw/u /rw/w
mount -t overlay -o lowerdir=/ro,upperdir=/rw/u,workdir=/rw/w o /root
mkdir -p /root/w /root/ctl; mount -t virtiofs -o ro share /root/w; mount -t virtiofs ctl /root/ctl
for d in proc sys dev; do mkdir -p /root/$d; mount --move /$d /root/$d; done
mkdir -p /root/dev/shm /root/dev/pts; mount -t tmpfs t /root/dev/shm; mount -t devpts p /root/dev/pts
mount -t configfs c /root/sys/kernel/config; mount -t tmpfs t /root/run; mount -t tmpfs t /root/tmp
ip link set lo up
cat > /root/run/go <<'G'
export SYSTEMD_IGNORE_CHROOT=1 HOME=/root PATH=/usr/bin:/usr/sbin:/bin
/usr/lib/systemd/systemd-udevd --daemon 2>/dev/null; udevadm trigger; udevadm settle
python3 -B /ctl/computer.py
G
chroot /root /bin/sh /run/go </root/dev/null 2>&1
echo o > /root/proc/sysrq-trigger; sleep 5
"""


def initrd(name, init, modules, busybox, programs=()):
    d = tempfile.mkdtemp(dir=WORK)
    for p in ("bin", "mod", "proc", "sys", "dev", "usr", "w", "run", "tmp", "etc", "var", "programs", "root", "ro", "rw"):
        os.makedirs(f"{d}/{p}")
    if init is PHONE_INIT:
        for p in ("lib", "lib64", "sbin"):
            os.symlink(f"usr/{p}", f"{d}/{p}")
    shutil.copy(busybox, f"{d}/bin/busybox")
    for p in programs:
        shutil.copy(p, f"{d}/programs")
    seen = []
    for m in modules:
        out = subprocess.run(["modprobe", "-S", KVER, "--show-depends", m], capture_output=True, text=True, check=True).stdout
        seen += [l.split()[1] for l in out.splitlines() if l.startswith("insmod ") and l.split()[1] not in seen]
    for i, path in enumerate(seen):
        data = subprocess.run(["xz", "-dc", path], capture_output=True, check=True).stdout if path.endswith(".xz") else open(path, "rb").read()
        open(f"{d}/mod/{i:03}-{os.path.basename(path).split('.')[0]}.ko", "wb").write(data)
    open(f"{d}/init", "w").write(init)
    os.chmod(f"{d}/init", 0o755)
    subprocess.run(f"cd {d} && find . | cpio -o -H newc --quiet | zstd -q -1 -f -o {WORK}/{name}.initrd", shell=True, check=True)
    shutil.rmtree(d)


class RigFault(Exception):
    """The kernel's usbip fell over, not what is tested here."""


class Machine:
    """A VM whose console is read line by line, without waiting."""

    all = []

    def __init__(self, name, folders, command, log):
        Machine.all.append(self)
        self.name, self.servers, self.buffer, self.lines = name, [], "", []
        self.console = open(log, "a")
        for tag, folder, more in folders:
            s = f"{WORK}/{name}-{tag}.sock"
            if os.path.exists(s):
                os.remove(s)
            self.servers.append(subprocess.Popen(["/usr/libexec/virtiofsd", f"--socket-path={s}", f"--shared-dir={folder}", "--sandbox=none",
                                                  "--log-level=off", *more], stderr=subprocess.DEVNULL))
            while not os.path.exists(s):
                time.sleep(0.02)
            command += ["-chardev", f"socket,id={tag}c,path={s}", "-device", f"vhost-user-fs-pci,chardev={tag}c,tag={tag}"]
        self.vm = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        os.set_blocking(self.vm.stdout.fileno(), False)

    def read(self):
        data = self.vm.stdout.read() or b""
        self.buffer += data.decode(errors="replace")
        *whole, self.buffer = self.buffer.split("\n")
        whole = [l.rstrip() for l in whole]
        for l in whole:
            self.console.write(f"{time.time():.1f} {l}\n")
        self.console.flush()
        self.lines += whole
        if any("Oops: " in l for l in whole):
            raise RigFault("usbip in the phone's kernel fell over")
        return [l[3:] for l in whole if l.startswith("## ")]

    def ended(self):
        return self.vm.poll() is not None

    def kill(self):
        if self.vm.poll() is None:
            self.vm.send_signal(signal.SIGKILL)
        self.vm.wait()
        for s in self.servers:
            s.terminate()
            s.wait()
        self.servers = []


def memory(size):
    return ["-m", size, "-object", f"memory-backend-memfd,id=m,size={size},share=on", "-numa", "node,memdev=m"]


class Computer(Machine):
    def __init__(self):
        for f in glob.glob(f"{CTL}/*"):
            os.remove(f)
        for f in ("cable.py", "computer.py"):
            shutil.copy(f"{HERE}/{f}", CTL)
        for f in ("orders", "answers", "numbers"):
            open(f"{CTL}/{f}", "w").close()
        open(f"{CTL}/cable", "w").write("out")
        rootfs = os.path.realpath(f"{WORK}/ROOTFS")
        q = ["nice", "qemu-system-x86_64", "-nodefaults", "-enable-kvm", "-cpu", "host", "-smp", "4", *memory("5G"),
             "-kernel", f"/lib/modules/{KVER}/vmlinuz", "-initrd", f"{WORK}/computer.initrd", "-append", "console=ttyS0 quiet panic=-1 loglevel=3",
             "-netdev", f"stream,id=n,server=on,addr.type=unix,addr.path={WORK}/cable.sock", "-device", "virtio-net-pci,netdev=n,mac=52:54:00:09:00:01",
             "-display", "none", "-no-reboot", "-serial", "stdio"]
        if os.path.exists(f"{WORK}/cable.sock"):
            os.remove(f"{WORK}/cable.sock")
        open(f"{WORK}/log/computer.console", "w").close()
        super().__init__("computer", (("rootfs", rootfs, ["--readonly"]), ("share", FILES, []), ("ctl", CTL, ["--cache=never"])), q, f"{WORK}/log/computer.console")
        self.at, self.step = {}, ""
        end = time.time() + 120
        while not any("the computer is on" in l for l in self.read()):
            assert time.time() < end and not self.ended(), "the computer doesn't start:\n" + "\n".join(self.lines[-20:])
            time.sleep(0.1)
        self.orders = 0

    def order(self, *what):
        with open(f"{CTL}/orders", "a") as f:
            f.write(json.dumps(what) + "\n")
        self.orders += 1
        end = time.time() + 40
        while time.time() < end:
            answers = open(f"{CTL}/answers").read().splitlines()
            if len(answers) >= self.orders:
                name, done = json.loads(answers[self.orders - 1])
                assert done == "ok", f"{name}: {done}"
                return
            time.sleep(0.05)
        raise AssertionError(f"the computer doesn't do {what}")

    def events(self, log):
        """What the installer said since the last time."""
        path = f"{CTL}/{log}"
        if not os.path.exists(path):
            return
        with open(path, "rb") as f:
            f.seek(self.at.get(log, 0))
            data = f.read()
        cut = data.rfind(b"\n") + 1
        self.at[log] = self.at.get(log, 0) + cut
        for line in data[:cut].decode(errors="replace").splitlines():
            if line.startswith("{"):
                v = json.loads(line)
                if "status" in v:
                    s = v["status"]
                    p = s["progress"]
                    yield from self.moved(s["step"], p and (p["done"], p["total"]))
                elif "question" in v:
                    yield "question " + v["question"]["key"], None
                elif "outcome" in v:
                    yield "outcome", v["outcome"]
                else:
                    yield "log " + v["log"], None
            elif '"Uncaught' in line:
                raise AssertionError(line[-300:])
            elif m := re.search(r'"(step|progress|question|outcome|[a-z ]+): (.*)", source: http', line):
                kind, rest = m.groups()
                if kind == "step":
                    yield from self.moved(rest.split()[0], None)
                elif kind == "progress":
                    yield from self.moved(self.step, tuple(map(int, rest.split())))
                elif kind == "outcome":
                    yield "outcome", json.loads(rest)
                else:
                    yield f"{kind if kind == 'question' else 'log ' + kind + ':'} {rest}", None

    def moved(self, step, progress):
        if step != self.step:
            self.step = step
            yield f"step {step}", None
        if progress and progress[1]:
            yield f"{step} at", progress[0] / progress[1]

    def numbers(self):
        out = []
        for l in open(f"{CTL}/numbers").read().splitlines():
            try:
                out.append(json.loads(l))
            except ValueError:
                pass
        return out


class Phone:
    """The phone's hardware, and the person who holds it."""

    def __init__(self, name, disks=None, locked=True):
        self.name, self.locked, self.unit = name, locked, 1
        self.disks = f"{WORK}/disks/{name}"
        shutil.rmtree(self.disks, ignore_errors=True)
        os.makedirs(self.disks)
        subprocess.run(["cp", "--reflink=always", "--sparse=auto", *glob.glob(f"{disks or WORK + '/phone'}/lun*.img"), self.disks], check=True)
        self.base = digest_of(disks or f"{WORK}/phone")
        self.cable, self.vm, self.mode, self.later = True, None, "off", None
        self.slot_step, self.starts, self.said, self.memory = False, [], [], 0
        self.log = f"{WORK}/log/{name}.phone"
        open(self.log, "w").close()
        self.order_number, self.more = 0, ""
        open(f"{SHARE}/orders", "w").write("0 none")

    def wire(self):
        plugged = self.cable and self.vm is not None
        with open(f"{CTL}/cable", "w") as f:
            f.write("in" if plugged else "out")

    def start(self, mode):
        self.mode, self.later = mode, None
        self.starts.append(mode)
        if mode == "luma":
            self.slot_step = True
        open(f"{SHARE}/unit", "w").write(str(self.unit))
        self.vm = Machine("phone", *self.command(mode), self.log)
        self.wire()

    def command(self, mode):
        words = f"phone.{mode}" + (" phone.locked" if self.locked else "") + self.more
        q = ["nice", "qemu-system-x86_64", "-nodefaults", "-enable-kvm", "-cpu", "host", "-smp", "4", *memory("4G"),
             "-kernel", f"{WORK}/kernel/Image.x86_64", "-initrd", f"{WORK}/phone.initrd", "-append",
             f"console=ttyS0 quiet loglevel=3 panic=-1 luma.phone=test androidboot.serialno={SERIAL} androidboot.slot_suffix=_a dummy_hcd.num=0 {words}",
             *self.storage(), *self.card(), "-display", "none", "-no-reboot", "-serial", "stdio"]
        if ARM and mode != "bootloader":
            return self.arm(mode)
        return (("usr", "/usr", ["--readonly"]), ("share", SHARE, ["--cache=never"])), q

    def arm(self, mode):
        serial = f"androidboot.serialno={SERIAL} luma.phone=test dummy_hcd.num=0"
        words = f"console=ttyAMA0 quiet loglevel=3 panic=-1 androidboot.slot_suffix=_a {serial} phone.first"
        if mode == "luma":
            words = open(f"{WORK}/arm/luma-cmdline").read().strip().replace("luma.fold_gpu=1", "luma.fold_gpu=0")
            words += f" console=ttyAMA0 systemd.mask=serial-getty@ttyAMA0.service systemd.mask=firewalld.service {serial}"
        q = ["nice", "qemu-system-aarch64", "-nodefaults", "-M", "virt,gic-version=3", "-cpu", "neoverse-n1", "-accel", "tcg,thread=multi",
             "-smp", "6", *memory("4G"), "-kernel", f"{WORK}/kernel/Image", "-initrd", f"{WORK}/{'luma' if mode == 'luma' else 'arm'}.initrd",
             "-append", words, *self.storage(),
             "-drive", f"file={WORK}/arm/usr.img,if=none,id=l4,format=raw,readonly=on", "-device", "ufs-lu,drive=l4,lun=4",
             *self.card(), "-device", "bochs-display,xres=1080,yres=2424,edid=on", "-display", "none", "-no-reboot", "-serial", "stdio"]
        return (("share", SHARE, ["--cache=never"]),), q

    def storage(self):
        out = ["-device", "ufs,id=ufs0"]
        for i in range(4):
            out += ["-drive", f"file={self.disks}/lun{i}.img,if=none,id=l{i},format=raw,discard=unmap,detect-zeroes=unmap,cache=writeback",
                    "-device", f"ufs-lu,drive=l{i},lun={i}"]
        return out

    def card(self):
        return ["-netdev", f"stream,id=n,server=off,addr.type=unix,addr.path={WORK}/cable.sock", "-device", "virtio-net-pci,netdev=n,mac=52:54:00:09:00:02"]

    def stop(self):
        if self.vm:
            self.vm.kill()
            self.vm = None
        self.wire()
        if self.slot_step:
            self.unit = int(open(f"{SHARE}/unit").read())

    def cut(self):
        """The power is gone. The person switches the phone on again."""
        self.stop()
        self.mode, self.later = "off", (time.time() + 3, "normal")

    def pull(self):
        self.cable = False
        self.wire()

    def plug(self):
        self.cable = True
        self.wire()

    def order(self, word):
        self.order_number += 1
        open(f"{SHARE}/orders", "w").write(f"{self.order_number} {word}")

    def normal(self):
        """What a start without any buttons leads to."""
        self.unit, content = vm.bootloader(self.disks, self.unit)
        self.said.append(f"slot {'ab'[self.unit - 1]}: {content}")
        assert content in ("Android", "Luma"), f"the phone can't start: {content}"
        if content == "Luma":
            self.start("luma")
        else:
            # Android, which asks for a factory reset. The person opens the
            # Fastboot screen instead.
            self.mode, self.later = "android", (time.time() + 4, "bootloader")

    def blank(self, name):
        p = vm.layout[name]
        subprocess.run(["fallocate", "--punch-hole", "--offset", str(p["start"]), "--length", str(p["size"]), f"{self.disks}/lun{p['lun']}.img"], check=True)

    def tick(self):
        if self.later and time.time() >= self.later[0]:
            mode, self.later = self.later[1], None
            self.normal() if mode == "normal" else self.start(mode)
        if not self.vm:
            return
        was_over = self.vm.ended()
        for l in self.vm.read():
            if m := re.match(r"memory (\d+) MB", l):
                self.memory = max(self.memory, int(m[1]))
            assert not l.startswith("FAIL"), l
            yield "phone " + l, None
        if not was_over:
            return
        text = "\n".join(self.vm.lines[-12:])
        # The kernel's own command line has it, only in the VM.
        assert not any(SERIAL in l for l in self.vm.lines if l.startswith("## ")), "the phone's log shows the serial number"
        self.stop()
        if m := re.search(r"## NEXT (\w+) ?(\w*)", text):
            word, digest = m.groups()
            if word == "unlocked":
                # As the maker's bootloader does it: the unlock is the erase.
                self.locked = False
                for name in ("userdata", "metadata"):
                    self.blank(name)
                self.base = {**self.base, "metadata": vm.digest(self.disks)["metadata"]}
                self.start("bootloader")
            elif word == "memory":
                assert digest in IMAGES, "an image nobody knows was started"
                self.start(IMAGES[digest])
            elif word == "bootloader":
                self.start("bootloader")
            else:
                self.normal()
        elif "with command 'bootloader'" in text:
            self.start("bootloader")
        elif "## RESTART" in text or "Restarting system" in text:
            self.normal()
        else:
            raise AssertionError(f"the phone ended by itself:\n{text}")

    def compare(self, moment):
        """Everything outside userdata, and from the slot step on the boot
        slots and their flags, is bit for bit what it was."""
        now = vm.digest(self.disks)
        but = SLOTS if self.slot_step else ()
        changed = [n for n in self.base if now[n] != self.base[n] and n not in but]
        if self.slot_step:
            vm.flags_only(self.disks)
        assert not changed, f"{moment}: changed: {changed}"
        print(f"    same: {moment} ({len(self.base) - len(but)} areas)", flush=True)

    def slots(self):
        out = []
        for name in ("boot_a", "boot_b"):
            p = vm.layout[name]
            with open(f"{self.disks}/lun{p['lun']}.img", "rb") as f:
                f.seek(p["start"])
                out.append(IMAGES.get(hashlib.sha256(f.read(p["size"])).hexdigest(), "other"))
        return out


digests = {}


def digest_of(disks):
    if disks not in digests:
        digests[disks] = vm.digest(disks)
    return dict(digests[disks])


class Test:
    """One installation, with a plan of what goes wrong: a list of (what to
    wait for, seconds after it, what to do)."""

    def __init__(self, name, how, plan=(), disks=None, locked=True, answers=(), limit=600):
        self.name, self.how, self.plan, self.answers = name, how, list(plan), dict(answers)
        self.phone = Phone(name, disks, locked)
        self.limit, self.outcomes, self.told, self.runs, self.broke = limit * SLOW, [], [], 0, []

    def go(self, more=""):
        """Start the installer (again)."""
        self.runs += 1
        self.log = f"{self.name}.{self.runs}"
        computer.step = ""
        if self.how == "native":
            computer.order("program", self.log, RELEASE)
        else:
            computer.order("page", RELEASE, "&yes=1" + "".join(f"&no={k}" for k, v in self.answers.items() if v == "no") + more)

    def leave(self):
        """The program is killed, or the page closed."""
        computer.order("end_program" if self.how == "native" else "close_page")

    def matches(self, where, what, share):
        step, _, part = where.rpartition(" ")
        if re.fullmatch(r"0\.\d+", part):
            return what == f"{step} at" and share >= float(part)
        return what.startswith(where)

    def run(self):
        print(f"== {self.name}", flush=True)
        t = self.began = time.time()
        sent = computer.numbers()[-1]["sent"]
        self.times = [(t, "start")]
        if self.how == "page":
            computer.order("browser", f"{self.name}.page")
        self.phone.start("bootloader")
        self.go()
        waiting, due = True, None
        while True:
            events = list(self.phone.tick())
            events += list(computer.events(self.log if self.how == "native" else f"{self.name}.page"))
            assert not computer.ended(), "the computer is gone"
            for what, extra in events:
                self.told.append((time.time(), what, extra))
                if what.startswith("step "):
                    self.times.append((time.time(), what[5:]))
                if what == "outcome":
                    self.outcomes.append(extra)
                    print(f"    {time.time() - t:5.0f} s  outcome {extra['result']} {json.dumps(extra.get('problem') or '')}", flush=True)
                if what.startswith("question ") and self.how == "native":
                    computer.order("answer", self.answers.get(what[9:], "yes"))
                if SERIAL in what or (extra and SERIAL in json.dumps(extra)):
                    raise AssertionError(f"shows the serial number: {what} {extra}")
                if self.plan and due is None and self.matches(self.plan[0][0], what, extra if isinstance(extra, float) else 0):
                    due = time.time() + self.plan[0][1]
            if self.plan and due is None and self.plan[0][0] == "":
                due = time.time() + self.plan[0][1]
            if due and time.time() >= due:
                where, _, act = self.plan.pop(0)
                due = None
                step = computer.step
                act(self)
                if where:
                    self.broke.append(f"{act.__name__.replace('_', ' ')} at {where or step}")
                    print(f"    {time.time() - t:5.0f} s  {self.broke[-1]} (step {step}, phone {self.phone.mode})", flush=True)
            if not self.plan and self.outcomes and self.outcomes[-1]["result"] == "installed":
                break
            if self.plan and due is None and self.outcomes and time.time() > self.told[-1][0] + 10:
                raise AssertionError(f"{self.plan[0][0]!r} never came")
            if not self.plan and self.outcomes and len(self.outcomes) >= self.runs:
                raise AssertionError(f"ended: {self.outcomes[-1]}")
            assert time.time() - t < self.limit, f"no end after {self.limit} s, step {computer.step}, phone {self.phone.mode}, plan {[p[0] for p in self.plan]}"
            time.sleep(0.02)
        self.times.append((time.time(), "end"))
        self.sent = computer.numbers()[-1]["sent"] - sent
        return self.finish(t)

    def finish(self, t):
        took = time.time() - t
        end = time.time() + 5
        while time.time() < end:
            list(self.phone.tick())
            time.sleep(0.02)
        self.phone.stop()
        computer.order("end_program" if self.how == "native" else "end_browser")
        self.phone.compare("at the end")
        assert self.phone.slots() == ["luma", "luma"], self.phone.slots()
        unit, content = vm.bootloader(self.phone.disks, self.phone.unit)
        assert content == "Luma", content
        result = {"test": self.name, "how": self.how, "seconds": round(took), "sent_mb": round(self.sent / 1e6), "runs": self.runs,
                  "starts": self.phone.starts, "broke": self.broke, "helper_mb": self.phone.memory, "phases": self.phases(), "computer_mb": self.most()}
        with open(f"{WORK}/log/results.jsonl", "a") as f:
            f.write(json.dumps(result) + "\n")
        print(f"ok  {self.name}: {took:.0f} s, {result['sent_mb']} MB over the cable, runs {self.runs}", flush=True)
        return result

    def phases(self):
        out = {}
        for (a, step), (b, _) in zip(self.times, self.times[1:]):
            out[step] = round(out.get(step, 0) + b - a, 1)
        return out

    def most(self):
        out = {}
        for n in computer.numbers():
            if n["at"] >= self.began:
                for k, v in n.items():
                    if k not in ("at", "sent"):
                        out[k] = max(out.get(k, 0), v)
        return out


# --- what can go wrong ---

def cable_out(t):
    t.phone.pull()
    t.phone.compare("the cable is out")


def cable_in(t):
    t.phone.plug()


def power_cut(t):
    t.phone.cut()
    t.phone.compare("the power is gone")


def helper_restarted(t):
    t.phone.order("restart-helper")


def installer_closed(t):
    t.leave()
    t.phone.compare("the installer was closed")


def installer_opened(t):
    t.go()


def cable_out_and_closed(t):
    t.phone.pull()
    t.leave()
    t.phone.compare("the cable is out and the installer closed")


def plugged_in_and_opened(t):
    t.phone.plug()
    t.go()


def server_gone(t):
    computer.order("server", False)


def server_back(t):
    computer.order("server", True)


def second_phone(t):
    computer.order("second_phone", True)


def second_phone_away(t):
    computer.order("second_phone", False)


# The whole way from the first look to the last word.
POINTS = ["step check_phone", "step get_ready", "question erase", "step unlock", "step start_helper", "phone log usb: ready", "step check_android",
          "step erase", "copy 0.02", "copy 0.3", "copy 0.6", "copy 0.95", "write_start 0.5", "step compare", "phone log finish: the image reads back",
          "phone log finish: done", "step start_luma", "phone log first start: writing:1:3", "phone log first start: restarting",
          "phone log first start: writing:3:3"]


def cables(how, numbers):
    for i in numbers:
        # Every other time the installer is closed too, and a second run has to finish.
        if i % 2:
            plan = [(POINTS[i], 0.05 * (i % 4), cable_out), ("", 4, cable_in)]
        else:
            plan = [(POINTS[i], 0.05 * (i % 4), cable_out_and_closed), ("", 4, plugged_in_and_opened)]
        yield f"cable-{how}-{i + 1:02}", dict(how=how, plan=plan)


def keep(result_of, name):
    d = f"{WORK}/disks/{name}"
    shutil.rmtree(d, ignore_errors=True)
    os.rename(result_of.phone.disks, d)


TESTS = {}
for how in ("native", "page"):
    TESTS[f"plain-{how}"] = dict(how=how)
    TESTS.update(cables(how, range(len(POINTS))))
    TESTS[f"helper-{how}"] = dict(how=how, plan=[("copy 0.4", 0, helper_restarted), ("step compare", 0.2, helper_restarted)])
    TESTS[f"closed-{how}"] = dict(how=how, plan=[("copy 0.5", 0, installer_closed), ("", 3, installer_opened)])
    TESTS[f"closed-first-start-{how}"] = dict(how=how, plan=[("phone log first start: writing:1:3", 0, installer_closed), ("", 3, installer_opened)])
    TESTS[f"server-{how}"] = dict(how=how, plan=[("copy 0.3", 0, server_gone), ("step wait_for_network", 12, server_back)])
    TESTS[f"second-phone-{how}"] = dict(how=how, plan=[("copy 0.3", 0, second_phone), ("", 6, second_phone_away)])
    for i, (where, wait) in enumerate((("1:3", 0), ("1:3", 0.1), ("1:3", 0.4), ("3:3", 0), ("3:3", 0.1), ("3:3", 0.4))):
        TESTS[f"slot-power-{how}-{i + 1}"] = dict(how=how, plan=[(f"phone log first start: writing:{where}", wait, power_cut)])
    TESTS[f"slot-power-{how}-7"] = dict(how=how, plan=[("phone log first start: restarting", 2.5, power_cut)])
    TESTS[f"power-image-{how}"] = dict(how=how, plan=[("copy 0.5", 0, power_cut)])
    TESTS[f"again-yes-{how}"] = dict(how=how, disks=f"{WORK}/disks/installed", locked=False)
    TESTS[f"again-no-{how}"] = dict(how=how, disks=f"{WORK}/disks/installed", locked=False, answers={"again": "no"})


def contract():
    """The list of questions that the pretend phone answers in cargo test, asked
    of the real helper."""
    print("== contract", flush=True)
    phone = Phone("contract", locked=False)
    phone.start("helper")
    computer.order("contract", "contract.1", RELEASE)
    end, text = time.time() + 600, ""
    while "contract: " not in text:
        assert time.time() < end, "no end"
        list(phone.tick())
        path = f"{CTL}/contract.1"
        text = open(path).read() if os.path.exists(path) else ""
        if "restart the helper" in text and phone.order_number == 0:
            phone.order("restart-helper")
        time.sleep(0.1)
    phone.stop()
    phone.compare("after every question")
    print("    " + text.strip().replace("\n", "\n    "), flush=True)
    assert ", 0 wrong answers, end Ok" in text, "the helper doesn't keep the contract"


def contract_first_start():
    """The same for an installed Luma that reports."""
    print("== contract-first-start", flush=True)
    phone = Phone("contract-first-start", f"{WORK}/disks/installed", locked=False)
    phone.more, phone.unit = " phone.report", 2
    phone.start("luma")
    end = time.time() + 60
    while not any("log first start: done" in what for what, _ in phone.tick()):
        assert time.time() < end, "no report"
        time.sleep(0.05)
    computer.order("contract", "contract.2", "first-start")
    end, text = time.time() + 60, ""
    while "contract: " not in text:
        assert time.time() < end, "no end"
        list(phone.tick())
        path = f"{CTL}/contract.2"
        text = open(path).read() if os.path.exists(path) else ""
        time.sleep(0.1)
    phone.stop()
    phone.compare("after every question")
    print("    " + text.strip().replace("\n", "\n    "), flush=True)
    assert ", 0 wrong answers, end Ok" in text, "the installed Luma doesn't keep the contract"


def first_look():
    """luma-phone-check, the program for the first real phone, with the real
    helper: on a phone with Android, on one with Luma, and on a locked one. Until
    the restart at its end not one bit of the storage changes, userdata included."""
    phones = [("a phone with Android", None, False), ("a locked phone", None, True)]
    if os.path.exists(f"{WORK}/disks/installed"):
        phones.append(("a phone with Luma", f"{WORK}/disks/installed", False))
    for n, (what, disks, locked) in enumerate(phones):
        print(f"== look at {what}", flush=True)
        phone = Phone("look", disks, locked)
        before = vm.digest(phone.disks, skip=())
        phone.start("bootloader")
        name = f"look.{n}"
        computer.order("look", name, RELEASE)
        end, text, last = time.time() + 180, "", "Nothing was done." if locked else "press Return"
        while last not in text:
            assert time.time() < end, f"no end:\n{text}"
            list(phone.tick())
            text = open(f"{CTL}/{name}").read() if os.path.exists(f"{CTL}/{name}") else ""
            time.sleep(0.1)
        assert vm.digest(phone.disks, skip=()) == before, "the storage changed"
        print(f"    same: everything, userdata included ({len(before)} areas)", flush=True)
        if not locked:
            computer.order("answer", "")
            while "First look" not in text or phone.mode in ("bootloader", "helper"):
                assert time.time() < end, f"no end:\n{text}"
                list(phone.tick())
                text = open(f"{CTL}/{name}").read()
                time.sleep(0.1)
            assert "everything is there" in text and "same serial number    yes" in text, text
            assert phone.starts[:2] == ["bootloader", "helper"], phone.starts
        else:
            assert phone.starts == ["bootloader"], phone.starts
        phone.stop()
        computer.order("end_program")
        assert SERIAL not in text, "the report shows the serial number"
        print("    " + text.strip().replace("\n", "\n    "), flush=True)
        print(f"    started: {' '.join(phone.starts)}", flush=True)


def same_versions():
    """The computer asks for bootloader and radio before the unlock, the helper
    for Android after it: both have to speak of the same releases."""
    recipe = tomllib.load(open(f"{HERE}/../../../luma-phone-install/recipes/google-tokay.toml", "rb"))
    asked = {(r["android"], r["bootloader"], r["radio"]) for r in recipe["install"]["needs"]["releases"]}
    known = set()
    for path in glob.glob(f"{HERE}/../../phones/tokay/android/*.json"):
        v = json.load(open(path))
        release, build = re.split("[:/]", v["fingerprint"])[3:5]
        known.add((f"{release} {build}", v["bootloader"], v["modem"]))
    assert asked == known, f"the recipe has {asked}, the helper {known}"
    later, rule = recipe["install"]["needs"]["later"], json.load(open(f"{HERE}/../../phones/tokay/rule.json"))
    build = rule["product"].rstrip("/").rsplit(":", 1)[1] + " " + rule["branch"]
    assert later["android"] == {"starts": build, "from": rule["from"], "until": rule["until"]}, f"later ones: {later['android']}, the helper {rule}"
    assert later["radio"] == {"starts": rule["modem"]["name"], "from": rule["modem"]["from"], "until": rule["modem"]["until"]}, later["radio"]
    print(f"the recipe and the helper know the same {len(known)} releases, and the same later ones", flush=True)


def prepare():
    global IMAGES
    same_versions()
    for d in (SHARE, CTL, f"{WORK}/log", f"{WORK}/disks"):
        os.makedirs(d, exist_ok=True)
    for f in ("cable.py", "phone.py"):
        shutil.copy(f"{HERE}/{f}", SHARE)
    shutil.copy(f"{HERE}/../vm/guest.py", SHARE)
    shutil.copy(f"{WORK}/phone/versions.json", SHARE)
    shutil.rmtree(f"{SHARE}/config", ignore_errors=True)
    shutil.copytree(f"{HERE}/../../phones/tokay", f"{SHARE}/config")
    digest = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    IMAGES = {digest(f"{SITE}/luma-helper-google-tokay.bin"): "helper", digest(f"{SITE}/luma-boot-google-tokay.bin"): "luma"}
    vm.boot_image = [k for k, v in IMAGES.items() if v == "luma"][0]
    programs = [f"{WORK}/bin/{p}" for p in ("luma-phone-helper", "luma-phone-first-start", "boot-success.sh")] + [f"{WORK}/target/release/luma-pretend-usb"]
    initrd("phone", PHONE_INIT, [], f"{WORK}/bin/busybox", programs)
    if ARM:
        initrd("arm", PHONE_INIT, [], f"{WORK}/arm/busybox", [f"{WORK}/arm/{p}" for p in ("luma-phone-helper", "luma-phone-first-start", "boot-success.sh")])
        d = tempfile.mkdtemp(dir=WORK)
        subprocess.run(["cp", "-a", f"{WORK}/arm/luma-root/.", d], check=True)
        # The program from this run: it keeps the start unit in a file.
        shutil.copy(f"{WORK}/arm/luma-phone-first-start", f"{d}/luma-phone/luma-phone-first-start")
        open(f"{d}/hooks-cleanup/99-vm-watch.sh", "w").write(WATCH)
        os.chmod(f"{d}/hooks-cleanup/99-vm-watch.sh", 0o755)
        subprocess.run(f"cd {d} && find . | cpio -o -H newc --quiet | zstd -q -3 -f -o {WORK}/luma.initrd", shell=True, check=True)
        shutil.rmtree(d)
    initrd("computer", COMPUTER_INIT, ["virtiofs", "overlay", "vhci-hcd", "virtio_net", "libcomposite", "usb_f_fs", "dummy_hcd"],
           os.path.realpath(f"{WORK}/ROOTFS") + "/usr/bin/busybox")


def stop_phones():
    for m in Machine.all:
        if m.name == "phone":
            m.kill()


def main():
    global computer
    TESTS["contract"] = TESTS["contract-first-start"] = TESTS["look"] = None
    names = [n for a in sys.argv[2:] for n in ([a] if a in TESTS else [t for t in TESTS if re.fullmatch(a, t)])]
    if not names:
        return print("\n".join(TESTS))
    prepare()
    computer = Computer()
    failed = []
    names = [[n, 3] for n in names]
    for job in names:
        name, test = job[0], None
        try:
            if TESTS[name] is None:
                {"contract": contract, "contract-first-start": contract_first_start, "look": first_look}[name]()
                continue
            test = Test(name, **TESTS[name])
            test.run()
            if name == "plain-native":
                keep(test, "installed")
        except AssertionError as e:
            failed.append(name)
            print(f"FAIL {name}: {e}", flush=True)
            if test:
                with open(f"{WORK}/log/{name}.told", "w") as f:
                    f.writelines(f"{at - test.began:6.1f} {what} {extra if extra is not None else ''}\n" for at, what, extra in test.told)
            for at, what, extra in (test.told[-15:] if test else ()):
                print(f"      {at - test.began:6.1f} {what} {extra if extra is not None else ''}"[:300])
            stop_phones()
            computer.kill()
            computer = Computer()
        except RigFault as e:
            job[1] -= 1
            print(f"{name}: {e}, {'once more' if job[1] else 'given up'}", flush=True)
            if job[1]:
                names.insert(names.index(job) + 1, job)
            else:
                failed.append(name)
            stop_phones()
            computer.kill()
            computer = Computer()
        shutil.rmtree(f"{WORK}/disks/{name}", ignore_errors=True)
    names = {n for n, _ in names}
    computer.kill()
    print(f"{len(names) - len(failed)} of {len(names)} ok" + (f", failed: {' '.join(failed)}" if failed else ""), flush=True)
    raise SystemExit(bool(failed))


if __name__ == "__main__":
    main()
