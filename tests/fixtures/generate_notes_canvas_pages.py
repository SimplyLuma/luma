#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Writes tests/fixtures/notes-canvas-pages: a generated Canvas note for notes_reopen_keeps_content_runtime.py.

Two copies of one drawn page (a grid with shapes), a block place after each and one at the end of the text,
one ink layer of drawn curves, a title and no typed text. note_crdt.bin is the note's live document: made
empty, then filled on a second device, by a build that did not keep the fields of an empty run at the end of
the page (its last place has no x, y or w). Ids, clocks and coordinates are fixed here, so a run writes the
same files again (the .png and .ink names also depend on zlib's output).

Needs pycrdt. From the repository root:
    PYTHONPATH=src/prairie-core:src/luma-platform/appkit python3 tests/fixtures/generate_notes_canvas_pages.py
"""
import hashlib
import json
import math
import shutil
import struct
import uuid
import zlib
from pathlib import Path
from unittest import mock

from luma_appkit.ink import InkLayer, Stroke
from prairie_apps import notes_crdt

OUT = Path(__file__).resolve().parent / 'notes-canvas-pages'
TITLE = 'Canvas pages'
OBJECT = notes_crdt.OBJECT
EPOCH = 1767225600  # 2026-01-01T00:00:00Z
WIDTH, HEIGHT = 720, 960  # the drawn page, in pixels
SHOWN = 900  # its width on the Canvas


def fixed_id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'https://example.org/notes-canvas-pages/{name}'))


NOTE, LAYER, DEVICE, OTHER = (fixed_id(name) for name in ('note', 'ink', 'device', 'other-device'))


def page_png() -> bytes:
    """A 48 px grid with a filled square, a ring and a triangle."""
    colours = [(255, 255, 255), (208, 214, 224), (64, 120, 200), (200, 96, 64), (72, 160, 104)]

    def colour(x: int, y: int) -> int:
        if 96 <= x < 288 and 144 <= y < 336:
            return 2
        if 72 <= math.hypot(x - 504, y - 288) < 96:
            return 3
        if 528 <= y < 816 and abs(x - 360) * 2 <= y - 528:
            return 4
        return 1 if x % 48 == 0 or y % 48 == 0 else 0

    rows = b''.join(b'\0' + bytes(colour(x, y) for x in range(WIDTH)) for y in range(HEIGHT))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', WIDTH, HEIGHT, 8, 3, 0, 0, 0))
            + chunk(b'PLTE', bytes(v for c in colours for v in c)) + chunk(b'IDAT', zlib.compress(rows, 9))
            + chunk(b'IEND', b''))


def ink_layer() -> InkLayer:
    """Waves and spirals, half anchored to the top of the note (freed when the Canvas opens), half free."""
    layer = InkLayer(LAYER, 'canvas', 'dots', 'a4', float(SHOWN), DEVICE)
    layer.set_view('canvas', 'dots', 'a4', stamp=f'{EPOCH * 1000}.{DEVICE}')
    for n in range(12):
        points = []
        for step in range(40):
            t = step / 39
            pressure = .25 + .5 * math.sin(math.pi * t)
            if n % 2:
                x, y = 160 * t, 24 + 20 * math.sin(2 * math.pi * t * (1 + n % 5))
            else:
                turn = 4 * math.pi * t
                x, y = 60 + 50 * t * math.cos(turn), 60 + 50 * t * math.sin(turn)
            points.append((x, y, pressure, .2, 0 if step == 0 else 8))
        left, top = 60 + 200 * (n % 4), 120 + 260 * (n // 4)
        anchor = {'after': [-1, ''], 'd': [left, top]} if n < 6 else {'at': [left + SHOWN, top]}
        layer.add(Stroke('pen' if n % 3 else 'highlighter', 'ink', 2.0 if n % 3 else 12.0, tuple(points),
                         id=uuid.uuid5(uuid.UUID(LAYER), str(n)).hex, anchor=anchor),
                  f'{EPOCH * 1000 + 2000 * (n + 1)}.{DEVICE}')
    return layer


def document(runs: list) -> bytes:
    """The page created empty on one device, then filled in on another."""
    made = notes_crdt.PageDoc(client_id=1001)
    with made.doc.transaction(origin=notes_crdt.IMPORT):
        made.meta['schema'] = notes_crdt.SCHEMA
    page = notes_crdt.PageDoc(made.state(), client_id=1002)
    with mock.patch.object(notes_crdt.time, 'time', lambda: EPOCH + 60):
        for body, some in ((f'{OBJECT}\n', [r for r in runs if r['end'] <= 2 and r['style'] != 'ink']),
                           (f'{OBJECT}\n{OBJECT}\n', runs)):
            # What that build saved: an empty run at the end is its style only.
            kept = [{k: r[k] for k in ('start', 'end', 'style')} if r['start'] == r['end'] == len(body) else r
                    for r in some]
            page.set_content(TITLE, body, kept)
            page.record_version(hashlib.sha256(body.encode()).hexdigest(), OTHER)
    return page.state()


def main() -> None:
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / 'attachments').mkdir(parents=True)

    def keep(data: bytes, suffix: str) -> str:
        name = hashlib.sha256(data).hexdigest() + suffix
        (OUT / 'attachments' / name).write_bytes(data)
        return name

    picture, ink = keep(page_png(), '.png'), keep(ink_layer().to_blob(), '.ink')
    runs = [
        {'start': 0, 'end': 0, 'style': 'ink', 'src': ink, 'id': LAYER},
        {'start': 0, 'end': 1, 'style': 'image', 'src': picture, 'width': SHOWN},
        {'start': 0, 'end': 2, 'style': 'place', 'x': 0.0, 'y': 1240.5, 'w': float(SHOWN)},
        {'start': 2, 'end': 3, 'style': 'image', 'src': picture, 'width': SHOWN},
        {'start': 2, 'end': 4, 'style': 'place', 'x': 940.5, 'y': 1232.0, 'w': float(SHOWN)},
        {'start': 4, 'end': 4, 'style': 'place', 'x': 1880.0, 'y': 1224.5, 'w': float(SHOWN)},
    ]
    note = {'id': NOTE, 'title': TITLE, 'body': f'{OBJECT}\n{OBJECT}\n', 'runs': runs,
            'source': 'generated by tests/fixtures/generate_notes_canvas_pages.py'}
    (OUT / 'note.json').write_text(json.dumps(note, indent=1) + '\n')
    (OUT / 'note_crdt.bin').write_bytes(document(runs))


if __name__ == '__main__':
    main()
