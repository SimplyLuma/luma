#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""check-image-start.py BOOT_IMG_OR_IMAGE [--load ADDR] [--steps N]

Start a kernel that carries its device tree in an emulator, exactly as it is,
and compare the memory with the file: nothing may write into the device tree,
the built-in start-up files or, as page-table entries, anywhere else.

An arm64 kernel whose tree lies inside the Image maps 2 MiB from the tree on
before it maps itself. Without the check in map_fdt() (arch/arm64/kernel/pi/
map_kernel.c) that takes the 2 MiB block entries of the Image for tables and
fills the start of the next block with entries. Exit status: 0 untouched, 1 not.
"""
import argparse
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time

BLOCK = 0x200000


def read_image(path):
    data = open(path, "rb").read()
    if data[:8] == b"ANDROID!":
        size = struct.unpack("<I", data[8:12])[0]
        data = subprocess.run(["lz4", "-dc"], input=data[4096:4096 + size],
                              stdout=subprocess.PIPE, check=True).stdout
    if data[0x38:0x3C] != b"ARMd":
        raise SystemExit("not an arm64 kernel Image")
    return data


def find_tree(image):
    found = []
    for m in re.finditer(b"\xd0\x0d\xfe\xed", image):
        o = m.start()
        size = struct.unpack(">I", image[o + 4:o + 8])[0]
        if image[o + 20:o + 28] == b"\0\0\0\x11\0\0\0\x10" and 40000 < size < BLOCK:
            found.append((o, size))
    if len(found) != 1:
        raise SystemExit(f"device trees inside the Image: {len(found)}, want 1")
    return found[0]


def startup_files(image):
    """[(name, header offset, end)] of the uncompressed built-in cpio"""
    out = []
    first = re.search(rb"070701[0-9A-Fa-f]{104}", image)
    p = first.start() if first else len(image)
    while image[p:p + 6] == b"070701":
        v = [int(image[p + 6 + 8 * n:p + 14 + 8 * n], 16) for n in range(13)]
        name = image[p + 110:p + 110 + v[11] - 1].decode(errors="replace")
        end = p + ((110 + v[11] + 3) & ~3) + ((v[6] + 3) & ~3)
        out.append((name, p, end))
        if name == "TRAILER!!!":
            break
        p = end
    return out


def ranges(a, b, lo, hi):
    out = []
    for i in range(lo & ~15, hi, 16):
        if a[i:i + 16] != b[i:i + 16]:
            if out and i - out[-1][1] <= 256:
                out[-1][1] = i + 16
            else:
                out.append([i, i + 16])
    return out


def entries(image, mem, load):
    """runs of page entries that map the Image itself, over data at its 2 MiB marks"""
    out = []
    for mark in range(BLOCK, len(mem), BLOCK):
        if not any(image[mark:mark + 4096]):
            continue    # empty in the file: room for the kernel's own page tables
        words = struct.unpack("<512Q", mem[mark:mark + 4096].ljust(4096, b"\0"))
        hit = [i for i, w in enumerate(words)
               if w & 3 == 3 and w & 0xFFFFFFF000 == load + mark + i * 4096]
        if len(hit) >= 8:
            out.append((mark + hit[0] * 8, mark + hit[-1] * 8 + 8, words[hit[0]]))
    return out


def main():
    ap = argparse.ArgumentParser(description="Does a kernel with its device tree inside write over itself at start?")
    ap.add_argument("image")
    ap.add_argument("--load", type=lambda x: int(x, 0), default=0x80000000)
    ap.add_argument("--steps", type=int, default=16)
    ap.add_argument("--qemu", default="qemu-system-aarch64")
    args = ap.parse_args()

    image = read_image(args.image)
    tree, size = find_tree(image)
    files = startup_files(image)
    parts = [("device tree", tree, tree + size)]
    if files:
        parts.append(("start-up files", files[0][1], files[-1][2]))
    mark = (tree // BLOCK + 1) * BLOCK
    print(f"tree at Image+{tree:#x}, {size:#x} bytes; {len(files)} start-up files; "
          + (f"without the fix {(tree + BLOCK - mark) // 512:#x} bytes at Image+{mark:#x} would be hit"
             if tree % BLOCK else "tree on a 2 MiB mark"))

    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR", "/var/tmp")) as tmp:
        raw, dump, sock = (os.path.join(tmp, n) for n in ("Image", "mem", "qmp"))
        open(raw, "wb").write(image)
        qemu = subprocess.Popen(
            [args.qemu, "-M", "virt,gic-version=3", "-cpu", "max,pauth-impdef=on", "-m", "2048",
             "-display", "none", "-serial", "null", "-monitor", "none", "-no-reboot", "-S",
             "-device", f"loader,file={raw},addr={args.load:#x},force-raw=on",
             "-device", f"loader,addr={args.load:#x},cpu-num=0",
             "-qmp", f"unix:{sock},server,nowait"])
        try:
            conn = socket.socket(socket.AF_UNIX)
            for _ in range(100):
                try:
                    conn.connect(sock)
                    break
                except OSError:
                    time.sleep(0.1)
            chan = conn.makefile("rw")
            chan.readline()

            def qmp(command, **kw):
                chan.write(json.dumps({"execute": command, "arguments": kw}) + "\n")
                chan.flush()
                while True:
                    reply = json.loads(chan.readline())
                    if "error" in reply:
                        raise SystemExit(f"{command}: {reply['error']}")
                    if "return" in reply:
                        return reply["return"]

            def memory():
                qmp("pmemsave", val=args.load, size=len(image), filename=dump)
                return open(dump, "rb").read()

            qmp("qmp_capabilities")
            if memory() != image:
                raise SystemExit("the emulator did not load the file as it is")
            print("before the first instruction: memory equals the file")
            bad = False
            pcs = set()
            for step in range(args.steps):
                qmp("cont")
                time.sleep(0.06)
                qmp("stop")
                m = re.search(r"PC=([0-9a-f]+)", qmp("human-monitor-command",
                              **{"command-line": "info registers"}))
                pcs.add(int(m.group(1), 16))
                mem = memory()
                for lo, hi, word in entries(image, mem, args.load):
                    bad = True
                    print(f"  HIT  page entries at Image+{lo:#x}..{hi:#x} ({hi - lo:#x} bytes), first {word:#018x}")
                for what, lo, hi in parts:
                    for a, b in ranges(image, mem, lo, hi)[:5]:
                        bad = True
                        names = sorted({n for n, s, e in files if s < b and e > a})
                        print(f"  HIT  {what}: Image+{a:#x}..{b:#x} changed {' '.join(names)}")
                if bad:
                    break
            high = [p for p in pcs if p >> 48 == 0xFFFF or p >> 52 == 0xFFF]
            print(f"stopped after {step + 1} looks, kernel running from its own mapping: "
                  f"{'yes' if high else 'NO'}")
            if not high and not bad:
                raise SystemExit("the kernel never got as far as its own mapping: no result")
        finally:
            qemu.kill()
            qemu.wait()
    print("START-DAMAGED" if bad else
          "START-CLEAN: device tree and start-up files are untouched, no stray page entries")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
