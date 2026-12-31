#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Derive the reatoll bars.json reference from the display-geometry profile.

The native Shell reads display-geometry.json and projects cutout rects through
Mutter transforms (safeAreas.js). At runtime the Shell publishes safeTop /
safeBottom in $XDG_RUNTIME_DIR/luma-shell/bars.json (presentation.js
_publishBars); engine.py reads them and sets persist.luma.status_bar_px /
nav_bar_px, which the Android framework consumes (patches/android-frameworks-
base/0002). This generator derives the same values from the canonical profile
so the device reference and the runtime propagation can never drift.

Usage: build-reatoll-bars.py <display-geometry.json> <out bars.json>

The cutout is never hidden and NotchBarKiller is never used.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def edge_insets(cutouts, width, height):
    top = bottom = left = right = 0
    for r in cutouts:
        if r["y"] == 0:
            top = max(top, r["height"])
        if r["y"] + r["height"] == height:
            bottom = max(bottom, r["height"])
        if r["x"] == 0:
            left = max(left, r["width"])
        if r["x"] + r["width"] == width:
            right = max(right, r["width"])
    return {"top": top, "bottom": bottom, "left": left, "right": right}


def status_bar_insets(cutouts, width):
    left = right = 0
    for r in cutouts:
        if r["y"] == 0:
            if r["x"] == 0:
                left = max(left, r["width"])
            if r["x"] + r["width"] == width:
                right = max(right, r["width"])
    return {"left": left, "right": right}


def derive(profile, source_name):
    if profile.get("schema") != 1:
        raise SystemExit("only schema 1 display-geometry profiles are supported")
    width = profile["nativeWidth"]
    height = profile["nativeHeight"]
    cutouts = profile["cutouts"]
    for r in cutouts:
        if not (r["x"] >= 0 and r["y"] >= 0 and r["width"] > 0 and r["height"] > 0
                and r["x"] + r["width"] <= width and r["y"] + r["height"] <= height):
            raise SystemExit(f"cutout out of bounds: {r}")
    insets = edge_insets(cutouts, width, height)
    return {
        "schema": 1,
        "source": source_name,
        "connector": profile.get("connector", ""),
        "nativeWidth": width,
        "nativeHeight": height,
        "cutouts": cutouts,
        # Runtime bars.json fields (what the Shell publishes / engine.py reads).
        "safeTop": insets["top"],
        "safeBottom": insets["bottom"],
        # Detailed reference insets.
        "safeInsets": insets,
        "statusBarInsets": status_bar_insets(cutouts, width),
    }


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    src = Path(sys.argv[1])
    out = Path(sys.argv[2])
    profile = json.loads(src.read_text(encoding="utf-8"))
    bars = derive(profile, str(src))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bars, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
