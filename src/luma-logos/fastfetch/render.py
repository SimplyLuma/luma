#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Render Luma's fastfetch logo: the lit orb of the site mark
(simplyluma.com/favicon.svg) as terminal cells.

Mark, in its 32-unit square: circle (16,16) r 8.5; linear gradient
(7,7)->(25,26) #FFC79A 0, #FE6819 .42, #F0568F 1; radial white glow at
(.35,.3) of its box, r .85, opacity .55 -> 0 at .55.

A cell is 1 wide and 2 tall. Edges are quadrant blocks against the
terminal ground; each cell takes the nearest of nine colours, chosen by
k-means over the cell averages, as fastfetch's $1..$9.

  render.py OUTDIR        write OUTDIR/luma.txt and OUTDIR/config.jsonc
"""

import math
import sys
from pathlib import Path

ROWS = 18
SAMPLES = 4
STOPS = [(0.0, (0xFF, 0xC7, 0x9A)), (0.42, (0xFE, 0x68, 0x19)), (1.0, (0xF0, 0x56, 0x8F))]
ACCENT = "#FE6819"
QUAD = {0b1000: "▘", 0b0100: "▝", 0b0010: "▖", 0b0001: "▗", 0b1100: "▀", 0b0011: "▄",
        0b1010: "▌", 0b0101: "▐", 0b1001: "▚", 0b0110: "▞", 0b1110: "▛", 0b1101: "▜",
        0b1011: "▙", 0b0111: "▟", 0b1111: "█"}

CONFIG = """// Luma's fastfetch defaults. ~/.config/fastfetch/config.jsonc overrides them.
{{
  "$schema": "https://github.com/fastfetch-cli/fastfetch/raw/dev/doc/json_schema.json",
  "logo": {{
    "type": "file",
    "source": "/usr/share/luma/fastfetch/luma.txt",
    "color": {{
{colors}
    }},
    "padding": {{ "top": 1, "left": 2, "right": 4 }}
  }},
  "display": {{
    "separator": "  ",
    "color": {{
      "title": "{accent}",
      "keys": "{accent}",
      "separator": "{accent}"
    }},
    "key": {{ "width": 10 }}
  }},
  "modules": [
    "title",
    "separator",
    "os",
    "host",
    "kernel",
    "uptime",
    "packages",
    "shell",
    {{ "type": "de", "key": "DE" }},
    "wm",
    "terminal",
    "cpu",
    "gpu",
    "memory",
    "disk",
    "locale",
    "break",
    "colors"
  ]
}}
"""


def gradient(t):
    t = max(0.0, min(1.0, t))
    for (a, ca), (b, cb) in zip(STOPS, STOPS[1:]):
        if t <= b:
            f = (t - a) / (b - a)
            return tuple(ca[i] + (cb[i] - ca[i]) * f for i in range(3))
    return STOPS[-1][1]


def orb(x, y):
    """The mark's colour at (x, y) in its 32-unit square."""
    c = gradient(((x - 7) * 18 + (y - 7) * 19) / (18 * 18 + 19 * 19))
    g = math.hypot(x - (7.5 + 0.35 * 17), y - (7.5 + 0.30 * 17)) / (0.85 * 17)
    a = 0.55 * (1 - g / 0.55) if g < 0.55 else 0.0
    return tuple(c[i] * (1 - a) + 255 * a for i in range(3))


def luma(c):
    return 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]


def distance(a, b):
    return sum((a[i] - b[i]) ** 2 for i in range(3))


def kmeans(colours, k):
    ordered = sorted(set(colours), key=luma)
    centres = [ordered[int((i + 0.5) * len(ordered) / k)] for i in range(k)]
    for _ in range(60):
        groups = [[] for _ in centres]
        for c in colours:
            groups[min(range(k), key=lambda j: distance(c, centres[j]))].append(c)
        moved = [tuple(sum(g[i] for g in grp) / len(grp) for i in range(3)) if grp else centres[j]
                 for j, grp in enumerate(groups)]
        if moved == centres:
            break
        centres = moved
    return sorted(centres, key=lambda c: -luma(c))


def cells():
    cols = 2 * ROWS
    found = {}
    for r in range(ROWS):
        for q in range(cols):
            mask, total, n = 0, [0.0, 0.0, 0.0], 0
            for bit, (ox, oy) in ((8, (0, 0)), (4, (1, 0)), (2, (0, 1)), (1, (1, 1))):
                hit = 0
                for sy in range(SAMPLES):
                    for sx in range(SAMPLES):
                        x = 7.5 + (q + (ox + (sx + 0.5) / SAMPLES) / 2) / cols * 17
                        y = 7.5 + (r + (oy + (sy + 0.5) / SAMPLES) / 2) / ROWS * 17
                        if (x - 16) ** 2 + (y - 16) ** 2 <= 8.5 ** 2:
                            hit += 1
                            c = orb(x, y)
                            total = [total[i] + c[i] for i in range(3)]
                            n += 1
                if 2 * hit > SAMPLES * SAMPLES:
                    mask |= bit
            if mask:
                found[(r, q)] = (mask, tuple(v / n for v in total))
    return found


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    out = Path(sys.argv[1])
    grid = cells()
    palette = kmeans([c for _, c in grid.values()], 9)
    lines = []
    for r in range(ROWS):
        line, current = [], None
        for q in range(2 * ROWS):
            if (r, q) not in grid:
                line.append(" ")
                continue
            mask, c = grid[(r, q)]
            index = min(range(9), key=lambda j: distance(c, palette[j])) + 1
            if index != current:
                line.append(f"${index}")
                current = index
            line.append(QUAD[mask])
        lines.append("".join(line).rstrip())
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    out.mkdir(parents=True, exist_ok=True)
    (out / "luma.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    colors = ",\n".join(f'      "{i}": "#{round(c[0]):02X}{round(c[1]):02X}{round(c[2]):02X}"'
                        for i, c in enumerate(palette, 1))
    (out / "config.jsonc").write_text(CONFIG.format(colors=colors, accent=ACCENT), encoding="utf-8")


if __name__ == "__main__":
    main()
