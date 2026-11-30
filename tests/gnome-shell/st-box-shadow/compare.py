#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""St box-shadow vs CSS.

  compare.py html cases.json spec.html       the scene as a web page
  compare.py diff cases.json shell.png spec.png [report.json]

Per case: mean |RGB| difference inside the border box (rounded rect, 2 px in
from the edge) between the shadowed box and its '-plain' twin in the Shell
capture ('under': what the shadow adds under the fill), and between the Shell
and the browser inside the box ('inside') and in the ring the shadow covers
outside it ('outside'). CSS paints an outer box-shadow only outside the border
box, so 'under' is 0 in a browser.
"""
import json, sys
from PIL import Image


def html(cases_path, out):
    s = json.load(open(cases_path))
    w, h = s["size"]
    divs = "\n".join(
        f'<div style="position:absolute;left:{c["x"]}px;top:{c["y"]}px;width:{c["w"]}px;height:{c["h"]}px;'
        f'background:{c["bg"]};border-radius:{c["radius"]}px;{"box-shadow:" + c["shadow"] + ";" if c["shadow"] else ""}"></div>'
        for c in s["cases"])
    open(out, "w").write(f'<!doctype html><html><body style="margin:0;width:{w}px;height:{h}px;'
                         f'background:{s["backdrop"]};overflow:hidden">\n{divs}\n</body></html>\n')


def inside(c, x, y, inset):
    r = max(0, c["radius"] - inset)
    x0, y0, x1, y1 = c["x"] + inset, c["y"] + inset, c["x"] + c["w"] - inset, c["y"] + c["h"] - inset
    px, py = x + 0.5, y + 0.5
    if not (x0 <= px <= x1 and y0 <= py <= y1):
        return False
    cx = min(max(px, x0 + r), x1 - r)
    cy = min(max(py, y0 + r), y1 - r)
    return (px - cx) ** 2 + (py - cy) ** 2 <= r * r


def mean_diff(a, b, pts, ox=0):
    if not pts:
        return 0.0
    t = 0
    for x, y in pts:
        p, q = a.getpixel((x, y)), b.getpixel((x + ox, y))
        t += sum(abs(p[i] - q[i]) for i in range(3)) / 3
    return round(t / len(pts), 3)


def diff(cases_path, shell_png, spec_png, report=None):
    s = json.load(open(cases_path))
    sh = Image.open(shell_png).convert("RGB")
    sp = Image.open(spec_png).convert("RGB").crop((0, 0, *s["size"]))
    by = {c["name"]: c for c in s["cases"]}
    res = {}
    for c in s["cases"]:
        pin = [(x, y) for y in range(c["y"], c["y"] + c["h"]) for x in range(c["x"], c["x"] + c["w"])
               if inside(c, x, y, 2)]
        ring = [(x, y) for y in range(c["y"] - 40, c["y"] + c["h"] + 72) for x in range(c["x"] - 40, c["x"] + c["w"] + 40)
                if not inside(c, x, y, -2)]
        r = {"inside": mean_diff(sh, sp, pin), "outside": mean_diff(sh, sp, ring)}
        twin = by.get(c["name"] + "-plain")
        if twin:
            r["under"] = mean_diff(sh, sh, pin, twin["x"] - c["x"])
            r["under_spec"] = mean_diff(sp, sp, pin, twin["x"] - c["x"])
        mid = (c["x"] + c["w"] // 2, c["y"] + c["h"] * 3 // 4)
        r["mid_shell"], r["mid_spec"] = sh.getpixel(mid), sp.getpixel(mid)
        res[c["name"]] = r
    print(json.dumps(res, indent=1))
    if report:
        json.dump(res, open(report, "w"), indent=1)
    return res


if __name__ == "__main__":
    if sys.argv[1] == "html":
        html(*sys.argv[2:4])
    else:
        diff(*sys.argv[2:])
