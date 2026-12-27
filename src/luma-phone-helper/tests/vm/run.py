#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""The VM tests of the phone helper.

  run.py WORK SCENARIO...     WORK holds phone/ (mkphone.py), small/ (mkimage.py),
                              a static busybox and bin/ with the programs

Boots the host's own kernel in a VM with four UFS units like the phone's, an
emulated USB host and device controller, and the host's /usr read-only. After
every run everything outside userdata is compared with what it was before.
"""
import glob, hashlib, json, os, random, re, shutil, signal, socket, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.abspath(sys.argv[1])
KERNEL = os.environ.get("KVER") or os.uname().release
# ARM=1: the phone's own kernel source, the programs as they go onto the
# phone, and the helper as the first process. Emulated, so slow.
ARM = os.environ.get("ARM") == "1"
SLOW = 12 if ARM else 1
MODULES = ["virtiofs", "libcomposite", "usb_f_fs", "dummy_hcd", "ufshcd-pci", "bochs", "loop", "ext4", "nls_utf8"]
layout = json.load(open(f"{WORK}/phone/layout.json"))
SHARE = f"{WORK}/share"
PROGRAMS = ("luma-phone-helper", "luma-phone-first-start", "ufsattribute", "boot-success.sh")


def initrd():
    d = tempfile.mkdtemp(dir=WORK)
    for p in ("bin", "mod", "proc", "sys", "dev", "usr", "w", "run", "tmp", "etc", "var"):
        os.makedirs(f"{d}/{p}")
    for p in ("lib", "lib64", "sbin"):
        os.symlink(f"usr/{p}", f"{d}/{p}")
    shutil.copy(f"{WORK}/{'arm/' if ARM else ''}busybox", f"{d}/bin/busybox")
    shutil.copytree(f"{WORK}/{'arm' if ARM else 'bin'}", f"{d}/programs", ignore=lambda _, names: [n for n in names if n not in PROGRAMS])
    seen = []
    for m in [] if ARM else MODULES:
        out = subprocess.run(["modprobe", "-S", KERNEL, "--show-depends", m], capture_output=True, text=True).stdout
        for line in out.splitlines():
            if line.startswith("insmod "):
                path = line.split()[1]
                if path not in seen:
                    seen.append(path)
                    data = subprocess.run(["xz", "-dc", path], capture_output=True, check=True).stdout
                    open(f"{d}/mod/{len(seen):03}-{os.path.basename(path)[:-3]}", "wb").write(data)
    open(f"{d}/init", "w").write("""#!/bin/busybox sh
b=/bin/busybox; $b ln -s busybox /bin/sh; 
$b mount -t proc p /proc; $b mount -t sysfs s /sys; $b mount -t devtmpfs d /dev; $b grep -q luma.trace /proc/cmdline && set -x
for m in /mod/*.ko; do [ -e $m ] || break; case $m in *dummy_hcd*) $b insmod $m is_super_speed=1 ;; *) $b insmod $m ;; esac; done
i=0; while [ ! -e /dev/sdd ] && [ $i -lt 100 ]; do $b sleep 0.1; i=$((i+1)); done; $b sleep 0.5
if [ -b /dev/sde ]; then $b mount -t ext4 -o ro,noload /dev/sde /usr; else $b mount -t virtiofs -o ro usr /usr; fi; $b mount -t virtiofs share /w
$b mount -t configfs c /sys/kernel/config; $b mount -t tmpfs t /run; $b mount -t tmpfs t /tmp
$b mkdir -p /dev/shm /dev/pts; echo on > /proc/sys/kernel/printk_devkmsg
export PATH=/usr/bin:/usr/sbin HOME=/tmp
if grep -q luma.first /proc/cmdline; then
	python3 -B /w/guest.py $(cat /w/scenario) 2>&1 &
	while [ ! -e /run/ready ]; do $b sleep 0.5; done
	exec /programs/luma-phone-helper
fi
python3 -B /w/guest.py $(cat /w/scenario) 2>&1
$b sync; echo o > /proc/sysrq-trigger; $b sleep 5
""")
    os.chmod(f"{d}/init", 0o755)
    out = f"{WORK}/initrd.img"
    subprocess.run(f"cd {d} && find . | cpio -o -H newc --quiet | zstd -q -1 -f -o {out}", shell=True, check=True)
    shutil.rmtree(d)
    return out


WATCH = """#!/bin/sh
# Only in the VM: watch the installed system and write down what it did.
mkdir -p /run/systemd/system/multi-user.target.wants /run/vm
cat > /run/vm/watch.sh <<'S'
#!/bin/sh
exec >/dev/ttyAMA0 2>&1
mkdir -p /run/vm/w; mount -t virtiofs share /run/vm/w
echo "## Luma is up: $(sed -n 's/^PRETTY_NAME=//p' /usr/lib/os-release), kernel $(uname -r)"
f=/var/lib/luma-fold/firmware
for x in brcm/brcmfmac4390b1-pcie.bin google/zumapro/aoc.bin cs40l26.bin; do echo "## $(stat -c '%s %C %n' $f/$x)"; done
echo "## storage: $(df -h --output=size,avail,target /var | tail -1)"
echo "## firmware path $(cat /sys/module/firmware_class/parameters/path)"
i=0
while [ $i -lt 900 ]; do
	[ -e /var/lib/luma-phone/boot-slots.json ] && break
	i=$((i + 5)); sleep 5
	n=$(dmesg | grep -c 'luma-phone: first start')
	[ "$n" = "$last" ] || { last=$n; dmesg | grep 'luma-phone: first start' | tail -1 | sed 's/.*luma-phone: /## /'; }
done
dmesg | grep 'luma-phone:' | sed 's/^/## /'
systemctl status luma-phone-first-start --no-pager -n 0 | head -4 | sed 's/^/## /'
echo "## screen: $(ps -eo comm | grep -E 'gnome-shell|phosh' | sort | uniq -c | tr '\\n' ' ')"
echo "## failed units: $(systemctl --failed --no-legend --plain | cut -d' ' -f1 | tr '\\n' ' ')"
# Without a modem nothing asks for it: does it run at all, and as what?
systemctl start sit-proxy 2>&1 | sed 's/^/## sit-proxy: /'
echo "## SELinux: $(getenforce), $(ps -eZ | grep -c ':init_t:') processes in init_t"
ps -eZ | grep -E 'phone-first|iio-sensor|ModemManager|sit-proxy|exynos-modem|ims-bridge|mobile-mode|watchdog' | awk '{print "## runs as " $1 " " $NF}'
journalctl -o cat --no-pager | grep -o 'avc: *denied.*' | sed -E 's/audit\\([0-9.:]*\\)//; s/ (pid|ino|dev)=[^ ]*//g' | sort | uniq -c | sort -rn | head -60 | sed 's/^/## AVC /'
find /etc /run /var/lib/luma-fold /var/lib/luma-tokay /var/lib/luma-phone -context '*:unlabeled_t:*' 2>/dev/null | head | sed 's/^/## no label: /'
echo "## modules: $(lsmod | grep -E '^(brcmfmac|cs40l50|aoc|s5xxx)' | cut -d' ' -f1 | tr '\\n' ' ')"
journalctl -b -o cat -u luma-fold-aoc-load --no-pager | tail -12 | sed 's/^/## /'
[ -e /var/lib/luma-phone/boot-slots.json ] && { echo "## record $(tr -d '\\n' < /var/lib/luma-phone/boot-slots.json)"; echo "## END"; }
[ ! -e /run/vm/w/look.sh ] || sh /run/vm/w/look.sh 2>&1 | sed 's/^/## look: /'
# LINGER=SECONDS: leave the screen on for that long, for the pictures.
sleep $(cat /run/vm/w/linger)
sync; umount /run/vm/w; systemctl poweroff
S
printf '[Unit]\\nAfter=basic.target\\n[Service]\\nExecStart=/bin/sh /run/vm/watch.sh\\n' > /run/systemd/system/vm-watch.service
ln -sf ../vm-watch.service /run/systemd/system/multi-user.target.wants/vm-watch.service
"""


def luma_initrd():
    """The initramfs of Luma's own boot image, plus the watcher."""
    d = tempfile.mkdtemp(dir=WORK)
    subprocess.run(["cp", "-a", f"{WORK}/arm/luma-root/.", d], check=True)
    # The program from this run: it keeps the start unit in a file.
    shutil.copy(f"{WORK}/arm/luma-phone-first-start", f"{d}/luma-phone/luma-phone-first-start")
    open(f"{d}/hooks-cleanup/99-vm-watch.sh", "w").write(WATCH.replace("\\\\n", "\\n"))
    os.chmod(f"{d}/hooks-cleanup/99-vm-watch.sh", 0o755)
    subprocess.run(f"cd {d} && find . | cpio -o -H newc --quiet | zstd -q -3 -f -o {WORK}/luma-initrd.img", shell=True, check=True)
    shutil.rmtree(d)


def boot(disks, scenario, until=None, kill_after=None, kill_at=None, timeout=600, screenshot=None, film=None):
    """Run the VM. Returns its output; kills it the hard way when asked."""
    open(f"{SHARE}/scenario", "w").write(scenario)
    sockets, servers = [], []
    for tag, folder, more in (() if ARM else (("usr", "/usr", ["--readonly"]),)) + (("share", SHARE, []),):
        s = f"{WORK}/{tag}.sock"
        if os.path.exists(s):
            os.remove(s)
        servers.append(subprocess.Popen(["/usr/libexec/virtiofsd", f"--socket-path={s}", f"--shared-dir={folder}", "--sandbox=none",
                                         "--log-level=off", *more], stderr=subprocess.DEVNULL))
        while not os.path.exists(s):
            time.sleep(0.05)
        sockets += ["-chardev", f"socket,id={tag}c,path={s}", "-device", f"vhost-user-fs-pci,chardev={tag}c,tag={tag}"]
    drives = ["-device", "ufs,id=ufs0"]
    for i in range(4):
        drives += ["-drive", f"file={disks}/lun{i}.img,if=none,id=l{i},format=raw,discard=unmap,cache=writeback",
                   "-device", f"ufs-lu,drive=l{i},lun={i}"]
    if ARM:
        # An ordinary userland for the other end of the cable.
        drives += ["-drive", f"file={WORK}/arm/usr.img,if=none,id=l4,format=raw,readonly=on", "-device", "ufs-lu,drive=l4,lun=4"]
    q = ["nice", "qemu-system-x86_64", "-nodefaults", "-enable-kvm", "-cpu", "host", "-smp", "4", "-m", "4G",
         "-object", "memory-backend-memfd,id=m,size=4G,share=on", "-numa", "node,memdev=m",
         "-kernel", f"/lib/modules/{KERNEL}/vmlinuz", "-initrd", f"{WORK}/initrd.img",
         "-append", f"console=ttyS0 quiet loglevel=3 panic=-1 luma.phone=test androidboot.serialno=TESTPHONE0001 androidboot.slot_suffix=_a",
         *sockets, *drives, "-vga", "none", "-device", "bochs-display,xres=1080,yres=2424,edid=on",
         "-nic", "none", "-display", "none", "-no-reboot", "-serial", "stdio", "-monitor", f"unix:{WORK}/mon.sock,server,nowait"]
    if ARM:
        q = ["nice", "qemu-system-aarch64", "-nodefaults", "-M", "virt,gic-version=3", "-cpu", "neoverse-n1", "-accel", "tcg,thread=multi",
             "-smp", "6", "-m", "4G", "-object", "memory-backend-memfd,id=m,size=4G,share=on", "-numa", "node,memdev=m",
             "-kernel", f"{WORK}/arm/Image", "-initrd", f"{WORK}/initrd.img",
             "-append", "console=ttyAMA0 quiet loglevel=3 panic=-1 luma.phone=test androidboot.serialno=TESTPHONE0001 androidboot.slot_suffix=_a"
                        + (os.environ.get("MORE", "")) + (" luma.first" if scenario.startswith("first") else ""),
             *sockets, *drives, "-device", "bochs-display,xres=1080,yres=2424,edid=on",
             "-nic", "none", "-display", "none", "-no-reboot", "-serial", "stdio", "-monitor", f"unix:{WORK}/mon.sock,server,nowait"]
    if scenario == "luma":
        q[q.index("-initrd") + 1] = f"{WORK}/luma-initrd.img"
        # The serial port first: the screen stays the console, as on the phone.
        q[q.index("-append") + 1] = "console=ttyAMA0 " + open(f"{WORK}/arm/luma-cmdline").read().strip().replace("luma.fold_gpu=1", "luma.fold_gpu=0") \
            + " systemd.mask=serial-getty@ttyAMA0.service luma.phone=test androidboot.serialno=TESTPHONE0001"
    vm = subprocess.Popen(q, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    console = open(f"{WORK}/console.log", "w")
    lines, started = [], time.time()
    os.set_blocking(vm.stdout.fileno(), False)
    buffer = ""
    killed = False
    first = None
    shots = 0
    while True:
        try:
            data = vm.stdout.read()
        except (BlockingIOError, TypeError):
            data = None
        if data:
            buffer += data
            *whole, buffer = buffer.split("\n")
            for line in whole:
                line = line.rstrip()
                lines.append(line)
                console.write(line + "\n")
                console.flush()
                if line.startswith("## "):
                    first = first or time.time()
                    print("   ", line[3:], flush=True)
                if kill_at and kill_at[0] in line and kill_after is None:
                    first, kill_after = time.time(), kill_at[1]
                if until and until in line and screenshot:
                    with socket.socket(socket.AF_UNIX) as monitor:
                        monitor.connect(f"{WORK}/mon.sock")
                        monitor.sendall(f"screendump {screenshot}\n".encode())
                        time.sleep(1)
        elif vm.poll() is not None:
            break
        if film and time.time() - started > 5 * shots:
            try:
                with socket.socket(socket.AF_UNIX) as monitor:
                    monitor.connect(f"{WORK}/mon.sock")
                    monitor.sendall(f"screendump {film}/{shots:04}.ppm\n".encode())
                    time.sleep(0.2)
            except OSError:
                pass
            shots += 1
        if kill_after is not None and first and time.time() - first > kill_after:
            os.kill(vm.pid, signal.SIGKILL)
            vm.wait()
            killed = True
            break
        if time.time() - started > timeout * SLOW:
            vm.kill()
            raise SystemExit("the VM took too long\n" + "\n".join(lines[-30:]))
        time.sleep(0.02)
    for s in servers:
        s.terminate()
        s.wait()
    text = "\n".join(lines)
    if not killed and "## FAIL" in text or (not killed and "## END" not in text and "## RESTART" not in text and "Restarting system" not in text and "Resetting" not in text):
        raise SystemExit("FAILED\n" + "\n".join(lines[-40:]))
    return text


def fresh(name):
    d = f"{WORK}/disks/{name}"
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for i in range(4):
        subprocess.run(["cp", "--reflink=always", "--sparse=auto", f"{WORK}/phone/lun{i}.img", d], check=True)
    return d


def digest(disks, skip=("userdata",)):
    """A digest per partition, and one for everything between them."""
    out = {}
    for lun in range(4):
        parts = sorted((p["start"], p["size"], n) for n, p in layout.items() if p["lun"] == lun)
        size = os.path.getsize(f"{disks}/lun{lun}.img")
        spans, at = [], 0
        for start, length, name in parts:
            spans += [(at, start, f"gap before {name}"), (start, start + length, name)]
            at = start + length
        spans.append((at, size, f"end of unit {lun}"))
        with open(f"{disks}/lun{lun}.img", "rb") as f:
            for a, b, name in spans:
                if name in skip:
                    continue
                h, at = hashlib.sha256(), a
                while at < b:
                    # Holes are zeros: skip them, but keep where the data is.
                    try:
                        data = min(os.lseek(f.fileno(), at, os.SEEK_DATA), b)
                    except OSError:
                        data = b
                    if data > at:
                        at = data
                        continue
                    hole = min(os.lseek(f.fileno(), at, os.SEEK_HOLE), b)
                    while at < hole:
                        block = os.pread(f.fileno(), min(1 << 20, hole - at), at)
                        for i in range(0, len(block), 4096):
                            piece = block[i:i + 4096]
                            if piece.count(0) != len(piece):
                                h.update((at + i).to_bytes(8, "little") + piece)
                        at += len(block)
                out[name] = h.hexdigest()
    return out


def compare(disks, but=(), what="everything outside userdata"):
    now = digest(disks)
    changed = [n for n in base if now[n] != base[n] and n not in but]
    print(f"    {'ok  ' if not changed else 'FAIL'} {what} is bit for bit the same ({len(base) - len(but)} areas)", changed or "", flush=True)
    if changed:
        raise SystemExit(1)


def bootloader(disks, unit):
    """The phone's first bootloader stage, as in src/boot.rs. Returns the unit
    it starts and what is in that slot."""
    with open(f"{disks}/lun3.img", "r+b") as f:
        at = layout["devinfo"]["start"] + 48
        f.seek(at)
        flags = bytearray(f.read(8))
        for _ in range(2):
            s = unit - 1
            tries, bits = flags[4 * s], flags[4 * s + 1]
            if bits & 3 == 2 or (not bits & 1 and tries > 0):
                if bits & 3 != 2:
                    flags[4 * s] -= 1
                flags[4 * s + 1] |= 4
                flags[4 * (1 - s) + 1] &= ~4
                f.seek(at)
                f.write(flags)
                p = layout[["boot_a", "boot_b"][s]]
                with open(f"{disks}/lun0.img", "rb") as l:
                    l.seek(p["start"])
                    data = l.read(p["size"])
                if hashlib.sha256(data).hexdigest() == boot_image:
                    return unit, "Luma"
                stock = open(f"{WORK}/phone/lun0.img", "rb")
                stock.seek(p["start"])
                return unit, "Android" if stock.read(p["size"]) == data else "torn"
            if flags[4 * (1 - s) + 1] & 3 != 2:
                return unit, "bootloader"
            unit = 3 - unit
    return unit, "bootloader"


def slot_run(disks, unit, kill_at=None):
    open(f"{SHARE}/unit", "w").write(str(unit))
    text = boot(disks, "slots", kill_at=kill_at)
    return text, int(open(f"{SHARE}/unit").read())


def flags_only(disks):
    """In devinfo only the eight bytes of the slot flags may differ."""
    def rest(folder):
        with open(f"{folder}/lun3.img", "rb") as f:
            f.seek(layout["devinfo"]["start"])
            d = f.read(layout["devinfo"]["size"])
        return d[:48] + d[56:]
    same = rest(disks) == rest(f"{WORK}/phone")
    print(f"    {'ok  ' if same else 'FAIL'} devinfo is the same outside the slot flags", flush=True)
    if not same:
        raise SystemExit(1)


def scenario(name):
    print(f"== {name}", flush=True)
    if name == "answers":
        d = fresh(name)
        boot(d, "answers")
        for i in range(4):
            same = subprocess.run(["cmp", f"{d}/lun{i}.img", f"{WORK}/phone/lun{i}.img"]).returncode == 0
            print(f"    {'ok  ' if same else 'FAIL'} unit {i}, userdata included, is bit for bit the same", flush=True)
            if not same:
                raise SystemExit(1)
        shutil.rmtree(d)
    elif name in ("whole", "cable", "unlisted"):
        d = fresh(name)
        boot(d, name)
        compare(d)
        if name == "whole":
            boot(d, "again")
            compare(d, what="after installing over a finished phone, everything outside userdata")
            shutil.rmtree(f"{WORK}/disks/installed", ignore_errors=True)
            os.rename(d, f"{WORK}/disks/installed")
        else:
            shutil.rmtree(d)
    elif name == "power":
        rounds = random.Random(int(os.environ.get("SEED", "1")))
        d = fresh(name)
        # While the image is written, and while it is read back and the
        # firmware put in.
        for n in range(int(os.environ.get("CUTS", "12"))):
            cut = ("goes on at", rounds.uniform(0, 2)) if n % 2 == 0 else ("boot begun", rounds.uniform(0, 3))
            print(f"  power goes {cut[1]:.2f} s after \"{cut[0]}\"", flush=True)
            text = boot(d, "resume", kill_at=cut)
            compare(d)
            if "INSTALLED" in text:
                print("  it was done; from the start again", flush=True)
                d = fresh(name)
        boot(d, "resume")
        compare(d)
        shutil.rmtree(d)
    elif name == "slots":
        for only_one in (False, True):
            print(f"  {'slot b without its companions' if only_one else 'two usable slots'}", flush=True)
            subprocess.run(["rm", "-rf", f"{WORK}/disks/slots"])
            subprocess.run(["cp", "-r", "--reflink=always", f"{WORK}/disks/installed", f"{WORK}/disks/slots"], check=True)
            d = f"{WORK}/disks/slots"
            if only_one:
                with open(f"{d}/lun0.img", "r+b") as f:
                    f.seek(layout["vendor_boot_b"]["start"])
                    f.write(bytes(4096))
            unit, reports = 1, []
            for _ in range(4):
                text, unit = slot_run(d, unit)
                unit, content = bootloader(d, unit)
                print(f"    the bootloader starts slot {'ab'[unit - 1]}: {content}", flush=True)
                if "reports done" in text:
                    break
            want = '"fallback": false' if only_one else '"fallback": true'
            assert want in text and content == "Luma", text[-500:]
            compare(d, but=("boot_a", "boot_b", "devinfo") + (("vendor_boot_b",) if only_one else ()), what="everything but the boot slots and devinfo")
            flags_only(d)
    elif name == "slotpower":
        # Cut the power in small steps through both halves of the slot step.
        steps = int(os.environ.get("CUTS", "10"))
        cuts = [(f"reports writing:{half}:3", i * 1.5 / steps) for half in (1, 3) for i in range(steps)]
        for cut in cuts:
            d = f"{WORK}/disks/slots"
            subprocess.run(["rm", "-rf", d])
            subprocess.run(["cp", "-r", "--reflink=always", f"{WORK}/disks/installed", d], check=True)
            unit, helped, left = 1, 0, cut
            print(f"  power goes {cut[1]:.2f} s after \"{cut[0]}\"", flush=True)
            for _ in range(8):
                text, unit = slot_run(d, unit, kill_at=left)
                if left and left[0] in text:
                    left = None
                unit, content = bootloader(d, unit)
                print(f"    the bootloader starts slot {'ab'[unit - 1]}: {content}", flush=True)
                if content in ("torn", "bootloader"):
                    raise SystemExit(f"FAIL the phone can't start: {content}")
                if content != "Luma":
                    helped += 1
                if "reports done" in text and "## END" in text:
                    break
            print(f"    started from memory again {helped} times", flush=True)
            assert '"fallback": true' in text and content == "Luma"
            compare(d, but=("boot_a", "boot_b", "devinfo"), what="everything but the boot slots and devinfo")
            flags_only(d)
    elif name == "first":
        d = fresh(name)
        boot(d, "first", until="SCREEN", screenshot=f"{WORK}/screen.ppm")
        compare(d)
        boot(d, "resume")
        shutil.rmtree(d)
    elif name == "real":
        # The real image, with SHARE prepared by IMAGE=real.
        d = fresh(name)
        boot(d, "resume", timeout=3000)
        compare(d)
        shutil.rmtree(f"{WORK}/disks/luma", ignore_errors=True)
        os.rename(d, f"{WORK}/disks/luma")
    elif name == "luma":
        # The installed system itself, from Luma's own initramfs.
        luma_initrd()
        d = f"{WORK}/disks/luma-run"
        subprocess.run(["rm", "-rf", d])
        subprocess.run(["cp", "-r", "--reflink=always", f"{WORK}/disks/luma", d], check=True)
        unit = 1
        for boots in range(3):
            open(f"{SHARE}/unit", "w").write(str(unit))
            film = f"{WORK}/film/{boots}"
            shutil.rmtree(film, ignore_errors=True)
            os.makedirs(film)
            text = boot(d, "luma", timeout=300, film=film)
            unit, content = bootloader(d, int(open(f"{SHARE}/unit").read()))
            print(f"    the bootloader starts slot {'ab'[unit - 1]}: {content}", flush=True)
            size = re.search(r"storage: *([0-9.]+)G", text)
            assert size and float(size[1]) > 100, f"Luma doesn't use the whole storage: {size and size[1]} GB"
            if "## record" in text:
                break
        assert '"fallback": true' in text and content == "Luma"
        assert "SELinux: Enforcing" in text, "SELinux isn't enforcing"
        assert "no label: " not in text, "files without an SELinux label"
        compare(d, but=("boot_a", "boot_b", "devinfo"), what="everything but the boot slots and devinfo")
        flags_only(d)
    elif name == "screen":
        d = fresh(name)
        boot(d, "screen", until="SCREEN", screenshot=f"{WORK}/screen.ppm")
        shutil.rmtree(d)


if __name__ == "__main__":
    os.makedirs(SHARE, exist_ok=True)
    shutil.copy(f"{WORK}/phone/versions.json", SHARE)
    open(f"{SHARE}/linger", "w").write(os.environ.get("LINGER", "0"))
    shutil.copy(f"{HERE}/guest.py", SHARE)
    shutil.rmtree(f"{SHARE}/config", ignore_errors=True)
    shutil.copytree(f"{HERE}/../../phones/tokay", f"{SHARE}/config")
    for name in ("image", "boot", "kit"):
        folder = "real" if name == "image" and "real" in sys.argv[2:] else "small"
        shutil.rmtree(f"{SHARE}/{name}", ignore_errors=True)
        subprocess.run(["cp", "-r", "--reflink=auto", f"{WORK}/{folder}/{name}", f"{SHARE}/{name}"], check=True)
    boot_image = json.load(open(f"{SHARE}/boot/list.json"))["sha256"]
    initrd()
    base = digest(f"{WORK}/phone")
    for s in sys.argv[2:]:
        scenario(s)
    print("ALL OK")
