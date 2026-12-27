#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Inside the phone's VM. What runs is on the kernel's command line:

  phone.bootloader   the pretend phone's bootloader, on this phone's real cable
  phone.helper       luma-phone-helper, started again when it ends (as its own
                     first process does on a phone)
  phone.luma         luma-phone-first-start, with a stand-in for its system
"""
import glob, hashlib, json, os, subprocess, sys, threading, time

sys.path.insert(0, "/w")
import cable
import guest
from guest import PROGRAMS, W, node, say

WORDS = open("/proc/cmdline").read().split()
SERIAL = [w.split("=")[1] for w in WORDS if w.startswith("androidboot.serialno=")][0]


def messages():
    """What the programs write into the kernel's log, onto the console."""
    with open("/dev/kmsg", "rb", buffering=0) as f:
        while True:
            try:
                line = f.read(8192).decode(errors="replace")
            except OSError:
                continue
            if "luma-phone:" in line:
                say("log " + line.split("luma-phone:", 1)[1].splitlines()[0].strip())


def orders(program):
    """`restart-helper` from the test."""
    last = 0
    while True:
        time.sleep(0.05)
        try:
            number, word = open(f"{W}/orders").read().split()
        except (OSError, ValueError):
            continue
        if int(number) > last:
            last = int(number)
            if word == "restart-helper":
                say("the helper is killed")
                program[0].kill()


def memory(pid):
    status = open(f"/proc/{pid}/status").read()
    return int([l for l in status.splitlines() if l.startswith("VmHWM")][0].split()[1]) // 1024


def bootloader():
    v = json.load(open(f"{W}/versions.json"))
    state = f"bootloader={v['bootloader']},radio={v['radio']}" + ("" if "phone.locked" in WORDS else ",unlocked")
    run = subprocess.run([f"{PROGRAMS}/luma-pretend-usb", "usbip-vudc.0", "pixel-9", state, "0", SERIAL, "/run"], stdout=subprocess.PIPE, text=True)
    word = run.stdout.strip()
    digest = hashlib.sha256(open("/run/started.img", "rb").read()).hexdigest() if word == "memory" else ""
    say(f"NEXT {word} {digest}".strip())


def most_memory(pid, running):
    most = 0
    while running():
        try:
            now = memory(pid)
        except (OSError, IndexError):
            return
        if now > most + 4:
            most = now
            say(f"memory {most} MB")
        time.sleep(0.5)


def helper():
    program = [None]
    threading.Thread(target=orders, args=(program,), daemon=True).start()
    while True:
        program[0] = subprocess.Popen([f"{PROGRAMS}/luma-phone-helper"])
        most_memory(program[0].pid, lambda: program[0].poll() is None)
        program[0].wait()
        time.sleep(1)


def luma():
    guest.stand_in()
    base = "/mnt/ostree/deploy/luma"
    receipt = json.load(open("/var/lib/luma-phone/receipt.json"))
    lists = [json.load(open(p)) for p in glob.glob(f"{W}/config/android/*.json")]
    version = [v for v in lists if v["fingerprint"] == receipt["android"]][0]
    want = {f["to"]: f["sha256"] for f in version["files"] + version["wifi"][0]["files"]}
    digest = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    store = f"{base}/var/lib/luma-fold/firmware"
    got = {os.path.relpath(os.path.join(r, f), store): digest(os.path.join(r, f)) for r, _, names in os.walk(store) for f in names}
    guest.check(f"{len(want)} firmware files, byte for byte", got == want == receipt["firmware"])
    guest.check("Luma's boot image is there", digest("/var/lib/luma-phone/boot.img") == receipt["boot"])
    files = sorted(glob.glob(f"{base}/deploy/file*"))
    same = [open(f, "rb").read() == hashlib.shake_256(str(i).encode()).digest(1 << 20) * 2 for i, f in enumerate(files)]
    # A real Luma has none of these; the helper has compared it as a whole.
    guest.check(f"{len(files)} files of the image, byte for byte", all(same) and (files or os.path.exists("/mnt/ostree/repo/config")))
    old = os.path.exists("/var/lib/luma-phone/used")
    say("used before" if old else "never used before")
    if os.path.exists("/var/lib/luma-phone/reported") and "phone.report" not in WORDS:
        # The unit has a condition: done is done.
        say("first start is over already")
        time.sleep(3600)
    first = subprocess.Popen([f"{PROGRAMS}/luma-phone-first-start"])
    time.sleep(3)
    subprocess.Popen(["/run/bin/gnome-shell", "3600"])
    while not os.path.exists("/var/lib/luma-phone/boot-slots.json"):
        time.sleep(0.2)
    say("record " + json.dumps(json.load(open("/var/lib/luma-phone/boot-slots.json"))))
    open("/var/lib/luma-phone/used", "w").close()
    subprocess.run(["sync"])
    say("SLOTS DONE")
    first.wait()
    say(f"first start ended {first.returncode}")


if __name__ == "__main__":
    cable.address(cable.PHONE)
    threading.Thread(target=cable.phone_end, daemon=True).start()
    threading.Thread(target=messages, daemon=True).start()
    guest.surroundings()
    say("the phone is on")
    if "phone.first" in WORDS:
        # The helper is the first process; this one only carries the cable.
        open("/run/ready", "w").close()
        while True:
            for path in glob.glob("/proc/[0-9]*/comm"):
                pid = int(path.split("/")[2])
                try:
                    name = open(path).read().strip()
                except OSError:
                    continue  # it ended meanwhile
                if pid > 1 and name in ("exe", "luma-phone-help"):
                    most_memory(pid, lambda: True)
            time.sleep(1)
    {"phone.bootloader": bootloader, "phone.helper": helper, "phone.luma": luma}[[w for w in WORDS if w in ("phone.bootloader", "phone.helper", "phone.luma")][0]]()
