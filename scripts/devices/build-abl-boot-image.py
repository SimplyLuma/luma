#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build an Android-bootloader (ABL) boot image for a device on the Luma base.

For devices whose SoC boots `android-boot-v2` images (socs/<vendor>/<family>/
soc.toml [boot]) and whose kernel has every root-path driver built in, so the
ramdisk carries no modules. The image holds:

  kernel   the kernel build's Image.gz (scripts/kernel/build-device-kernel.sh)
  dtb      that build's DTB; its root compatible must name a [kit] compatible,
           and it must carry qcom,msm-id and qcom,board-id (ABL picks the DTB by them)
  ramdisk  ONE reproducible newc archive (gzip): the phone initramfs base
           (device.toml [initramfs] ramdisk_sha256: postmarketOS initramfs with
           the Luma overlay) with its device-specific files removed (kernel
           modules, deviceinfo, firmware anchors, cleanup hooks), plus this
           device's deviceinfo, [initramfs] init_functions as /init_functions.sh
           and the shared OSTree boot resolver (scripts/mobile/common/initramfs)
  cmdline  boot.toml [cmdline] args, then pmos_root_uuid/pmos_boot_uuid of the
           generic phone userdata image and ostree=/ostree/root.a (the slot link
           the resolver points at ostree's default deployment on every boot)

then an AVB hash footer as boot.toml [avb] says, padded to the boot partition.
The result is unpacked again and checked the way the bootloader reads it.

usage: build-abl-boot-image.py --device VENDOR/CODENAME --kernel Image.gz --dtb FILE
           --base-ramdisk FILE --output boot.img [--record FILE]

Needs AOSP's mkbootimg.py, unpack_bootimg.py and avbtool.py (MKBOOTIMG,
UNPACK_BOOTIMG, AVBTOOL; default: on PATH).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import shlex
import struct
import subprocess
import sys
import tempfile
import tomllib
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The generic phone userdata image's filesystems (scripts/mobile/build-phone-userdata.sh).
ROOT_UUID = "03797c05-cf87-4eda-adc4-6ce111baf2d3"
BOOT_UUID = "032D-57AD"
SHARED = ROOT / "scripts/mobile/common/initramfs"
# Device-specific files of the base initramfs, removed before the overlay.
DROP_PREFIXES = ("usr/lib/modules/", "lib/modules/", "usr/share/deviceinfo/", "hooks-cleanup/")
DROP_FILES = {"usr/lib/modules", "lib/modules", "usr/share/deviceinfo", "usr/share/misc/source_deviceinfo",
              "etc/luma-fp6-firmware-manifest.sha256", "etc/luma-firmware-manifest.sha256"}
# What the shared resolver and init_functions.sh need from the base (busybox ash, the
# postmarketOS init and ostree-prepare-root), and the OSTree-mode marker they test.
BASE_REQUIRED = ("init", "usr/bin/busybox", "usr/lib/ostree/ostree-prepare-root", "etc/luma-fp6-ostree")


class BootError(Exception):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def toml(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


# --- newc cpio ---------------------------------------------------------------

def gunzip_all(data: bytes) -> bytes:
    """Concatenated gzip members (and zero padding between them) -> one stream."""
    out, i = [], 0
    while i < len(data):
        if data[i] == 0:
            i += 1
            continue
        d = zlib.decompressobj(31)
        out.append(d.decompress(data[i:]))
        if not d.eof:
            raise BootError("truncated gzip member in the base ramdisk")
        i = len(data) - len(d.unused_data)
    return b"".join(out)


def read_newc(stream: bytes) -> list[dict]:
    """Every entry of every archive in stream, in order (TRAILER!!! entries dropped)."""
    entries, i = [], 0
    while i < len(stream):
        if stream[i:i + 6] != b"070701":
            if stream[i] == 0:
                i += 1
                continue
            raise BootError(f"not a newc archive at offset {i}")
        h = [int(stream[i + 6 + 8 * n:i + 14 + 8 * n], 16) for n in range(13)]
        namesize, size = h[11], h[6]
        name = stream[i + 110:i + 110 + namesize - 1].decode()
        start = (i + 110 + namesize + 3) & ~3
        data = stream[start:start + size]
        i = (start + size + 3) & ~3
        if name == "TRAILER!!!":
            continue
        entries.append({"name": name.removeprefix("./"), "mode": h[1], "nlink": h[4],
                        "devmajor": h[7], "devminor": h[8], "rdevmajor": h[9], "rdevminor": h[10],
                        "ino": h[0], "data": data})
    return entries


def unlink_hardlinks(entries: list[dict]) -> list[dict]:
    """Give every member of a hard-link group the group's data and nlink 1.

    In newc only the last member of a group carries the data, and the kernel
    links later names to the first one it saw; reordering entries would lose
    the data, so the archive written here has no hard links."""
    data = {}
    for e in entries:
        if e["nlink"] > 1 and not e["mode"] & 0o040000 and e["data"]:
            data[(e["devmajor"], e["devminor"], e["ino"])] = e["data"]
    out = []
    for e in entries:
        if e["nlink"] > 1 and not e["mode"] & 0o040000:
            e = dict(e, nlink=1, data=data.get((e["devmajor"], e["devminor"], e["ino"]), e["data"]))
        out.append(e)
    return out


def write_newc(entries: list[dict]) -> bytes:
    """Reproducible newc: uid/gid 0, mtime 0, fresh inode numbers."""
    out = io.BytesIO()

    def put(name: str, e: dict, ino: int) -> None:
        raw = name.encode() + b"\0"
        fields = [ino, e["mode"], 0, 0, e["nlink"], 0, len(e["data"]), e["devmajor"], e["devminor"],
                  e["rdevmajor"], e["rdevminor"], len(raw), 0]
        out.write(b"070701" + b"".join(b"%08X" % f for f in fields) + raw)
        out.write(b"\0" * (-(110 + len(raw)) % 4))
        out.write(e["data"])
        out.write(b"\0" * (-len(e["data"]) % 4))

    for n, e in enumerate(entries):
        put(e["name"], e, 300000 + n)
    put("TRAILER!!!", {"mode": 0, "nlink": 1, "devmajor": 0, "devminor": 0, "rdevmajor": 0,
                       "rdevminor": 0, "data": b""}, 0)
    data = out.getvalue()
    return data + b"\0" * (-len(data) % 512)


def file_entry(name: str, data: bytes, mode: int) -> dict:
    return {"name": name, "mode": 0o100000 | mode, "nlink": 1, "devmajor": 0, "devminor": 0,
            "rdevmajor": 0, "rdevminor": 0, "ino": 0, "data": data}


def dir_entry(name: str) -> dict:
    return {"name": name, "mode": 0o040755, "nlink": 2, "devmajor": 0, "devminor": 0,
            "rdevmajor": 0, "rdevminor": 0, "ino": 0, "data": b""}


def compose_ramdisk(base: list[dict], overlay: dict[str, tuple[bytes, int]]) -> tuple[bytes, list[str]]:
    """The base minus device-specific files, overlay files replacing or adding entries."""
    dropped = [e["name"] for e in base if e["name"] in DROP_FILES or e["name"].startswith(DROP_PREFIXES)]
    kept = [e for e in base if e["name"] not in DROP_FILES and not e["name"].startswith(DROP_PREFIXES)]
    by_name = {}
    for e in kept:                       # later entries replace earlier ones, as the kernel unpacks
        by_name[e["name"]] = e
    names = set(by_name)
    for path in BASE_REQUIRED:
        if path not in names:
            raise BootError(f"the base ramdisk lacks {path}")
    for name, (data, mode) in overlay.items():
        parts = name.split("/")
        for n in range(1, len(parts)):
            d = "/".join(parts[:n])
            if d not in by_name:
                by_name[d] = dir_entry(d)
        by_name[name] = file_entry(name, data, mode)
    return write_newc([by_name[n] for n in sorted(by_name)]), dropped


# --- device tree -------------------------------------------------------------

def fdt_root_properties(dtb: bytes) -> dict[str, bytes]:
    if dtb[:4] != b"\xd0\x0d\xfe\xed":
        raise BootError("the DTB is not a flattened device tree")
    off_struct, off_strings = struct.unpack(">II", dtb[8:16])
    i, depth, props = off_struct, 0, {}
    while True:
        (token,) = struct.unpack(">I", dtb[i:i + 4])
        i += 4
        if token == 1:                                   # FDT_BEGIN_NODE
            end = dtb.index(b"\0", i)
            i = (end + 4) & ~3
            depth += 1
        elif token == 2:                                 # FDT_END_NODE
            depth -= 1
            if depth == 0:
                return props
        elif token == 3:                                 # FDT_PROP
            length, nameoff = struct.unpack(">II", dtb[i:i + 8])
            i += 8
            value = dtb[i:i + length]
            i = (i + length + 3) & ~3
            if depth == 1:
                name = dtb[off_strings + nameoff:dtb.index(b"\0", off_strings + nameoff)].decode()
                props[name] = value
        elif token == 4:                                 # FDT_NOP
            continue
        else:
            raise BootError("malformed DTB structure block")


def check_dtb(dtb: bytes, compatible: list[str]) -> None:
    props = fdt_root_properties(dtb)
    found = props.get("compatible", b"").rstrip(b"\0").split(b"\0")
    if not any(c.encode() in found for c in compatible):
        raise BootError(f"the DTB's compatible {[c.decode() for c in found]} names none of {compatible}")
    for prop in ("qcom,msm-id", "qcom,board-id"):
        if prop not in props:
            raise BootError(f"the DTB has no {prop}; the Android bootloader would not select it")


# --- deviceinfo --------------------------------------------------------------

def deviceinfo(device: dict, soc: dict, boot: dict) -> bytes:
    """postmarketOS deviceinfo for the initramfs: what init.sh and init_functions.sh read."""
    off = soc["boot"]["offsets"]
    rows = {
        "format_version": "0",
        "name": device.get("marketing_name", device["name"]),
        "manufacturer": device["name"].split()[0],
        "codename": f"{device['vendor']}-{device['codename']}",
        "year": str(device.get("year", "")),
        "dtb": device["kernel"]["dtb"].removesuffix(".dtb"),
        "arch": soc["arch"],
        "chassis": {"phone": "handset", "handheld": "handset", "tablet": "tablet"}.get(device["form_factor"], "embedded"),
        "drm": "true",
        "external_storage": "true",
        "flash_method": "fastboot",
        "boot_filesystem": "fat32",
        "generate_bootimg": "true",
        "flash_pagesize": str(boot.get("page_size", soc["boot"]["page_size"])),
        "flash_offset_base": f"0x{off['base']:08x}",
        "flash_offset_kernel": f"0x{off['kernel']:08x}",
        "flash_offset_ramdisk": f"0x{off['ramdisk']:08x}",
        "flash_offset_second": f"0x{off['second']:08x}",
        "flash_offset_tags": f"0x{off['tags']:08x}",
        "flash_offset_dtb": f"0x{off['dtb']:08x}",
        "header_version": "2",
        "rootfs_image_sector_size": "4096",
    }
    text = "".join(f'deviceinfo_{k}="{v}"\n' for k, v in rows.items())
    return (f"# Generated by scripts/devices/build-abl-boot-image.py from devices/"
            f"{device['vendor']}/{device['codename']}.\n" + text).encode()


# --- build -------------------------------------------------------------------

def run(argv: list[str]) -> str:
    result = subprocess.run(argv, text=True, capture_output=True)
    if result.returncode:
        raise BootError(f"{Path(argv[1] if argv[0] == sys.executable else argv[0]).name} failed: "
                        f"{(result.stderr or result.stdout).strip()}")
    return result.stdout


def build(args: argparse.Namespace) -> dict[str, str]:
    ddir = ROOT / "devices" / args.device
    device, boot = toml(ddir / "device.toml"), toml(ddir / "boot.toml")
    soc = toml(ROOT / "socs" / device["soc"] / "soc.toml")
    fmt = boot.get("format", soc["boot"]["format"])
    if fmt != "android-boot-v2" or not soc["boot"].get("dtb_in_boot_image"):
        raise BootError(f"{args.device} boots {fmt}; this builder makes header-2 images with the DTB inside")
    init = device["initramfs"]
    kernel, dtb = Path(args.kernel).read_bytes(), Path(args.dtb).read_bytes()
    if kernel[:2] != b"\x1f\x8b":
        raise BootError(f"{args.kernel} is not a gzip-compressed kernel Image")
    check_dtb(dtb, device["kit"]["compatible"])
    base = Path(args.base_ramdisk).read_bytes()
    if sha256(base) != init["ramdisk_sha256"]:
        raise BootError(f"{args.base_ramdisk} is not the [initramfs] ramdisk_sha256 base")
    script = (ROOT / init["init_functions"]).read_bytes()
    if sha256(script) != init["init_functions_sha256"]:
        raise BootError(f"{init['init_functions']} differs from [initramfs] init_functions_sha256")

    info = deviceinfo(device, soc, boot)
    overlay = {
        "init_functions.sh": (script, 0o644),
        "usr/lib/luma/ostree-boot.sh": ((SHARED / "luma-ostree-boot.sh").read_bytes(), 0o644),
        "hooks-extra/50-luma-ostree-default.sh": ((SHARED / "hooks-extra/50-luma-ostree-default.sh").read_bytes(), 0o755),
        "usr/share/deviceinfo/deviceinfo": (info, 0o644),
        f"usr/share/deviceinfo/device-{device['vendor']}-{device['codename']}": (info, 0o644),
    }
    cpio, dropped = compose_ramdisk(unlink_hardlinks(read_newc(gunzip_all(base))), overlay)
    ramdisk = gzip.compress(cpio, compresslevel=9, mtime=0)

    cmdline = " ".join(boot["cmdline"]["args"] + [f"pmos_root_uuid={ROOT_UUID}", f"pmos_boot_uuid={BOOT_UUID}",
                                                  "ostree=/ostree/root.a"])
    for word in boot["cmdline"]["forbidden"] + ["androidboot.slot_suffix"]:
        if f" {word}" in f" {cmdline}":
            raise BootError(f"forbidden argument {word} in: {cmdline}")
    if len(cmdline) >= 512:
        raise BootError("the command line does not fit a header-2 boot image (512 bytes)")

    mkbootimg = os.environ.get("MKBOOTIMG", "mkbootimg.py")
    unpack = os.environ.get("UNPACK_BOOTIMG", "unpack_bootimg.py")
    avbtool = os.environ.get("AVBTOOL", "avbtool.py")
    off, avb = soc["boot"]["offsets"], boot["avb"]
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "kernel").write_bytes(kernel)
        (t / "dtb").write_bytes(dtb)
        (t / "ramdisk").write_bytes(ramdisk)
        img = t / "boot.img"
        run([sys.executable, mkbootimg, "--header_version", "2",
             "--kernel", str(t / "kernel"), "--ramdisk", str(t / "ramdisk"), "--dtb", str(t / "dtb"),
             "--cmdline", cmdline, "--base", hex(off["base"]), "--kernel_offset", hex(off["kernel"]),
             "--ramdisk_offset", hex(off["ramdisk"]), "--second_offset", hex(off["second"]),
             "--tags_offset", hex(off["tags"]), "--dtb_offset", hex(off["dtb"]),
             "--pagesize", str(boot.get("page_size", soc["boot"]["page_size"])),
             "--os_version", boot["os_version"], "--os_patch_level", boot["os_patch_level"],
             "--output", str(img)])
        if avb["footer"] == "hash":
            run([sys.executable, avbtool, "add_hash_footer", "--image", str(img), "--partition_name",
                 boot["partition"], "--partition_size", str(boot["partition_size"]),
                 "--algorithm", avb["algorithm"], "--hash_algorithm", avb["hash_algorithm"],
                 "--rollback_index", str(avb["rollback_index"]), "--salt", sha256(img.read_bytes())])
            run([sys.executable, avbtool, "verify_image", "--image", str(img)])
        # Read it back the way the bootloader will.
        listing = run([sys.executable, unpack, "--boot_img", str(img), "--out", str(t / "check"),
                       "--format", "mkbootimg"])
        given = shlex.split(listing)
        if given[given.index("--cmdline") + 1] != cmdline or given[given.index("--header_version") + 1] != "2":
            raise BootError("the command line or header version did not survive")
        for name, want in (("kernel", kernel), ("dtb", dtb), ("ramdisk", ramdisk)):
            if (t / "check" / name).read_bytes() != want:
                raise BootError(f"the image's {name} differs from the input")
        data = img.read_bytes()
        if data[:8] != b"ANDROID!" or len(data) > boot["partition_size"]:
            raise BootError("not an Android boot image that fits the boot partition")
        Path(args.output).write_bytes(data)

    record = {
        "CMDLINE": cmdline,
        "BOOT_SHA256": sha256(data),
        "KERNEL_SHA256": sha256(kernel),
        "DTB_SHA256": sha256(dtb),
        "BASE_RAMDISK_SHA256": sha256(base),
        "RAMDISK_SHA256": sha256(ramdisk),
        "RAMDISK_DROPPED": str(len(dropped)),
    }
    text = "".join(f"{k}={v}\n" for k, v in record.items())
    if args.record:
        Path(args.record).write_text(text)
    print(text, end="")
    return record


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--device", required=True, help="VENDOR/CODENAME")
    p.add_argument("--kernel", required=True)
    p.add_argument("--dtb", required=True)
    p.add_argument("--base-ramdisk", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--record", help="also write the KEY=value record here")
    args = p.parse_args(argv)
    try:
        build(args)
    except (BootError, KeyError, OSError, ValueError) as exc:
        print(f"build-abl-boot-image: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
