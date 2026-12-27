#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""Make a small stand-in for Luma's phone image, or split a real one, and pack
it in pieces as the computer side does.

  mkimage.py small OUT [MIB]      a disk with LumaBoot and LumaRoot
  mkimage.py split FILE OUT       pieces of FILE
"""
import hashlib, json, os, subprocess, sys

PIECE = 32 << 20


def split(path, out, piece=PIECE):
    os.makedirs(out, exist_ok=True)
    whole, chunks = hashlib.sha256(), []
    with open(path, "rb") as f:
        while data := f.read(piece):
            whole.update(data)
            name = f"{len(chunks):05}.zst"
            packed = subprocess.run(["zstd", "-q", "-3", "-T4", "-c"], input=data, capture_output=True, check=True).stdout
            open(f"{out}/{name}", "wb").write(packed)
            chunks.append({"file": name, "offset": f.tell() - len(data), "length": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    json.dump({"bytes": sum(c["length"] for c in chunks), "sha256": whole.hexdigest(), "chunks": chunks}, open(f"{out}/list.json", "w"), indent=1)
    print(out, len(chunks), "pieces", whole.hexdigest())


def small(out, mib):
    os.makedirs(f"{out}/root/ostree/deploy/luma/var/lib", exist_ok=True)
    os.makedirs(f"{out}/root/ostree/deploy/luma/deploy", exist_ok=True)
    for i in range(mib // 4):
        with open(f"{out}/root/ostree/deploy/luma/deploy/file{i:04}", "wb") as f:
            f.write(hashlib.shake_256(str(i).encode()).digest(1 << 20) * 2)
    image = f"{out}/image.raw"
    boot, total = 64 << 20, mib << 20
    with open(image, "wb") as f:
        f.truncate(total)
    script = f"label: gpt\nstart=256, size={boot // 4096}, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name=LumaBoot\n" \
             "type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, name=LumaRoot\n"
    subprocess.run(["sfdisk", "-q", "--sector-size", "4096", image], input=script.encode(), check=True)
    table = json.loads(subprocess.run(["sfdisk", "--sector-size", "4096", "-J", image], capture_output=True, check=True).stdout)
    root = table["partitiontable"]["partitions"][1]
    subprocess.run(["mkfs.ext4", "-q", "-b", "4096", "-L", "LumaRoot", "-d", f"{out}/root", "-E", f"offset={root['start'] * 4096}",
                    image, f"{root['size'] * 4}k"], check=True)
    split(image, f"{out}/image")
    for name, size in (("boot", 64 << 20), ("kit", 40 << 20)):
        with open(f"{out}/{name}.raw", "wb") as f:
            f.write(b"ANDROID!" + hashlib.shake_256(name.encode()).digest(size - 8))
        split(f"{out}/{name}.raw", f"{out}/{name}")
    subprocess.run(["rm", "-rf", f"{out}/root"])


if sys.argv[1] == "small":
    small(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 512)
else:
    split(sys.argv[2], sys.argv[3])
