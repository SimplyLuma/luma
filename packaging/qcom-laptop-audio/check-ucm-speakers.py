#!/usr/bin/python3
"""Fail if a Luma UCM file exposes speakers or turns a speaker path on.

  check-ucm-speakers.py BOARDS.TSV UCM-FILE...

Speakers are exposed only for boards whose protection is proven ("on" in
boards.tsv). While any board of the package is "off" or "validating", no UCM
file may have a SectionDevice."Speaker", a cset that sets a WSA route, WSA
digital volume or amplifier control to a non-zero value, or an include of the
WSA speaker sequences (fails closed: files are not matched to boards)."""
import re
import sys

speaker = re.compile(r"WSA_CODEC_DMA_RX_\d Audio Mixer|WSA2? WSA_RX\d|(Woofer|Tweeter|Spkr)(Left|Right) ")
cset = re.compile(r"""cset\s+"name='([^']+)'\s+(\S+)\"""")
include = re.compile(r'Include\.\S+\.File\s+"([^"]*(?:wsa884x|wsa-macro|Speaker)[^"]*)"')
states = []
with open(sys.argv[1], encoding="utf-8") as f:
    for line in f:
        if line.strip() and not line.startswith("#"):
            cols = line.rstrip("\n").split("\t")
            if len(cols) != 10 or cols[2] not in ("off", "validating", "on"):
                sys.exit(f"{sys.argv[1]}: bad row {cols[0]}")
            states.append(cols[2])
if states and all(s == "on" for s in states):
    print(f"speaker policy: every board is on, {len(sys.argv) - 2} files not restricted")
    sys.exit(0)
bad = []
for path in sys.argv[2:]:
    text = open(path, encoding="utf-8").read()
    if re.search(r'SectionDevice\."Speaker', text):
        bad.append(f"{path}: exposes a Speaker device")
    for name in include.findall(text):
        bad.append(f"{path}: includes {name}")
    for name, value in cset.findall(text):
        if speaker.search(name) and value not in ("0", "off"):
            bad.append(f"{path}: {name} = {value}")
if bad:
    sys.exit("\n".join(bad))
print(f"speaker policy: {len(sys.argv) - 2} files, no speaker path enabled")
