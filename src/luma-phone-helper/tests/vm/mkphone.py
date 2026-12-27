#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""Make the storage of a pretend Pixel 9 for the VM tests.

  mkphone.py STOCK OUT

STOCK holds files of a factory image that is on this machine already: the
bootloader package (its partition tables), vendor.img, vendor_dlkm.img,
modem.img, android-info.txt, boot.img, init_boot.img, vendor_boot.img, dtbo.img, vbmeta.img, vbmeta_vendor.img and,
in fw/, the loose bootloader stages. OUT gets lun0.img to lun3.img, sparse,
with 4096-byte blocks. The partitions that hold a phone's identity are filled
with made-up bytes that depend on their name only.
"""
import glob, hashlib, json, os, re, struct, subprocess, sys

stock, out = sys.argv[1], sys.argv[2]
SECTOR = 4096
TOTAL = 128_000_000_000 // (1 << 20) * (1 << 20)
TYPES = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"


def tables():
    """The four partition tables inside the bootloader package (FBPK)."""
    data = open(glob.glob(f"{stock}/bootloader-*.img")[0], "rb").read()
    assert data[:4] == b"FBPK"
    head, entry = struct.unpack_from("<II", data, 8)
    luns = []
    for at in range(head, head + 17 * entry, entry):
        name = data[at + 4:at + 40].split(b"\0")[0].decode()
        offset, size = struct.unpack_from("<I", data, at + 80)[0], struct.unpack_from("<I", data, at + 88)[0]
        if not name.startswith("partition:"):
            continue
        t = data[offset:offset + size]
        parts = []
        for i in range(struct.unpack_from("<I", t, 16)[0]):
            e = t[64 + 136 * i:][:136]
            parts.append((e[12:48].split(b"\0")[0].decode(), struct.unpack_from("<Q", e, 0)[0]))
        luns.append(parts)
    return luns


def made_up(name, size):
    return hashlib.shake_256(b"made up: " + name.encode()).digest(size)


def image(name):
    base = name[:-2] if name[-2:] in ("_a", "_b") else name
    if base in ("boot", "init_boot", "vendor_boot", "vendor_kernel_boot", "dtbo", "vbmeta", "vbmeta_vendor", "vbmeta_system") and os.path.exists(f"{stock}/{base}.img"):
        return open(f"{stock}/{base}.img", "rb").read()
    path = f"{stock}/fw/{base}.img"
    if os.path.exists(path):
        return open(path, "rb").read()
    return None


os.makedirs(out, exist_ok=True)
layout = {}
for lun, parts in enumerate(tables()):
    path = f"{out}/lun{lun}.img"
    lines, at, sizes = [], 256, []
    for name, size in parts:
        size = size // SECTOR * SECTOR
        sizes.append((name, size))
    whole = TOTAL if lun == 0 else (at + 64) * SECTOR + sum(s for _, s in sizes) + (1 << 20)
    whole = whole // (1 << 20) * (1 << 20) + (1 << 20)
    with open(path, "wb") as f:
        f.truncate(whole)
    for name, size in sizes:
        if name == "userdata":
            size = whole - 64 * SECTOR - at * SECTOR
            size = size // (1 << 20) * (1 << 20)
        lines.append(f"start={at}, size={size // SECTOR}, type={TYPES}, name={name}")
        layout[name] = {"lun": lun, "start": at * SECTOR, "size": size}
        at += size // SECTOR
    script = "label: gpt\nfirst-lba: 256\n" + "\n".join(lines) + "\n"
    subprocess.run(["sfdisk", "-q", "--sector-size", "4096", path], input=script.encode(), check=True)

super_size = layout["super"]["size"]
assert super_size == 8531214336, super_size
most = super_size // 2 - (8 << 20)
command = ["lpmake", "--device-size", str(super_size), "--metadata-size", "65536", "--metadata-slots", "3",
           "--super-name", "super", "--virtual-ab", "--output", f"{out}/super.img"]
for slot in "ab":
    command += ["--group", f"group_{slot}:{most}"]
    for name in ("system", "vendor", "vendor_dlkm", "product"):
        file = f"{stock}/{name}.img"
        size = os.path.getsize(file) if slot == "a" and os.path.exists(file) else 0
        command += ["--partition", f"{name}_{slot}:readonly:{size}:group_{slot}"]
        if size:
            command += ["--image", f"{name}_{slot}={file}"]
subprocess.run(command, check=True, stderr=subprocess.DEVNULL)



def updated(path):
    """Mark every partition as Android's own updates do. The marks stay for good,
    so this is what most phones look like."""
    with open(path, "r+b") as f:
        for copy in range(2):
            for slot in range(3):
                at = 12288 + (copy * 3 + slot) * 65536
                f.seek(at)
                block = bytearray(f.read(65536))
                head, size = struct.unpack_from("<I", block, 8)[0], struct.unpack_from("<I", block, 44)[0]
                first, count, entry = struct.unpack_from("<III", block, 80)
                for i in range(count):
                    e = head + first + i * entry
                    if struct.unpack_from("<I", block, e + 44)[0]:
                        struct.pack_into("<I", block, e + 36, struct.unpack_from("<I", block, e + 36)[0] | 4)
                block[48:80] = hashlib.sha256(block[head:head + size]).digest()
                block[12:44] = bytes(32)
                block[12:44] = hashlib.sha256(block[:head]).digest()
                f.seek(at)
                f.write(block)


updated(f"{out}/super.img")
files = [open(f"{out}/lun{i}.img", "r+b") for i in range(4)]
for name, p in layout.items():
    f = files[p["lun"]]
    f.seek(p["start"])
    if name == "userdata":
        continue
    if name == "super":
        subprocess.run(["dd", f"if={out}/super.img", f"of={out}/lun0.img", "bs=1M", "conv=notrunc,sparse",
                        "oflag=seek_bytes", f"seek={p['start']}", "status=none"], check=True)
    elif name.startswith("modem_"):
        import io, tarfile
        tar = tarfile.open(f"{stock}/modem.img")
        body = max(tar.getmembers(), key=lambda m: m.size)
        f.write(bytes(1024) + tar.extractfile(body).read())
    elif name == "devinfo":
        d = bytearray(b"DEVI" + made_up(name, p["size"] - 4))
        d[48:56] = bytes([7, 0x1E, 0, 0, 2, 0x1A, 0, 0])
        f.write(d)
    else:
        data = image(name)
        if data is None:
            data = made_up(name, p["size"])
        assert len(data) <= p["size"], name
        f.write(data)
for f in files:
    f.close()
start = open(f"{stock}/vendor.img", "rb").read(8192)
with open(f"{out}/super.img", "rb") as f:
    vendor = next(at for at in range(0, 64 << 20, SECTOR) if f.seek(at) == at and f.read(8192) == start)
os.remove(f"{out}/super.img")
# What this phone's bootloader says about itself.
versions = dict(re.findall(r"require version-(\w+)=(.+)", open(f"{stock}/android-info.txt").read()))
build = subprocess.run(["debugfs", "-R", "cat /build.prop", f"{stock}/vendor.img"], capture_output=True, text=True, check=True).stdout
blocks = subprocess.run(["debugfs", "-R", "blocks /firmware/aoc.bin", f"{stock}/vendor.img"], capture_output=True, text=True, check=True).stdout.split()
json.dump({"bootloader": versions["bootloader"], "radio": versions["baseband"],
           "android": re.search(r"^ro\.vendor\.build\.fingerprint=(.+)$", build, re.M)[1],
           # A byte in the middle of aoc.bin, counted from the start of super.
           "aoc_at": vendor + int(blocks[1000]) * SECTOR + 99}, open(f"{out}/versions.json", "w"))
json.dump(layout, open(f"{out}/layout.json", "w"), indent=1)
print(len(layout), "partitions, userdata", layout["userdata"]["size"])
