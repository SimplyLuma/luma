# SPDX-License-Identifier: Apache-2.0
"""luma-play-fetch: put Google Play services, Play Store and Google Messages into
the RCS instance (ADR-056 section 7) without Luma ever carrying or mirroring them.

`bootstrap` takes a Google-published system image (a Pixel factory image from
developers.google.com/android/images), checks it against Google's published
SHA-256, and copies out only the RCS set: Play services, Play Store, Google
Messages, Google Services Framework, and the permission and sysconfig entries
for exactly those packages. Every APK must be signed by its pinned Google
certificate and run on the instance's SDK level. The result is an overlay tree
for the RCS instance plus PROVENANCE.json. From then on the Play Store inside the
instance keeps the apps current from Google.

It never talks to Google's Play APIs itself, so it never claims to be the Play
Store or any other app.

Needs debugfs (e2fsprogs) and fsck.erofs (erofs-utils). No root.
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apkcert  # noqa: E402

PACKAGES = {
    "com.google.android.gms",
    "com.android.vending",
    "com.google.android.apps.messaging",
    "com.google.android.gsf",
}

# (partition, path inside the partition image, destination under the overlay)
APP_DIRS = [
    ("product", "/priv-app/Phonesky", "product/priv-app/Phonesky"),
    ("product", "/priv-app/PrebuiltBugle", "product/priv-app/PrebuiltBugle"),
    ("system_ext", "/priv-app/GoogleServicesFramework", "system_ext/priv-app/GoogleServicesFramework"),
]
# XML sources filtered down to PACKAGES; destination keeps the partition, as
# privapp allowlists must sit on the same partition as the app.
XML_SOURCES = [
    ("product", "/etc/permissions/privapp-permissions-google-p.xml", "product/etc/permissions/privapp-permissions-luma-rcs.xml"),
    ("system_ext", "/etc/permissions/privapp-permissions-google-se.xml", "system_ext/etc/permissions/privapp-permissions-luma-rcs.xml"),
    ("product", "/etc/sysconfig/google.xml", "product/etc/sysconfig/luma-rcs-google.xml"),
    ("product", "/etc/sysconfig/google-hiddenapi-package-whitelist.xml", "product/etc/sysconfig/luma-rcs-hiddenapi.xml"),
    ("product", "/etc/sysconfig/preinstalled-packages-merged-product.xml", "product/etc/sysconfig/luma-rcs-preinstalled.xml"),
]
# Present on newer images only.
OPTIONAL_XML = {"/etc/sysconfig/preinstalled-packages-merged-product.xml"}
# Directory names that hold an APK pinned under another name: Android 16 Pixel images keep the Play
# services APK in PrebuiltGmsCoreVic and its Chimera modules in PrebuiltGmsCore.
PIN_ALIASES = {"PrebuiltGmsCoreVic": "PrebuiltGmsCore"}


def sha256_file(path, chunk=8 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


def run(*cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def debugfs_rdump(image, src, dest_parent):
    dest_parent.mkdir(parents=True, exist_ok=True)
    run("debugfs", "-R", f"rdump {src} {dest_parent}", str(image))
    out = dest_parent / Path(src).name
    if not out.exists():
        raise SystemExit(f"{src} not found in {image.name}")
    return out


def debugfs_dump(image, src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    run("debugfs", "-R", f"dump {src} {dest}", str(image))
    if not dest.exists() or dest.stat().st_size == 0:
        raise SystemExit(f"{src} not found in {image.name}")


def debugfs_ls(image, path):
    r = subprocess.run(["debugfs", "-R", f"ls -p {path}", str(image)], check=True,
                       capture_output=True, text=True)
    return [line.split("/")[5] for line in r.stdout.splitlines() if line.count("/") >= 6 and line.split("/")[5] not in ("", ".", "..")]


def min_sdk(apk):
    """minSdkVersion from the binary AndroidManifest (uses-sdk, attr 0x0101020c)."""
    with zipfile.ZipFile(apk) as z:
        x = z.read("AndroidManifest.xml")
    off = 8
    res_ids = []
    while off < len(x):
        ctype, hsize, csize = struct.unpack_from("<HHI", x, off)
        if ctype == 0x0180:  # resource map
            res_ids = list(struct.unpack_from(f"<{(csize - 8) // 4}I", x, off + 8))
        elif ctype == 0x0102:  # start element
            acount = struct.unpack_from("<H", x, off + 28)[0]
            a = off + hsize + 20
            for i in range(acount):
                name, _raw, _sz, _r0, dtype, data = struct.unpack_from("<4xIIHBBI", x, a + i * 20)
                if name < len(res_ids) and res_ids[name] == 0x0101020C and dtype in (0x10, 0x11):
                    return data
        off += csize
    return 1


def filter_xml(src, dest):
    """Keep only elements (and their children) that name one of PACKAGES."""
    tree = ET.parse(src)
    root = tree.getroot()
    kept = 0
    for el in list(root):
        pkg = el.get("package") or el.get("name")
        if pkg in PACKAGES:
            kept += 1
        else:
            root.remove(el)
    if kept:
        dest.parent.mkdir(parents=True, exist_ok=True)
        ET.indent(tree)
        tree.write(dest, encoding="utf-8", xml_declaration=True)
    return kept


def extract_partitions(image_zip, work):
    """Stream product.img and system_ext.img out of the nested factory zip."""
    outer = zipfile.ZipFile(image_zip)
    inner_name = next(n for n in outer.namelist() if Path(n).name.startswith("image-") and n.endswith(".zip"))
    inner = zipfile.ZipFile(outer.open(inner_name))
    parts = {}
    for p in ("product", "system_ext"):
        dest = work / f"{p}.img"
        with inner.open(f"{p}.img") as s, open(dest, "wb") as d:
            shutil.copyfileobj(s, d, 8 << 20)
        parts[p] = dest
    return parts, inner_name


def gms_from_apex(product_img, work, out):
    apexes = [n for n in debugfs_ls(product_img, "/apex") if n.startswith("com.google.android.gmssystem")]
    if not apexes:
        # Older images ship Play services as a plain priv-app, on Android 16 split into the APK
        # (PrebuiltGmsCoreVic) and its Chimera modules (PrebuiltGmsCore).
        if "PrebuiltGmsCoreVic" in debugfs_ls(product_img, "/priv-app"):
            debugfs_rdump(product_img, "/priv-app/PrebuiltGmsCoreVic", out / "product/priv-app")
        return debugfs_rdump(product_img, "/priv-app/PrebuiltGmsCore", out / "product/priv-app")
    apex = work / apexes[0]
    debugfs_dump(product_img, f"/apex/{apexes[0]}", apex)
    with zipfile.ZipFile(apex) as z:
        z.extract("apex_payload.img", work)
    payload = work / "gmsapex"
    run("fsck.erofs", f"--extract={payload}", str(work / "apex_payload.img"))
    src = next((payload / "priv-app").iterdir())
    dest = out / "product/priv-app/PrebuiltGmsCore"
    dest.mkdir(parents=True, exist_ok=True)
    for apk in src.glob("*.apk"):
        shutil.copy2(apk, dest / "PrebuiltGmsCore.apk")
    for xml_path in (payload / "etc").rglob("*.xml"):
        rel = xml_path.relative_to(payload / "etc")
        filter_xml(xml_path, out / "product/etc" / rel.parent / f"luma-rcs-gms-{rel.name}")
    return dest


def bootstrap(args):
    image = Path(args.image)
    pins = json.loads((HERE / "pins.json").read_text())
    print(f"checking {image.name}")
    digest = sha256_file(image)
    if digest != args.sha256.lower():
        raise SystemExit(f"SHA-256 mismatch: {digest}, Google publishes {args.sha256}")
    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="luma-play-fetch.", dir=args.work or out.parent))
    try:
        parts, inner_name = extract_partitions(image, work)
        if args.system_ext_image:
            # Google Services Framework is built per Android release. When the factory image is
            # newer than the instance, take system_ext from an image of the same release, such as
            # the device's own stock slot, read-only.
            parts["system_ext"] = Path(args.system_ext_image)
        gms_from_apex(parts["product"], work, out)
        for part, src, dest in APP_DIRS:
            debugfs_rdump(parts[part], src, (out / dest).parent)
        for part, src, dest in XML_SOURCES:
            local = work / "xml" / part / Path(src).name
            if src in OPTIONAL_XML and Path(src).name not in debugfs_ls(parts[part], str(Path(src).parent)):
                continue
            debugfs_dump(parts[part], src, local)
            filter_xml(local, out / dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    record, problems = [], []
    for apk in sorted(out.rglob("*.apk")):
        rel = str(apk.relative_to(out))
        cert = apkcert.signer_sha256(apk)
        sdk = min_sdk(apk)
        pinned = pins.get(PIN_ALIASES.get(apk.parent.name, apk.parent.name))
        if pinned and cert not in pinned:
            problems.append(f"{rel}: signer {cert} is not the pinned Google certificate")
        if sdk > args.sdk:
            problems.append(f"{rel}: needs SDK {sdk}, the instance is {args.sdk}")
        record.append({"file": rel, "sha256": sha256_file(apk), "signer_sha256": cert, "min_sdk": sdk})
    pinned_dirs = {PIN_ALIASES.get(r["file"].split("/")[-2], r["file"].split("/")[-2]) for r in record}
    missing = [name for name in pins if name not in pinned_dirs]
    problems += [f"{name}: not in the image" for name in missing]
    (out / "PROVENANCE.json").write_text(json.dumps({
        "source": args.source or str(image.name),
        "system_ext_image": {"file": args.system_ext_image, "source": args.system_ext_source,
                             "sha256": sha256_file(args.system_ext_image)} if args.system_ext_image else None,
        "image": image.name, "image_sha256": digest, "partition_zip": inner_name,
        "instance_sdk": args.sdk, "files": record, "problems": problems,
    }, indent=2) + "\n")
    for p in problems:
        print(f"PROBLEM {p}")
    print(f"{len(record)} APKs, {len(problems)} problems -> {out}")
    return 1 if problems else 0


def main():
    ap = argparse.ArgumentParser(prog="luma-play-fetch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bootstrap", help="RCS app set from a Google-published system image")
    b.add_argument("--image", required=True, help="Google factory image zip")
    b.add_argument("--sha256", required=True, help="SHA-256 that Google publishes for the zip")
    b.add_argument("--source", help="Google URL the zip came from (recorded)")
    b.add_argument("--sdk", type=int, default=36, help="RCS instance SDK level")
    b.add_argument("--out", required=True, help="overlay tree to create (must be empty)")
    b.add_argument("--work", help="scratch directory (needs ~6 GB)")
    b.add_argument("--system-ext-image", help="raw system_ext image (ext4) to take Google Services Framework from")
    b.add_argument("--system-ext-source", help="where that image came from (recorded)")
    args = ap.parse_args()
    return bootstrap(args)


if __name__ == "__main__":
    sys.exit(main())
