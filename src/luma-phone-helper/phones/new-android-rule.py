#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""Write the rule for Android versions nobody has listed (src/rule.rs).

  new-android-rule.py KNOWN.json STOCK UNTIL [KEY] > rule.json

KNOWN.json is the newest listed stable version, STOCK its factory image's
vendor.img, vbmeta.img and modem.img (a tar). UNTIL is the month of the maker's
next large release, `270305`: from then on every version needs a phone first.
Nothing of the files gets into the rule but digests of parts and the names
Luma's own drivers look for. KEY is what the maker's key must be, see README.
"""
import hashlib, io, json, os, re, struct, subprocess, sys, tarfile, tempfile

known, stock, until = json.load(open(sys.argv[1])), sys.argv[2], int(sys.argv[3])
sha = lambda b: hashlib.sha256(b).hexdigest()


def read(image, path):
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["debugfs", "-R", f"dump {path} {d}/file", image], check=True, capture_output=True)
        return open(f"{d}/file", "rb").read()


def part(data, at, end):
    return {"at": at, "length": end - at, "sha256": sha(data[at:end])}


# The names of services and sensors in the firmware of the audio and sensor
# processor that Luma's drivers open. Taken from the drivers, all of them GPL.
AOC = ["audio_capture0", "audio_input_control", "audio_output_control", "audio_playback0", "audio_playback1", "audio_playback4",
       "chre_bt_offload_ctl", "chre_bt_offload_data_rx", "chre_bt_offload_data_tx", "com.google.usf", "com.google.usf.non_wake_up",
       "Accelerometer", "Gyroscope", "Magnetometer", "Ambient Light", "Barometer", "Pressure Sensor", "Proximity", "TMD3733 Proximity",
       "Touch Single Tap Sensor", "lift_to_wake", "long_press", "MLX90632 FIR Temperature", "MLX90632 FIR Extended Temperature"]
aoc = read(f"{stock}/vendor.img", "/firmware/aoc.bin")
missing = [n for n in AOC if n.encode() + b"\0" not in aoc]
assert aoc[1024:1028] == b"AOC\0" and not missing, missing
registry = [f["from"] for f in known["files"] if f["from"].endswith(".reg")]
shape = lambda path: sha(re.sub(rb"[0-9]+", b"0", read(f"{stock}/vendor.img", f"/{path}")))
wifi = known["wifi"][0]["files"][0]["from"]
may_change = {
    # The signature and the digest of the content change; the key, the header
    # and the memory map may not. Behind them: where its control block is.
    "firmware/aoc.bin": {"same_size": True, "same": [part(aoc, 512, 1056), part(aoc, 1120, 4112)], "contains": AOC},
    "firmware/brcm/BCM_200.hcd": {"same": [part(read(f"{stock}/vendor.img", "/firmware/brcm/BCM_200.hcd"), 0, 64)],
                                  "contains": ["BCM4390B1_1455_002.002.008."]},
    wifi: {"contains": ["4390b1-roml/config_pcie_release24 Version=27.10.1121."]},
    **{path: {"shape": shape(path)} for path in registry},
}
assert set(may_change) <= {f["from"] for f in known["files"] + known["wifi"][0]["files"]}, "a file that isn't on the list"

with tempfile.TemporaryDirectory() as d:
    tar = tarfile.open(f"{stock}/modem.img")
    body = max(tar.getmembers(), key=lambda m: m.size)
    open(f"{d}/modem", "wb").write(bytes(1024) + tar.extractfile(body).read())
    folder = f"/images/{known['modem']}"
    modem, hardware = read(f"{d}/modem", f"{folder}/modem.bin"), read(f"{d}/modem", f"{folder}/hardware_config.json")
sections = []
for at in range(0, 512, 32):
    name = modem[at:at + 12].split(b"\0")[0]
    if not name:
        break
    sections.append([name.decode(), *struct.unpack_from("<3I", modem, at + 12)])

vbmeta = open(f"{stock}/vbmeta.img", "rb").read()
authentication, = struct.unpack_from(">Q", vbmeta, 12)
at, size = struct.unpack_from(">2Q", vbmeta, 64)
key = sha(vbmeta[256 + authentication + at:][:size])
if len(sys.argv) > 4 and key != sys.argv[4]:
    sys.exit(f"the maker's key is {key}, not {sys.argv[4]}")

product, build = known["fingerprint"].split("/", 3)[:3], known["fingerprint"].split("/")[3]
branch, date = build.split(".")[:2]
number = int(known["modem"].rsplit("-", 1)[1])
print(json.dumps({
    "key": key, "product": "/".join(product) + "/", "branch": branch + ".", "from": int(date), "until": until, "like": known["fingerprint"],
    "bad": [], "may_change": may_change,
    "modem": {"name": known["modem"].split("-")[0] + "-", "from": number, "until": (number // 500000 + 1) * 500000,
              "hardware_config": sha(hardware), "sections": sections},
}, indent=1))
