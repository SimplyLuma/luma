# SPDX-License-Identifier: Apache-2.0
"""A note as PDF pages, drawn by the note's own drawing code: for Save a copy and for Print.

The open note's frame (NoteFrame: paper, text, pictures, PDF pages, handwriting) is snapshotted once on
the main thread with the caret, selection and handles hidden. Its render node is then drawn with cairo
into each page: text nodes stay text (vector and selectable), pictures stay pictures, ink stays paths.

    Pages   one PDF page per note page, at the paper size (A4 or Letter)
    Canvas  one page sized to all the content, with a margin
    Scroll  A4 pages, cut between lines of text wherever a page can end on one

`capture(window)` needs the main thread; `write_pdf(plan, target)` and `draw_page(plan, k, cr)` do not
touch widgets (the save runs `write_pdf` on a worker thread; Print calls `draw_page` from GTK).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import tempfile

from .notes_ink import INK_STYLE, PAPER_SIZES, paper_look

A4 = PAPER_SIZES["a4"]
SCROLL_MARGIN = 40.0     # points around a Scroll note's column on its A4 pages
CANVAS_MARGIN = 36.0     # points around a Canvas note's content
LIGHT_PAPER = (1.0, 1.0, 1.0)
DARK_PAPER = (0x2e / 255, 0x30 / 255, 0x38 / 255)    # NoteFrame's dark page
DARK_ISLAND = (0x25 / 255, 0x28 / 255, 0x2d / 255)   # the editor's dark content island (Scroll, Canvas)


def is_rich(note, layout: str) -> bool:
    """Whether a copy needs PDF to keep the note: ink, pictures, files or recordings, or a paper layout."""
    return layout in ("pages", "canvas") or any(run.get("style") in (INK_STYLE, "image", "file")
                                                for run in note.runs)


def plain_text(note) -> str:
    """The note as plain text: its title, then its words (attachments by name, pictures left out)."""
    body = note.plain_text.replace("￼", "").rstrip()
    title = note.title.strip()
    return (f"{title}\n\n{body}" if title else body) + "\n"


@dataclass
class Page:
    width: float                      # points
    height: float
    clip: tuple                       # (x, y, w, h) of the frame to show, frame pixels
    scale: float                      # points per frame pixel
    at: tuple = (0.0, 0.0)            # where the clip's corner lands on the page, points


@dataclass
class Plan:
    node: object                      # Gsk.RenderNode of the whole frame
    pages: list = field(default_factory=list)
    background: tuple = LIGHT_PAPER
    layout: str = "scroll"


def capture(window) -> Plan:
    """Snapshot the open note's frame and lay out its PDF pages. Main thread only."""
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Graphene, Gtk
    page, ink = window.page, window.page.ink
    frame, view, buffer = ink.frame, page.view, page.buffer
    layout = frame.layout
    marks = (buffer.get_iter_at_mark(buffer.get_insert()).get_offset(),
             buffer.get_iter_at_mark(buffer.get_selection_bound()).get_offset())
    chosen = getattr(page, "chosen", None)
    cursor, handle = view.get_cursor_visible(), frame.handle
    try:
        # What the note is, not what the person is doing: no caret, selection or handles.
        # Only what is painted changes (no relayout: a widget waiting for its size draws nothing).
        page.chosen = None
        at = buffer.get_iter_at_offset(marks[0])
        buffer.select_range(at, at)
        view.set_cursor_visible(False)
        frame.handle = None
        _settle(frame)
        width, height = frame.get_width(), frame.get_height()
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(frame).snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is None:
            raise RuntimeError("the note is still being laid out; try again")
    finally:
        view.set_cursor_visible(cursor)
        frame.handle = handle
        buffer.select_range(buffer.get_iter_at_offset(marks[0]), buffer.get_iter_at_offset(marks[1]))
        page.chosen = chosen
    tint = paper_look(frame.paper_colour)
    background = (_rgb(tint[0]) if tint else (DARK_PAPER if layout == "pages" else DARK_ISLAND)
                  if frame.dark else LIGHT_PAPER)
    plan = Plan(node=node, background=background, layout=layout)
    scale = frame.scale or 1.0
    column = frame.column(float(width))
    x0, y0, x1, y1 = frame._content(column)
    ox, oy = frame.origin
    if layout == "pages":
        page_w, page_h = PAPER_SIZES.get(frame.size, A4)
        pitch = frame.pitch()
        count = max(1, int((max(y1, 1.0) + frame.head_h) // pitch) + 1)
        for k in range(count):
            plan.pages.append(Page(page_w, page_h, (ox, oy + k * pitch * scale, page_w * scale, page_h * scale),
                                   1.0 / scale))
        return plan
    if layout == "canvas":
        fx, fy = frame.offset
        left, top = ox + (fx + x0) * scale, oy + (fy + y0) * scale
        w, h = (x1 - x0) * scale, (y1 - y0) * scale
        m = CANVAS_MARGIN * scale
        plan.pages.append(Page((x1 - x0) + 2 * CANVAS_MARGIN, (y1 - y0) + 2 * CANVAS_MARGIN,
                               (left - m, top - m, w + 2 * m, h + 2 * m), 1.0 / scale))
        return plan
    # Scroll: the column scaled to A4's width less its margins, cut between lines.
    bottom = max(1.0, min(float(height), y1 * scale))
    s = (A4[0] - 2 * SCROLL_MARGIN) / max(1.0, float(width))
    room = (A4[1] - 2 * SCROLL_MARGIN) / s
    tops = sorted(_line_tops(view, frame, Graphene))
    start = 0.0
    while start < bottom - 0.5:
        limit = start + room
        if limit >= bottom:
            end = bottom
        else:
            fits = [t for t in tops if start + room * 0.5 < t <= limit]
            end = max(fits) if fits else limit
        plan.pages.append(Page(A4[0], A4[1], (0.0, start, float(width), end - start), s,
                               (SCROLL_MARGIN, SCROLL_MARGIN)))
        start = end
    if not plan.pages:
        plan.pages.append(Page(A4[0], A4[1], (0.0, 0.0, float(width), 1.0), s, (SCROLL_MARGIN, SCROLL_MARGIN)))
    return plan


def _settle(widget, limit: float = 1.0) -> None:
    """Let one frame pass, so the hidden caret and selection are laid out (a widget waiting for its size
    draws nothing). Bounded: a window that is not drawing is captured as it stands."""
    import time
    from gi.repository import GLib
    clock = widget.get_frame_clock()
    if clock is None:
        return
    start = clock.get_frame_counter()
    widget.queue_draw()
    context, deadline = GLib.MainContext.default(), time.monotonic() + limit
    while clock.get_frame_counter() <= start + 1 and time.monotonic() < deadline:
        context.iteration(False) or time.sleep(0.002)


def _line_tops(view, frame, Graphene):
    """The top of every display line of the text, in frame pixels: where a page may end."""
    import gi
    from gi.repository import Gtk
    buffer = view.get_buffer()
    it = buffer.get_start_iter()
    tops = []
    for _ in range(200000):
        y, _h = view.get_line_yrange(it)
        _x, wy = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, y)
        ok, point = view.compute_point(frame, Graphene.Point().init(0.0, float(wy)))
        if ok:
            tops.append(point.y)
        if not view.forward_display_line(it):
            break
    return tops


def _rgb(text: str) -> tuple:
    text = text.lstrip("#")
    if len(text) != 6:
        return LIGHT_PAPER
    return tuple(int(text[i:i + 2], 16) / 255 for i in (0, 2, 4))


def draw_page(plan: Plan, index: int, cr, fit: tuple | None = None) -> None:
    """Page `index` into the cairo context `cr` (at the page's size in points, or scaled into `fit`)."""
    page = plan.pages[index]
    cr.save()
    if fit is not None:
        k = min(fit[0] / page.width, fit[1] / page.height)
        cr.scale(k, k)
    cr.rectangle(0, 0, page.width, page.height)
    cr.clip()
    cr.set_source_rgb(*plan.background)
    cr.paint()
    x, y, w, h = page.clip
    cr.translate(*page.at)
    cr.rectangle(0, 0, w * page.scale, h * page.scale)
    cr.clip()
    cr.scale(page.scale, page.scale)
    cr.translate(-x, -y)
    plan.node.draw(cr)
    cr.restore()


def write_pdf(plan: Plan, destination: Path, title: str = "") -> Path:
    """Write the plan's pages as a PDF at `destination`, atomically. Safe off the main thread."""
    import cairo
    destination = Path(destination)
    handle, temporary = tempfile.mkstemp(prefix=".export-", suffix=".pdf", dir=destination.parent)
    os.close(handle)
    try:
        first = plan.pages[0]
        surface = cairo.PDFSurface(temporary, first.width, first.height)
        if title and hasattr(surface, "set_metadata"):
            surface.set_metadata(cairo.PDFMetadata.TITLE, title)
        cr = cairo.Context(surface)
        for k, page in enumerate(plan.pages):
            surface.set_size(page.width, page.height)
            draw_page(plan, k, cr)
            cr.show_page()
        surface.finish()
        os.chmod(temporary, 0o644)
        os.replace(temporary, destination)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return destination


def write_text(note, destination: Path) -> Path:
    destination = Path(destination)
    handle, temporary = tempfile.mkstemp(prefix=".export-", dir=destination.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(plain_text(note))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, destination)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return destination
