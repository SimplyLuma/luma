#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build a device's firmware store from its own Android firmware.

Reads a backup made by scripts/devices/collect-android-device.sh (its firmware/
folder) and fills OUTPUT with every file of devices/<vendor>/<codename>/
firmware.manifest, at the manifest's paths:

  NAME.mbn   from NAME.mdt + NAME.bNN (joined by squash-qcom-mdt.py) or NAME.mbn
  other      the file of the same name

found anywhere under the backup's firmware/ folder (one match per name, else
it stops). A file Android does not carry (an AudioReach topology, which is
Linux-side) comes from --fallback, the current store, and is reported as such.
OUTPUT/firmware.manifest is the manifest for the new store: review it, then
replace the device's firmware.manifest and its manifest_sha256 and files in
device.toml.

usage: firmware-from-android.py --device VENDOR/CODENAME --backup DIR
           [--fallback STORE] --output DIR
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("squash", Path(__file__).with_name("squash-qcom-mdt.py"))
squash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(squash)


def manifest_files(path: Path) -> list[str]:
    return [line.split("\t")[3] for line in path.read_text().splitlines() if line.startswith("F\t")]


def find(tree: Path, name: str) -> list[Path]:
    return sorted(p for p in tree.rglob(name) if p.is_file())


def write_manifest(store: Path, relatives: list[str]) -> str:
    dirs = sorted({str(Path(r).parents[i]) for r in relatives for i in range(len(Path(r).parents) - 1)},
                  key=lambda d: (d.count("/"), d))
    rows = [f"H\t{len(relatives)}\t-\t-\t-"] + [f"D\t755\t-\t{d}\t-" for d in dirs]
    for r in sorted(relatives):
        digest = hashlib.sha256((store / r).read_bytes()).hexdigest()
        rows.append(f"F\t644\t{digest}\t{r}\t-")
    return "\n".join(rows) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--device", required=True)
    p.add_argument("--backup", required=True, type=Path)
    p.add_argument("--fallback", type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args(argv)
    tree = args.backup / "firmware"
    if not tree.is_dir():
        print(f"firmware-from-android: {tree} is missing (a collect-android-device.sh backup?)", file=sys.stderr)
        return 1
    relatives = manifest_files(ROOT / "devices" / args.device / "firmware.manifest")
    args.output.mkdir(parents=True, exist_ok=True)
    for relative in relatives:
        name = Path(relative).name
        target = args.output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        stem = name.removesuffix(".mbn")
        split = find(tree, stem + ".mdt") if name.endswith(".mbn") else []
        whole = find(tree, name)
        if len(split) > 1 or len(whole) > 1:
            print(f"firmware-from-android: {name} matches more than one file: "
                  f"{', '.join(map(str, split + whole))}", file=sys.stderr)
            return 1
        if split:
            target.write_bytes(squash.squash(split[0]))
            print(f"device   {relative}  (joined from {split[0].relative_to(args.backup)})")
        elif whole:
            shutil.copyfile(whole[0], target)
            print(f"device   {relative}  ({whole[0].relative_to(args.backup)})")
        elif args.fallback and (args.fallback / relative).is_file():
            shutil.copyfile(args.fallback / relative, target)
            print(f"fallback {relative}  (not in the Android firmware)")
        else:
            print(f"firmware-from-android: {relative} is in neither the backup nor --fallback", file=sys.stderr)
            return 1
    (args.output / "firmware.manifest").write_text(write_manifest(args.output, relatives))
    print(f"wrote {args.output / 'firmware.manifest'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
