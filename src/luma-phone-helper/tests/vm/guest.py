#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Inside the VM: the helper on one end of an emulated USB cable, a real
fastboot client on the other. Run by run.py; prints one line per check."""
import glob, json, os, re, shutil, signal, subprocess, sys, threading, time

W = "/w"
PROGRAMS = "/programs"
SERIAL = "TESTPHONE0001"
CHIP = "brcmfmac: brcmf_fw_alloc_request: using brcm/brcmfmac4390b1-pcie for chip BCM4390/5"
helper = None


def say(text):
    print(f"## {text}", flush=True)


def check(what, true, detail=""):
    say(f"{'ok  ' if true else 'FAIL'} {what} {detail if not true else ''}".rstrip())
    if not true:
        subprocess.run("dmesg | grep luma-phone | tail -30", shell=True)
        raise SystemExit(1)


def battery(level):
    os.makedirs("/run/ps/max77779fg", exist_ok=True)
    open("/run/ps/max77779fg/type", "w").write("Battery\n")
    open("/run/ps/max77779fg/capacity", "w").write(f"{level}\n")


def kmsg(text):
    with open("/dev/kmsg", "w") as f:
        f.write(text + "\n")


def config(change=None, android=None):
    shutil.rmtree("/etc/luma-phone", ignore_errors=True)
    shutil.copytree(f"{W}/config", "/etc/luma-phone")
    if change:
        p = json.load(open("/etc/luma-phone/phone.json"))
        change(p)
        json.dump(p, open("/etc/luma-phone/phone.json", "w"))
    if android:
        for path in glob.glob("/etc/luma-phone/android/*.json"):
            v = json.load(open(path))
            android(v)
            json.dump(v, open(path, "w"))


def start():
    global helper
    helper = subprocess.Popen([f"{PROGRAMS}/luma-phone-helper"])
    wait_usb()


def stop():
    helper.send_signal(signal.SIGKILL)
    helper.wait()
    try:
        open("/sys/kernel/config/usb_gadget/luma-phone/UDC", "w").write("\n")
    except OSError:
        pass
    subprocess.run(["umount", "/dev/usb-ffs/luma-phone"], stderr=subprocess.DEVNULL)


def wait_usb(serial=SERIAL):
    for _ in range(1200):
        if serial in subprocess.run(["fastboot", "devices"], capture_output=True, text=True).stdout:
            return
        time.sleep(0.1)
    check("the phone shows up on USB", False)


def fb(*args, timeout=3000):
    r = subprocess.run(["fastboot", "-s", SERIAL, *args], capture_output=True, text=True, timeout=timeout)
    return r.returncode == 0, r.stderr + r.stdout


def var(name):
    good, text = fb("getvar", name)
    m = re.search(rf"^{name}:[ \t]*(.*)$", text, re.M)
    return m.group(1).strip() if good and m else None


def oem(*args):
    good, text = fb("oem", *args)
    m = re.search(r"FAILED \(remote: '(.*)'\)", text)
    return good, (m.group(1) if m else text)


def refused(what, code, *args):
    good, text = oem(*args)
    check(what, not good and text.startswith(code + ":"), text)
    say(f"       {text}")


def session(number="0123456789abcdef"):
    good, text = oem("luma-session", number)
    check("session", good, text)


def pieces(name):
    return json.load(open(f"{W}/{name}/list.json"))


def send(name, piece, verb="luma-write"):
    good, text = fb("stage", f"{W}/{name}/{piece['file']}")
    if good:
        good, text = oem(verb, str(piece["offset"]), str(piece["length"]), piece["sha256"])
    return good, text


def have():
    state = var("luma-state") or ""
    return int(state.split(":")[1]) if state.startswith("partial:") else state


def install(name="image", kit=False, finish=True, stop_at=None, quiet=False, again=3):
    """What the computer side does, from wherever the phone is."""
    image = pieces(name)
    session()
    if have() == "done":
        return
    good, text = oem("luma-check")
    check("luma-check", good, text)
    good, text = oem("luma-begin", image["sha256"], str(image["bytes"]))
    check("luma-begin", good, text)
    done = have()
    say(f"goes on at {done} of {image['bytes']}")
    began = time.time()
    for i, piece in enumerate(image["chunks"]):
        if piece["offset"] + piece["length"] <= done:
            continue
        if stop_at == i:
            return
        good, text = send(name, piece)
        if not good:
            check(f"piece {i}", good, text)
    say(f"{(image['bytes'] - done) / 1e6 / (time.time() - began):.0f} MB/s")
    for extra in (["kit"] if kit else []) + ["boot"]:
        e = pieces(extra)
        good, text = oem(f"luma-{extra}-begin", e["sha256"], str(e["bytes"]))
        check(f"{extra} begun", good, text)
        for piece in e["chunks"]:
            good, text = send(extra, piece, f"luma-{extra}")
            check(f"{extra} piece", good, text)
    if finish:
        t = time.time()
        good, text = oem("luma-finish", image["sha256"])
        if not good and text.startswith("image:") and again:
            # Cut off while the firmware was put in: those pieces come again.
            say(f"reads back wrong: {var('luma-bad')}")
            return install(name, kit, finish, stop_at, quiet, again - 1)
        check("luma-finish", good, text)
        say(f"finish took {time.time() - t:.1f} s")
        check("state is done", var("luma-state") == "done")


def plug(on):
    ports = glob.glob("/sys/bus/usb/devices/usb*/*-0:1.0/*-port1/disable")
    for p in ports:
        try:
            open(p, "w").write("0" if on else "1")
        except OSError:
            pass


def node(name):
    for path in glob.glob("/sys/class/block/*/uevent"):
        if f"PARTNAME={name}\n" in open(path).read():
            return "/dev/" + path.split("/")[-2]


def installed_root():
    """Mount the installed Luma; returns its /var."""
    d = node("userdata")
    table = json.loads(subprocess.run(["sfdisk", "--sector-size", "4096", "-J", d], capture_output=True, check=True).stdout)
    root = [p for p in table["partitiontable"]["partitions"] if p["name"] == "LumaRoot"][0]
    os.makedirs("/mnt", exist_ok=True)
    subprocess.run(["mount", "-o", f"loop,ro,offset={root['start'] * 4096},sizelimit={root['size'] * 4096}", d, "/mnt"], check=True)
    return "/mnt/ostree/deploy/luma/var"


def installed():
    """Look into the installed Luma: the firmware, its labels and the receipt."""
    stop()
    var_ = installed_root()
    receipt = json.load(open(f"{var_}/lib/luma-phone/receipt.json"))
    lists = [json.load(open(p)) for p in glob.glob(f"{W}/config/android/*.json")]
    v = [x for x in lists if x["fingerprint"] == receipt["android"]][0]
    want = {f["to"]: f["sha256"] for f in v["files"] + v["wifi"][0]["files"]}
    check("receipt names every file", receipt["firmware"] == want)
    import hashlib
    base = f"{var_}/lib/luma-fold/firmware"
    got = {os.path.relpath(os.path.join(r, f), base): hashlib.sha256(open(os.path.join(r, f), "rb").read()).hexdigest()
           for r, _, fs in os.walk(base) for f in fs}
    check(f"{len(want)} firmware files, byte for byte", got == want)
    label = os.getxattr(f"{base}/google/zumapro/aoc.bin", "security.selinux")
    check("the files have a label", label == b"system_u:object_r:var_lib_t:s0\0", label)
    check("Android's slot is noted", open(f"{var_}/lib/luma-phone/android-slot").read() == "_a\n")
    boot = hashlib.sha256(open(f"{var_}/lib/luma-phone/boot.img", "rb").read()).hexdigest()
    check("Luma's boot image is there", boot == receipt["boot"] == pieces("boot")["sha256"])
    subprocess.run(["umount", "/mnt"], check=True)


# --- scenarios ---

def answers():
    start()
    want = {"product": "tokay", "serialno": SERIAL, "is-userspace": "yes", "max-download-size": "0x2100000", "luma-battery": "81",
            "luma-android": "17 CP41.260814.003.B1", "luma-state": "new", "luma-helper": "1:", "luma-target": "userdata", "luma-image": "", "luma-wifi": "BCM4390/5"}
    for name, value in want.items():
        check(f"getvar {name}", var(name) == value, repr(var(name)))
    image = pieces("image")
    begin = ("luma-begin", image["sha256"], str(image["bytes"]))
    refused("begin without a session", "session", *begin)
    refused("check without a session", "session", "luma-check")
    check("download without a session", not fb("stage", f"{W}/image/{image['chunks'][0]['file']}")[0])
    session()
    refused("another session", "session", "luma-session", "fedcba9876543210")
    check("the first one stays", var("luma-helper") == "1:0123456789abcdef")
    good, text = oem("luma-check")
    check("check", good, text)
    say(text.replace("\n", " | "))
    battery(39)
    refused("low battery, check", "battery", "luma-check")
    refused("low battery, begin", "battery", *begin)
    battery(81)
    refused("write before begin", "image", "luma-write", "0", "4096", "0" * 64)
    refused("finish before begin", "image", "luma-finish", image["sha256"])
    refused("a size that isn't one", "command", "luma-begin", image["sha256"], "+5")
    refused("too large", "space", "luma-begin", image["sha256"], str(200 << 30))
    refused("someone else's command", "command", "poweroff")
    for bad in ("flash:efs", "erase:userdata"):
        pass
    r = subprocess.run(["fastboot", "-s", SERIAL, "erase", "userdata"], capture_output=True, text=True)
    check("plain erase is refused", r.returncode != 0)
    r = subprocess.run(["fastboot", "-s", SERIAL, "flash", "efs", f"{W}/image/{image['chunks'][0]['file']}"], capture_output=True, text=True)
    check("plain flash is refused", r.returncode != 0)
    for name in ("efs", "efs_backup", "persist", "modem_userdata", "devinfo", "super", "boot_a", "misc", "userdata"):
        r = subprocess.run(["dd", "if=/dev/zero", f"of={node(name)}", "bs=4096", "count=1", "oflag=direct"], capture_output=True, text=True)
        check(f"the kernel refuses writes to {name}", "not permitted" in r.stderr or "Read-only" in r.stderr, r.stderr)
    good, text = oem("luma-log")
    check("log", good and fb("get_staged", "/run/log")[0])
    log = open("/run/log").read()
    check("the log has no serial number", SERIAL not in log and "partitions locked" in log)
    check("state is still new", var("luma-state") == "new")
    stop()
    for what, code, change, android in [
        ("an Android version that isn't on the list", "android", None, lambda v: v.update(fingerprint=v["fingerprint"].replace("CP41", "CP99"))),
        # This phone's Android came with an update; so that may be the reason.
        ("a file with another digest", "update", None, lambda v: v["files"][0].update(sha256="0" * 64)),
        ("other modem software", "firmware", None, lambda v: v.update(modem="g5400c-1")),
        ("a partition of another size", "phone", lambda p: p["partitions"].update(efs=4096), None),
        ("a partition that shouldn't be there", "phone", lambda p: p["absent"].append("klog"), None),
        ("a Wi-Fi chip the driver doesn't know", "chip", None, None),
    ]:
        config(change, android)
        if code == "chip":
            kmsg("brcmfmac: brcmf_fw_alloc_request: Unknown chip BCM4390/3")
        start()
        session()
        refused(f"{what}: check", code, "luma-check")
        refused(f"{what}: begin", code, *begin)
        check("state is new", var("luma-state") == "new")
        stop()
    kmsg(CHIP)
    config()


def unlisted():
    """The phone has an Android the helper has no file for. Signed by its maker
    and close to a listed one: taken. Anything else about it: refused, with
    nothing changed on the phone."""
    here = json.load(open(f"{W}/versions.json"))["android"]

    def without(change=None):
        def go():
            for path in glob.glob("/etc/luma-phone/android/*.json"):
                if json.load(open(path))["fingerprint"] == here:
                    os.remove(path)
            other = json.load(open(glob.glob("/etc/luma-phone/android/*.json")[0]))
            r = json.load(open("/etc/luma-phone/rule.json"))
            r["like"] = other["fingerprint"]
            if change:
                change(r)
            json.dump(r, open("/etc/luma-phone/rule.json", "w"))
        return go

    image = pieces("image")
    begin = ("luma-begin", image["sha256"], str(image["bytes"]))
    aoc = "firmware/aoc.bin"
    for what, code, change in [
        ("no rule at all", "android", lambda: (without()(), os.remove("/etc/luma-phone/rule.json"))),
        ("a build that is too new", "android", without(lambda r: r.update(until=r["from"], **{"from": 260101}))),
        ("a build known to be bad", "android", without(lambda r: r["bad"].append(here))),
        ("another maker's key", "android", without(lambda r: r.update(key="0" * 64))),
        ("a file that may not differ", "android", without(lambda r: r["may_change"].pop(aoc))),
        ("a memory map that differs", "android", without(lambda r: r["may_change"][aoc]["same"][1].update(sha256="0" * 64))),
        ("a service that is missing", "android", without(lambda r: r["may_change"][aoc]["contains"].append("no such service"))),
        ("a modem that is too new", "firmware", without(lambda r: r["modem"].update(until=r["modem"]["from"], **{"from": 1}))),
        ("a modem with other sections", "firmware", without(lambda r: r["modem"]["sections"].pop())),
    ]:
        config()
        change()
        start()
        session()
        refused(f"{what}: check", code, "luma-check")
        refused(f"{what}: begin", code, *begin)
        check("state is new", var("luma-state") == "new")
        stop()
    config()
    without()()
    start()
    session()
    good, text = oem("luma-check")
    check("signed and close enough", good and "not on the list" in text, text)
    say(text.replace("\n", " | "))
    stop()
    # One bit of a file changes on the storage: the signature no longer fits.
    at = json.load(open(f"{W}/versions.json"))["aoc_at"]
    d = node("super")
    subprocess.run(["blockdev", "--setrw", d], check=True)
    with open(d, "r+b") as f:
        f.seek(at)
        old = f.read(1)
        f.seek(at)
        f.write(bytes([old[0] ^ 1]))
    config()
    without()()
    start()
    session()
    refused("a changed bit", "update", "luma-check")
    log = fb("oem", "luma-log")[0] and fb("get_staged", "/run/log")[0]
    check("the log says why", log and "hash tree" in open("/run/log").read(), open("/run/log").read()[-600:])
    stop()
    subprocess.run(["blockdev", "--setrw", d], check=True)
    with open(d, "r+b") as f:
        f.seek(at)
        f.write(old)
    start()
    install()
    stop()
    root = installed_root()
    receipt = json.load(open(f"{root}/lib/luma-phone/receipt.json"))
    check("the receipt names this Android", receipt["android"] == here, receipt["android"])
    import hashlib
    wrong = [n for n, h in receipt["firmware"].items()
             if hashlib.sha256(open(f"{root}/lib/luma-fold/firmware/{n}", "rb").read()).hexdigest() != h]
    check(f"{len(receipt['firmware'])} files as in the receipt", len(receipt["firmware"]) == 20 and not wrong, wrong)
    own = {f["to"]: f["sha256"] for p in glob.glob(f"{W}/config/android/*.json") for v in [json.load(open(p))] if v["fingerprint"] == here
           for f in v["files"] + v["wifi"][0]["files"]}
    check("and they are this version's", receipt["firmware"] == own)
    subprocess.run(["umount", "/mnt"], check=True)


def whole():
    start()
    install(kit=True)
    installed()


def cable():
    start()
    install(finish=False, stop_at=3)
    image = pieces("image")
    third = image["chunks"][3]
    # the client dies in the middle of a piece
    p = subprocess.Popen(["fastboot", "-s", SERIAL, "stage", f"{W}/image/{third['file']}"], stderr=subprocess.DEVNULL)
    time.sleep(0.03)
    p.kill()
    p.wait()
    time.sleep(0.5)
    check("answers after a client died", var("product") == "tokay" or var("product") == "tokay")
    # the cable comes out in the middle of a piece, three times
    for wait in (0.01, 0.03, 0.08):
        p = subprocess.Popen(["fastboot", "-s", SERIAL, "stage", f"{W}/image/{third['file']}"], stderr=subprocess.DEVNULL)
        time.sleep(wait)
        plug(False)
        time.sleep(0.5)
        p.kill()
        p.wait()
        plug(True)
        wait_usb()
        check(f"answers after the cable was out ({wait})", var("luma-state") == f"partial:{3 * (32 << 20)}", var("luma-state"))
    # a damaged piece, a piece in the wrong place, a repeated piece
    good, text = fb("stage", f"{W}/image/{image['chunks'][4]['file']}")
    refused("a piece that isn't the announced one", "chunk", "luma-write", str(third["offset"]), str(third["length"]), third["sha256"])
    refused("the same without data", "chunk", "luma-write", str(third["offset"]), str(third["length"]), third["sha256"])
    for _ in range(2):
        good, text = send("image", image["chunks"][0])
        check("a piece sent again", good, text)
    # the helper itself dies
    stop()
    start()
    check("a new helper knows how far it is", var("luma-state") == f"partial:{3 * (32 << 20)}", var("luma-state"))
    install(finish=False)
    # a piece rots on the storage before the image is read back
    p = image["chunks"][5]
    subprocess.run(["dd", "if=/dev/urandom", f"of={node('userdata')}", "bs=4096", "count=1", f"seek={p['offset'] // 4096 + 9}",
                    "oflag=direct", "conv=notrunc"], check=True, stderr=subprocess.DEVNULL)
    refused("finish finds it", "image", "luma-finish", image["sha256"])
    check("and says where", var("luma-bad") == str(p["offset"]), var("luma-bad"))
    check("and counts it no longer", have() == p["offset"])
    good, text = send("image", p)
    check("sent again", good, text)
    good, text = oem("luma-finish", image["sha256"])
    check("finish", good, text)
    installed()


def resume():
    """Used with power cuts: go on from whatever is there."""
    start()
    install(quiet=True)
    say("INSTALLED")
    installed()


def again():
    """A finished phone gets another image, then the first one again."""
    start()
    check("starts as done", var("luma-state") == "done", var("luma-state"))
    session()
    image = pieces("image")
    good, text = oem("luma-begin", image["sha256"], str(image["bytes"]))
    check("begin again after done", good, text)
    check("stays done", have() == "done", have())
    good, text = oem("luma-begin", image["sha256"], str(image["bytes"]), "new")
    check("begin afresh after done", good, text)
    check("starts from 0", have() == 0, have())
    good, text = send("image", image["chunks"][0])
    check("a piece", good and have() == 32 << 20, text)
    good, text = oem("luma-begin", image["sha256"], str(image["bytes"]), "new")
    check("begin afresh", good and have() == 0, text)
    check("and names the image", var("luma-image") == image["sha256"], var("luma-image"))
    stop()
    start()
    install(quiet=True)
    installed()


def stand_in():
    """What the slot step needs of the installed system."""
    d = node("userdata")
    table = json.loads(subprocess.run(["sfdisk", "--sector-size", "4096", "-J", d], capture_output=True, check=True).stdout)
    root = [p for p in table["partitiontable"]["partitions"] if p["name"] == "LumaRoot"][0]
    os.makedirs("/mnt", exist_ok=True)
    subprocess.run(["mount", "-o", f"loop,offset={root['start'] * 4096},sizelimit={root['size'] * 4096}", d, "/mnt"], check=True)
    os.makedirs("/var/lib", exist_ok=True)
    os.symlink("/mnt/ostree/deploy/luma/var/lib/luma-phone", "/var/lib/luma-phone")
    os.makedirs("/dev/disk/by-partlabel", exist_ok=True)
    os.symlink(node("devinfo"), "/dev/disk/by-partlabel/devinfo")
    os.makedirs("/run/bin", exist_ok=True)
    # systemctl: marks the slot with the script the phones use today, or restarts.
    with open("/run/bin/systemctl", "w") as f:
        f.write(f"""#!/bin/sh
case "$1" in
start) sh {PROGRAMS}/boot-success.sh ;;
reboot) umount -l /mnt; sync; echo "## RESTART"; sleep 1; echo b > /proc/sysrq-trigger ;;
esac
""")
    os.chmod("/run/bin/systemctl", 0o755)
    os.environ["PATH"] = "/run/bin:" + os.environ["PATH"]
    shutil.copy("/usr/bin/sleep", "/run/bin/gnome-shell")


def slots():
    """The installed Luma's slot step, with a stand-in for its system."""
    stand_in()
    # The request itself, on attributes this storage lets one change.
    tool = lambda *a: subprocess.run([f"{PROGRAMS}/ufsattribute", *a], capture_output=True, text=True)
    check("attribute 0, the boot unit, is read", tool("0").stdout == "0\n", tool("0").stderr)
    before = tool("3").stdout.strip()
    check("an attribute is written and read back", tool("3", "5").stdout == "5\n", tool("3", "5").stderr)
    tool("3", before)
    p = subprocess.Popen([f"{PROGRAMS}/luma-phone-first-start"])
    wait_usb()
    check("reports over the cable", var("luma-first-start") == "starting", var("luma-first-start"))
    check("only answers questions", not oem("luma-check")[0])
    shell = subprocess.Popen(["/run/bin/gnome-shell", "1000"])
    last = ""
    for _ in range(1500):
        now = var("luma-first-start")
        if now and now != last:
            say(f"reports {now}")
            last = now
        if now and (now.startswith("done") or now.startswith("failed")):
            break
        time.sleep(0.1)
    p.kill()
    shell.kill()
    check("no failure", last.startswith("done"), last)
    say("record " + json.dumps(json.load(open("/var/lib/luma-phone/boot-slots.json"))))
    subprocess.run(["umount", "/mnt"], check=True)


def screen():
    start()
    install(finish=False, stop_at=6, quiet=True)
    time.sleep(1)
    subprocess.run("ls -la /dev/fb* /dev/tty0 /dev/dri; dmesg | grep -i -E 'luma-phone|bochs|fb0|drm'", shell=True)
    say("SCREEN")
    time.sleep(4)


def first():
    """The helper as the phone's first process: install, look at the screen,
    and restart into the bootloader."""
    open("/run/ready", "w").close()
    wait_usb()
    check("the helper is the first process", b"luma-phone-helper" in open("/proc/1/cmdline", "rb").read())
    worker = [p for p in os.listdir("/proc") if p.isdigit() and p != "1" and open(f"/proc/{p}/comm").read() in ("exe\n", "luma-phone-help\n")]
    check("and runs a second copy for the work", len(worker) == 1, worker)
    session()
    good, text = oem("luma-check")
    check("luma-check", good, text)
    image = pieces("image")
    good, text = oem("luma-begin", image["sha256"], str(image["bytes"]))
    check("luma-begin", good, text)
    for p in image["chunks"][:3]:
        good, text = send("image", p)
        check("piece", good, text)
    os.kill(int(worker[0]), signal.SIGKILL)
    time.sleep(3)
    wait_usb()
    check("the work goes on after a fault", var("luma-state") == f"partial:{3 * (32 << 20)}", var("luma-state"))
    install(quiet=True, finish=False, stop_at=7)
    time.sleep(3)
    say("SCREEN")
    time.sleep(8)
    install(quiet=True)
    good, text = fb("reboot-bootloader")
    say("RESTART")
    time.sleep(20)
    check("restarts", False)


def surroundings():
    """The battery, the helper's settings and the Wi-Fi driver's line."""
    battery(81)
    os.makedirs("/sys/class/power_supply", exist_ok=True)
    subprocess.run(["mount", "--bind", "/run/ps", "/sys/class/power_supply"], check=True)
    config()
    kmsg(CHIP)


if __name__ == "__main__":
    surroundings()
    for name in sys.argv[1:]:
        say(f"scenario {name}")
        globals()[name]()
    subprocess.run(["sync"])
    say("END")
