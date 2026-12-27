#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Inside the computer's VM: a port for the cable, a web server with a release,
the installer as a program and as a page in Chromium. It does what the test
writes into /ctl/orders, one JSON list per line."""
import glob, json, os, signal, subprocess, sys, threading, time, urllib.parse, urllib.request

sys.path.insert(0, "/ctl")
import cable

BIN, SITE, OUT = "/w/target/release", "/w/site", "/ctl"
going = {}
card = ""


def log(name):
    return open(f"{OUT}/{name}", "ab", buffering=0)


def server(on):
    if not on and "server" in going:
        going.pop("server").kill()
    elif on and "server" not in going:
        going["server"] = subprocess.Popen([f"{BIN}/luma-phone-publish", "serve", SITE, "8000"], stderr=subprocess.DEVNULL)


def program(name, release, *more):
    key = open(f"{SITE}/{release}/test-key.pub").read().strip()
    going["program"] = subprocess.Popen(
        [f"{BIN}/luma-phone-install", "--json", "--drafts", "--test-key", key, "--catalogue", f"http://localhost:8000/{release}/catalog.json", *more],
        stdin=subprocess.PIPE, stdout=log(name), stderr=subprocess.STDOUT)


def contract(name, release):
    going["program"] = subprocess.Popen([f"{BIN}/luma-phone-install", "--contract", release if release == "first-start" else f"{SITE}/{release}"], stdout=log(name), stderr=subprocess.STDOUT)


def look(name, release):
    going["program"] = subprocess.Popen([f"{BIN}/luma-phone-check", f"{SITE}/{release}"], stdin=subprocess.PIPE, stdout=log(name), stderr=subprocess.STDOUT)


def answer(word):
    going["program"].stdin.write(f"{word}\n".encode())
    going["program"].stdin.flush()


def end_program():
    p = going.pop("program", None)
    if p:
        p.kill()
        p.wait()


def tools(path, method="GET"):
    port = open("/run/chromium/DevToolsActivePort").read().splitlines()[0]
    request = urllib.request.Request(f"http://127.0.0.1:{port}/json/{path}", method=method)
    return urllib.request.urlopen(request, timeout=10).read().decode()


def browser(name):
    going["browser"] = subprocess.Popen(
        ["chromium-browser", "--headless=new", "--no-sandbox", "--disable-gpu", "--enable-logging=stderr", "--user-data-dir=/run/chromium",
         "--remote-debugging-port=0", "about:blank"], stdout=log(name), stderr=subprocess.STDOUT)
    for _ in range(200):
        if os.path.exists("/run/chromium/DevToolsActivePort"):
            break
        time.sleep(0.1)


def page(release, more=""):
    key = open(f"{SITE}/{release}/test-key.pub").read().strip()
    q = f"run=1&phone=usb&catalogue={release}/catalog.json&key={urllib.parse.quote(key)}{more}"
    tools("new?" + urllib.parse.quote(f"http://localhost:8000/?{q}", safe=":/?="), "PUT")


def close_page():
    for t in json.loads(tools("list")):
        if t["type"] == "page" and "localhost:8000" in t["url"]:
            tools("close/" + t["id"])


def end_browser():
    p = going.pop("browser", None)
    if p:
        p.terminate()
        p.wait()
    subprocess.run(["rm", "-rf", "/run/chromium"])


def second_phone(on):
    if on:
        going["second"] = subprocess.Popen([f"{BIN}/luma-pretend-usb", "dummy_udc.0", "pixel-9", "", "64", "PRETEND0002"], stderr=subprocess.DEVNULL)
    else:
        going.pop("second").kill()
        for g in glob.glob("/sys/kernel/config/usb_gadget/phone*/UDC"):
            open(g, "w").write("\n")


def forget():
    """A new person at another computer."""
    subprocess.run(["rm", "-rf", "/run/state"])


def memory():
    """Proportional share of memory, in MB, of each part of what runs."""
    out = {}
    for p in glob.glob("/proc/[0-9]*"):
        try:
            words = open(f"{p}/cmdline").read().replace("\0", " ").split() or [""]
            share = int(open(f"{p}/smaps_rollup").read().split("Pss:")[1].split()[0]) // 1024
        except (OSError, IndexError):
            continue
        if words[0].endswith("luma-phone-install"):
            kind = "program"
        elif "chrom" in words[0]:
            kind = "browser " + next((w[7:] for w in words if w.startswith("--type=")), "main")
        else:
            continue
        out[kind] = out.get(kind, 0) + share
    return out


def watch():
    """Bytes over the cable and memory, twice a second."""
    with log("numbers") as f:
        while True:
            sent = int(open(f"/sys/class/net/{card}/statistics/tx_bytes").read())
            f.write((json.dumps({"at": time.time(), "sent": sent, **memory()}) + "\n").encode())
            time.sleep(0.5)


def main():
    global card
    os.environ["XDG_STATE_HOME"] = "/run/state"
    os.makedirs("/etc/chromium/policies/managed", exist_ok=True)
    devices = [{"devices": [{"vendor_id": 0x18D1, "product_id": 0x4EE0}], "urls": ["http://localhost:8000"]}]
    json.dump({"WebUsbAllowDevicesForUrls": devices}, open("/etc/chromium/policies/managed/usb.json", "w"))
    card = cable.address(cable.COMPUTER)
    plugged = lambda: open("/ctl/cable").read().strip() == "in"
    threading.Thread(target=cable.computer_end, args=(plugged,), daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    server(True)
    print("## the computer is on", flush=True)
    seen = 0
    while True:
        lines = open("/ctl/orders").read().split("\n")[:-1]
        for line in lines[seen:]:
            name, *arguments = json.loads(line)
            try:
                globals()[name](*arguments)
                done = "ok"
            except Exception as e:
                done = f"{type(e).__name__}: {e}"
            with log("answers") as f:
                f.write((json.dumps([name, done]) + "\n").encode())
        seen = len(lines)
        time.sleep(0.05)


main()
