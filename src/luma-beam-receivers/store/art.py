# SPDX-License-Identifier: MPL-2.0
"""Writes the receiver apps' artwork as SVG: python3 art.py OUT_DIR. make-assets.sh
renders them to PNG at every size the stores and the Roku manifest need."""
import sys
from pathlib import Path

CAST = ('<path d="M2 8V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-6"/><path d="M2 12a9 9 0 0 1 8 8"/>'
        '<path d="M2 16a5 5 0 0 1 4 4"/><line x1="2" x2="2.01" y1="20" y2="20"/>')  # Lucide "cast", ISC


def mark(x, y, size):
    s = size / 24 * 0.62
    pad = (size - 24 * s) / 2
    return (f'<rect x="{x}" y="{y}" width="{size}" height="{size}" rx="{size * 0.24}" fill="#4B5BDC"/>'
            f'<g transform="translate({x + pad} {y + pad}) scale({s})" fill="none" stroke="#FFFFFF" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round">{CAST}</g>')


def scene(width, height, mark_size, text_size, subtitle=None):
    total = mark_size + text_size * 0.4 + text_size * 2.3
    x0 = (width - total) / 2
    y0 = (height - mark_size) / 2
    sub = (f'<text x="{width / 2}" y="{y0 + mark_size + text_size * 1.15}" font-family="Figtree" font-size="{text_size * 0.42}" '
           f'fill="#A3A3B0" text-anchor="middle">{subtitle}</text>') if subtitle else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
            f'<rect width="{width}" height="{height}" fill="#111114"/>{mark(x0, y0, mark_size)}'
            f'<text x="{x0 + mark_size + text_size * 0.4}" y="{y0 + mark_size / 2 + text_size * 0.36}" font-family="Figtree" '
            f'font-weight="600" font-size="{text_size}" fill="#F1F1F4">Beam</text>{sub}</svg>')


def icon(size):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}">'
            f'{mark(0, 0, size)}</svg>')


out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
(out / "icon.svg").write_text(icon(512))
(out / "banner.svg").write_text(scene(1280, 720, 220, 150))
(out / "background.svg").write_text(scene(1920, 1080, 260, 180, "Your Luma screen, on this TV"))
(out / "roku-icon.svg").write_text(scene(540, 405, 120, 84))
