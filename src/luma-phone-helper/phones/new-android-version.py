#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""Make the file for another Android version from one that is known.

  new-android-version.py KNOWN.json STOCK > NEW.json

STOCK holds vendor.img and android-info.txt of a factory image that is on this
machine already. Nothing of it gets into NEW.json but names, sizes and digests.
Tells on standard error which files differ from the known version. That a file
is listed doesn't say that Luma's drivers work with it: a version is only added
when that is known, together with its release in the installer's recipe.
"""
import hashlib, json, os, re, subprocess, sys, tempfile

known, stock = json.load(open(sys.argv[1])), sys.argv[2]


def read(path):
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["debugfs", "-R", f"dump /{path} {d}/file", f"{stock}/vendor.img"], check=True, capture_output=True)
        if not os.path.exists(f"{d}/file"):
            sys.exit(f"{path} is not in vendor")
        return open(f"{d}/file", "rb").read()


def again(f):
    data = read(f["from"])
    new = {"from": f["from"], "to": f["to"], "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    print("same     " if new == f else "different", f["from"], file=sys.stderr)
    return new


info = dict(re.findall(r"require version-(\w+)=(.+)", open(f"{stock}/android-info.txt").read()))
fingerprint = re.search(r"^ro\.vendor\.build\.fingerprint=(.+)$", read("build.prop").decode(), re.M)[1]
new = {
    "fingerprint": fingerprint,
    "bootloader": info["bootloader"],
    "modem": info["baseband"],
    "files": [again(f) for f in known["files"]],
    "wifi": [{"driver": w["driver"], "files": [again(f) for f in w["files"]]} for w in known["wifi"]],
}
print(json.dumps(new, indent=2))
