# SPDX-License-Identifier: Apache-2.0
"""Where captured photos and scanned pages land in a note, per layout.

- Scroll: pictures one after another at the caret (Apple Notes).
- Pages: photos follow the caret like any picture; a scanned page is sized to fill a page's text area,
  so each scan sits on a page of its own and the next one starts the next page (Goodnotes' "scan as page").
- Canvas: a tidy row centred in what shows (Goodnotes' image tool centres what it inserts); a row that
  would land on something already there moves below everything instead.

Pictures stay pictures: the ink layer draws over them, so they are annotatable at once.
"""
from __future__ import annotations

from dataclasses import dataclass

from gi.repository import Gtk

CANVAS_PHOTO_WIDTH = 320
CANVAS_SCAN_WIDTH = 300
CANVAS_GAP = 16


@dataclass(frozen=True)
class Capture:
    data: bytes          # JPEG, as stored
    width: int
    height: int
    scan: bool = False


def layout_of(page) -> str:
    ink = getattr(page, "ink", None)
    return ink.layout if ink is not None else "scroll"


def scan_page_width(page, capture: Capture) -> int:
    """Pages: the width at which a scanned page fills (but does not pass) a page's text area."""
    from .notes_ink import page_text_size
    text_w, text_h = page_text_size(page.ink.frame.size)
    return max(120, int(min(text_w, text_h * capture.width / max(1, capture.height))) - 2)


def view_centre(page) -> tuple[float, float] | None:
    """The middle of what shows, in the text view's units (None before the note is on screen)."""
    ink = page.ink
    frame = ink.frame
    scroller = frame.get_ancestor(Gtk.ScrolledWindow)
    if scroller is None or scroller.get_width() <= 0 or frame.get_width() <= 0:
        return None
    found = scroller.translate_coordinates(frame, scroller.get_width() / 2, scroller.get_height() / 2)
    if not found or (len(found) == 3 and not found[0]):
        return None
    fx, fy = (found[1], found[2]) if len(found) == 3 else found
    return ink.sheet_point(fx, fy)


def insert_captures(page, captures: list[Capture]) -> int:
    """Store and insert every capture; returns how many went in."""
    if not captures or (not page.loading and not page.view.get_editable()):
        return 0
    layout = layout_of(page)
    if layout == "canvas":
        return _canvas_row(page, captures)
    count = 0
    page.buffer.begin_user_action()
    try:
        for capture in captures:
            name = page._store_picture(capture.data)
            width = scan_page_width(page, capture) if layout == "pages" and capture.scan else 0
            picture = page.insert_picture(name, width=width)
            if picture is not None:
                picture.fit()
                count += 1
    finally:
        page.buffer.end_user_action()
    return count


def _canvas_row(page, captures: list[Capture]) -> int:
    ink = page.ink
    widths = [CANVAS_SCAN_WIDTH if c.scan else CANVAS_PHOTO_WIDTH for c in captures]
    heights = [round(w * c.height / max(1, c.width)) for w, c in zip(widths, captures)]
    total = sum(widths) + CANVAS_GAP * (len(widths) - 1)
    centre = view_centre(page)
    if centre is not None:
        x0, y = max(0.0, centre[0] - total / 2), max(0.0, centre[1] - max(heights) / 2)
    else:
        x0, y = 0.0, ink.free_row()
    spots = []
    x = x0
    for width in widths:
        spots.append(x)
        x += width + CANVAS_GAP
    if any(ink._hit(sx + 1, y + 1) is not None for sx in spots):
        x0, y = 0.0, ink.free_row()                         # something is there: below everything
        spots = [x0 + sum(widths[:i]) + CANVAS_GAP * i for i in range(len(widths))]
    count = 0
    page.buffer.begin_user_action()
    try:
        for capture, sx, width in zip(captures, spots, widths):
            name = page._store_picture(capture.data)
            if ink.place_at(sx, y):
                line = page.buffer.get_iter_at_mark(page.buffer.get_insert()).get_line()
                found = ink._block_of_line(line)
                if found is not None:
                    _k, first, bx, by, _w = found
                    page.add_place(first, bx, by, float(width))
            picture = page.insert_picture(name, width=width)
            if picture is not None:
                picture.fit()
                count += 1
    finally:
        page.buffer.end_user_action()
    return count
