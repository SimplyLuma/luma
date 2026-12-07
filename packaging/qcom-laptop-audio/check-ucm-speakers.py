#!/usr/bin/python3
"""Fail if a Luma UCM file exposes speakers or turns a speaker path on.

Boards marked "speakers off" in boards.tsv keep the WSA routes and amplifiers
off until speaker protection exists for them: no SectionDevice."Speaker", and
no cset that sets a WSA route, WSA digital volume or amplifier control to a
non-zero value, and no include of the WSA speaker sequences."""
import re
import sys

speaker = re.compile(r"WSA_CODEC_DMA_RX_\d Audio Mixer|WSA2? WSA_RX\d|(Woofer|Tweeter|Spkr)(Left|Right) ")
cset = re.compile(r"""cset\s+"name='([^']+)'\s+(\S+)\"""")
include = re.compile(r'Include\.\S+\.File\s+"([^"]*(?:wsa884x|wsa-macro|Speaker)[^"]*)"')
bad = []
for path in sys.argv[1:]:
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
print(f"speaker policy: {len(sys.argv) - 1} files, no speaker path enabled")
