#!/usr/bin/python3
"""Check a decoded A16 topology (alsatplg -d) for the PCMs and routes the
Luma UCM uses: MM1 playback 4 ch, MM2 capture 1-2 ch from VA_CODEC_DMA_TX_0,
MM3/MM4/MM7 to DISPLAY_PORT_RX_0/1/2.

With UCM files after the topology, also check that every
PlaybackPCM/CapturePCM "hw:${CardId},N" names a topology PCM with id N and
the same direction (the card's PCM device numbers are the topology ids),
and that the SectionVerb EnableSequence already routes that PCM's front end
to a backend: PipeWire/ACP opens every device PCM with only the verb applied,
an FE without a backend fails with EINVAL, and one failing PCM drops the
whole profile."""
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
            continue
        print(f"{path}: {kind}PCM hw:,{number} = {name}")
        fe = re.sub(r" (Playback|Capture)$", "", name)
        verb = re.search(r"SectionVerb\s*\{.*?EnableSequence\s*\[(.*?)\]", ucm, re.S)
        routed = verb and re.search(
            rf"cset \"name='(?:\S+ Audio Mixer {re.escape(fe)}|{re.escape(fe)} Mixer \S+)' 1\"",
            verb.group(1))
        if not routed:
            bad.append(f"{path}: {kind}PCM hw:,{number} ({name}) has no backend route on in the verb")
if bad:
    sys.exit("\n".join(bad))
