#!/usr/bin/python3
"""Check a decoded A16 topology (alsatplg -d) for the PCMs and routes the
Luma UCM uses: MM1 playback 4 ch, MM2 capture 1-2 ch from VA_CODEC_DMA_TX_0,
MM3/MM4/MM7 to DISPLAY_PORT_RX_0/1/2.

With UCM files after the topology, also check that every
PlaybackPCM/CapturePCM "hw:${CardId},N" names a topology PCM with id N and
the same direction (the card's PCM device numbers are the topology ids)."""
import re
import sys

text = open(sys.argv[1], encoding="utf-8").read()
need = [
    "MultiMedia2 Mixer",
    "VA_CODEC_DMA_TX_0",
    "DISPLAY_PORT_RX_0 Audio Mixer",
    "DISPLAY_PORT_RX_1 Audio Mixer",
    "DISPLAY_PORT_RX_2 Audio Mixer",
    "WSA_CODEC_DMA_RX_0 Audio Mixer",
]
missing = [n for n in need if n not in text]
if missing:
    sys.exit(f"{sys.argv[1]}: missing {missing}")
print(f"{sys.argv[1]}: routes present")

section = re.search(r"^SectionPCM \{\n(.*?)^\}", text, re.M | re.S)
if not section:
    sys.exit(f"{sys.argv[1]}: no SectionPCM")
pcms = {}
for name, body in re.findall(r"^\t'([^']+)' \{\n(.*?)^\t\}", section.group(1), re.M | re.S):
    dai = re.search(r"dai\.'[^']+'\.id (\d+)", body)
    pcm_id = re.search(r"^\t\tid (\d+)", body, re.M)
    number = int((pcm_id or dai).group(1)) if (pcm_id or dai) else 0
    for direction in re.findall(r"pcm\.(playback|capture)\.capabilities", body):
        pcms[(number, direction)] = name
bad = []
for path in sys.argv[2:]:
    ucm = open(path, encoding="utf-8").read()
    for kind, number in re.findall(r'(Playback|Capture)PCM\s+"hw:\$\{CardId\},(\d+)"', ucm):
        name = pcms.get((int(number), kind.lower()))
        if name is None:
            bad.append(f"{path}: {kind}PCM hw:,{number} has no {kind.lower()} PCM {number} in the topology")
        else:
            print(f"{path}: {kind}PCM hw:,{number} = {name}")
if bad:
    sys.exit("\n".join(bad))
