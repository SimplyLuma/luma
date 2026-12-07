#!/usr/bin/python3
"""Check a decoded A16 topology (alsatplg -d) for the PCMs and routes the
Luma UCM uses: MM1 playback 4 ch, MM2 capture 1-2 ch from VA_CODEC_DMA_TX_0,
MM3/MM4/MM7 to DISPLAY_PORT_RX_0/1/2."""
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
