# SPDX-License-Identifier: Apache-2.0
"""Handwriting on a Notes page: one ink layer per note, drawn around the text view.

The page row keeps the typed text as it always has. The ink is one zero-length run
``{"style": "ink", "start": 0, "end": 0, "src": "<sha256>.ink", "id": <layer id>}`` naming the layer's
current snapshot, a gzip blob kept beside the pictures (luma_appkit.ink.InkLayer). An older Notes skips the
run, shows the text and, through sync's lossy rule, never sends details back, so the ink survives.

Ink follows the words it was written on. Each stroke is stored in its own frame and anchored at pen-up:
- ``{"on": [offset, ctx], "d": [dx, dy]}``: the stroke touches a line of text (or the half-line margin beside
  it); its frame is rigid with the character at ``offset``.
- ``{"after": [offset, ctx], "d": [dx, dy]}``: open space; the frame sits below the paragraph that starts at
  ``offset`` (-1: the top of the note). A drawing wider than the column shrinks to fit, like a picture.
``ctx`` is the text around ``offset`` (up to 12 characters each side), so an anchor is found again after
an edit by a device that does not know about ink. Strokes of one word written within 1.5 s share one
anchor, so a handwritten word never splits. While a note is open the anchors ride text marks (a line
started at a paragraph's start pushes the paragraph and its ink down together).

- ``{"at": [x, y]}``: ink on a Canvas, in sheet units. Every stroke drawn on a Canvas is free, and ink
  anchored to the text (drawn in Scroll or Pages, or saved before Canvas ink was free) is freed where it
  shows once the Canvas is laid out, so editing the text never moves it. Leaving Canvas anchors it to
  the text again (``on`` a word it covers, else ``after`` the paragraph above it).

Layouts (the layer's ``layout``): Scroll (text flows at the window's width), Pages (paper pages at the
paper's text width, zoomed to fit, paragraphs that cross a page's foot start the next page) and Canvas
(the text column at the origin of a sheet that pans in every direction and zooms 25-400 %). NoteFrame lays
the text view and both canvases out in one sheet and scales it; typing in empty space below the text in
Pages and Canvas starts on the tapped row of the baseline grid (body line height down, 8 pt across).

Two InkCanvas widgets share the layer: ``under`` (highlighter, behind the text) and ``over`` (everything
else, on top; it takes the pen, and the mouse or finger while Draw is on).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import math
import re
import tempfile
import time
from pathlib import Path
from typing import Callable

INK_STYLE = "ink"
INK_NAME = re.compile(r"^[0-9a-f]{64}\.ink$")
CTX = 12
GROUP_MS = 1500
MAX_INK_BYTES = 8 * 1024 * 1024
PEN_AWAY_S = 3.0
CLICK_SLOP = 4.0     # frame pixels a mouse may move and still click (more: it draws)
PEN_TAP_S = 1.0      # a finger tap this soon after the pen is the writing hand, not a tap
LAYOUTS = ("scroll", "pages", "canvas")
PAPER_SIZES = {"a4": (595.0, 842.0), "letter": (612.0, 792.0)}   # points; 1 pt draws as 1 px at 100 %
PAGE_MARGIN = 72.0
# The paper's colour on Pages and Canvas (the layer's ``paper_colour``; '' follows light and dark): GoodNotes'
# white, cream and dark papers, and a light grey. (colour, dark?, rule colour): "Ink" and the text follow the
# paper, light on dark paper and dark on light paper, whatever the appearance (Apple's adaptive ink).
PAPER_TINTS = {
    "white": ("#ffffff", False, "rgba(40,60,120,0.13)"),
    "cream": ("#f6efdc", False, "rgba(120,86,30,0.17)"),
    "grey": ("#e6e8eb", False, "rgba(30,40,70,0.15)"),
    "dark": ("#25272c", True, "rgba(255,255,255,0.11)"),
}
# A custom paper ('#rrggbb') is dark below this relative luminance (WCAG): about where #f2f2f4 text on it
# reads as well as #1d1d22 does. Its rules and dots are neutral, white on dark and black on light.
DARK_PAPER_LUMINANCE = 0.18
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def relative_luminance(colour: str) -> float:
    """WCAG relative luminance of '#rrggbb' (0 black ... 1 white)."""
    def channel(text):
        c = int(text, 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(colour[i:i + 2]) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def paper_look(colour: str | None) -> tuple[str, bool, str, str] | None:
    """How a paper colour draws: (fill, dark?, rule colour, dot colour), or None for no colour of its own
    ('' or unknown: the appearance decides). Presets keep their look; a custom '#rrggbb' is dark by its
    luminance, and then "Ink" and the text turn light as on the Dark paper."""
    tint = PAPER_TINTS.get(colour or "")
    if tint is not None:
        dot = ("rgba(255,255,255,0.14)" if tint[1] else
               "rgba(90,62,20,0.20)" if colour == "cream" else "rgba(0,0,0,0.15)")
        return tint[0], tint[1], tint[2], dot
    if not colour or not _HEX.fullmatch(colour):
        return None
    if relative_luminance(colour) < DARK_PAPER_LUMINANCE:
        return colour.lower(), True, "rgba(255,255,255,0.11)", "rgba(255,255,255,0.14)"
    return colour.lower(), False, "rgba(0,0,0,0.13)", "rgba(0,0,0,0.15)"

PAGE_GAP = 32.0
DARK_SHEET = "rgba(200,185,245,0.055)"          # over the dark page's surface: #2e3038
CANVAS_COLUMN = 600.0
CANVAS_PAD = 640.0      # least room to pan past the content on every side (sheet units)
# The Canvas has no edge (Freeform): the scrollable room is the content and the view, with ROOM_VIEWS
# windows' worth more on every side; panning within a window of its edge makes more (any direction,
# negative coordinates too). WORLD bounds it "within reason": sheet coordinates stay where float32 render
# transforms (GSK, Graphene) still place a point to 1/128 unit (1/2 px at the deepest zoom), and inside
# cairo's 24.8 fixed-point range at that zoom.
ROOM_VIEWS = 2.0
WORLD = 100_000.0
HOME_MARGIN = 32.0      # a Canvas note opens with its content this far from the window's top-left
# Zoom: the Canvas from 10 % (the whole of a big board in one window; the dot grid thins out) to 6400 %
# (vector ink and text stay sharp; see WORLD for why not further). Scroll and Pages never go below fit width.
ZOOM_RANGE = (0.1, 64.0)
PAGE_ZOOM_RANGE = (1.0, 8.0)
DOT_STEP = 24.0         # Canvas dots: one every 24 units...
DOT_MIN_PX = 12.0       # ...or every 4th, 16th... while closer than this on screen (Freeform, Figma)
DOT_PX = 1.5            # on-screen size of a dot at every zoom
ZOOM_SNAP = 0.08        # a pinch ending this close to 100 % settles at 100 %
GRID_X = 8.0
TOOL_ROOM = 96.0        # draw mode: blank room under the last line, so the tool row never covers ink


def page_text_size(size: str) -> tuple[float, float]:
    """The text area of a page of `size` ('a4' or 'letter'), in points."""
    w, h = PAPER_SIZES.get(size, PAPER_SIZES["a4"])
    return w - 2 * PAGE_MARGIN, h - 2 * PAGE_MARGIN


def paginate(lines, text_h: float, pitch: float) -> dict:
    """Where paragraphs must start a new page: `lines` are (key, top, height) laid out without breaks, top
    down. Returns {key: pixels to add above it}. A paragraph that would cross the foot of a page's text area
    (or start in the gap between pages) moves to the next page; one taller than a page stays where it is."""
    pushes, shift = {}, 0.0
    for key, top, height in lines:
        top += shift
        page = int(top // pitch)
        foot = page * pitch + text_h
        if height <= text_h and top > page * pitch + 0.5 and top + height > foot + 0.5:
            push = (page + 1) * pitch - top
            pushes[key] = round(push)
            shift += round(push)
    return pushes


# ── the note format (no GTK) ────────────────────────────────────────────────────────────────────────────

def ink_run(runs) -> dict | None:
    return next((run for run in runs if run.get("style") == INK_STYLE), None)


def without_ink(runs) -> tuple:
    return tuple(run for run in runs if run.get("style") != INK_STYLE)


def valid_ink_run(run: dict) -> bool:
    return (run.get("start") == 0 and run.get("end") == 0 and isinstance(run.get("src"), str)
            and bool(INK_NAME.match(run["src"])) and isinstance(run.get("id"), str) and 0 < len(run["id"]) <= 64)


def make_ctx(text: str, offset: int) -> str:
    if offset < 0:
        return ""
    return text[max(0, offset - CTX):offset + CTX]


def find_offset(text: str, offset: int, ctx: str) -> int:
    """Where an anchor is now: the old offset if its context still matches there, else the match of the
    context nearest the old offset, else the old offset clamped to the text."""
    if offset < 0:
        return -1
    split = min(CTX, offset)
    if not ctx or text[offset - split:offset - split + len(ctx)] == ctx:
        return min(offset, len(text))
    best = None
    for found in re.finditer(re.escape(ctx), text):
        at = found.start() + split
        if best is None or abs(at - offset) < abs(best - offset):
            best = at
    if best is None and len(ctx) > split:  # the text after the anchor alone
        after = ctx[split:]
        for found in re.finditer(re.escape(after), text):
            if best is None or abs(found.start() - offset) < abs(best - offset):
                best = found.start()
    return min(len(text), offset if best is None else best)


def store_ink(blob: bytes, directory: Path) -> str:
    """Keep a layer snapshot by its content address, like a picture (write, flush, rename)."""
    name = hashlib.sha256(blob).hexdigest() + ".ink"
    target = directory / name
    if target.exists() and target.stat().st_size == len(blob):
        return name
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".ink-", dir=directory)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return name


def read_layer(run: dict | None, directory: Path, device: str = "local"):
    """The layer a run names, or None when there is no run or its blob is not on this device."""
    from luma_appkit.ink import InkLayer
    if run is None or not valid_ink_run(run):
        return None
    path = directory / run["src"]
    try:
        data = path.read_bytes()
        if len(data) > MAX_INK_BYTES or hashlib.sha256(data).hexdigest() + ".ink" != run["src"]:
            return None
        return InkLayer.from_blob(data, device)
    except (OSError, ValueError, gzip.BadGzipFile, json.JSONDecodeError):
        return None


def write_run(layer, directory: Path) -> dict:
    return {"start": 0, "end": 0, "style": INK_STYLE, "src": store_ink(layer.to_blob(), directory), "id": layer.id}


def runs_with_own_layer(runs, directory: Path) -> tuple:
    """`runs` for another note (a duplicate): its ink layer gets an id of its own, so two notes never share a
    layer (a layer merges only with saves of the same layer). A run whose blob is not here loses its ink."""
    import uuid
    out = []
    for run in runs:
        if run.get("style") == INK_STYLE:
            layer = read_layer(run, directory)
            if layer is None:
                continue
            layer.id = str(uuid.uuid4())
            run = write_run(layer, directory)
        out.append(run)
    return tuple(out)


def merge_ink_runs(mine, theirs, directory: Path) -> tuple:
    """`mine` with its ink merged with the ink of `theirs` (two saves of one page): the union of both
    layers, so neither device's strokes are lost and no second page is needed. A layer whose blob is not
    here is left out of the merge; the run this device can show wins."""
    a, b = ink_run(mine), ink_run(theirs)
    if b is None or (a is not None and a.get("src") == b.get("src")):
        return tuple(mine)
    if a is None:
        return tuple(sorted((*mine, b), key=lambda r: (int(r["start"]), int(r["end"]), str(r["style"]))))
    la, lb = read_layer(a, directory), read_layer(b, directory)
    if la is None or lb is None:
        keep = a if la is not None or lb is None else b
    else:
        keep = write_run(la.merge(lb), directory)   # the same bytes whichever side merges
    return tuple(keep if run is a else run for run in mine)


def repair_anchors(layer, text: str) -> int:
    """Find every anchor again in `text` (another device edited it without knowing the ink); returns how
    many moved."""
    moved = 0
    for item in layer.items.values():
        anchor = item.get("anchor")
        if not isinstance(anchor, dict):
            continue
        for kind in ("on", "after"):
            spot = anchor.get(kind)
            if isinstance(spot, list) and len(spot) == 2:
                now = find_offset(text, int(spot[0]), str(spot[1]))
                if now != spot[0]:
                    anchor[kind] = [now, make_ctx(text, now)]
                    moved += 1
    if moved:
        layer._strokes.clear()
    return moved


# ── the editor (GTK) ────────────────────────────────────────────────────────────────────────────────────

def _gtk():
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, GLib, Gtk
    return Gdk, GLib, Gtk


def _frame_class():
    """NoteFrame, defined on first use (the module imports without GTK)."""
    global _NoteFrame
    if _NoteFrame is not None:
        return _NoteFrame
    import gi
    gi.require_version("Gsk", "4.0")
    from gi.repository import Gdk, Graphene, Gsk, Gtk

    class NoteFrame(Gtk.Widget):
        """The note's sheet: the text view at the column width, the two ink canvases over the whole sheet,
        laid out in sheet units and drawn at ``scale`` from ``origin``; Pages draws paper behind it."""

        __gtype_name__ = "NotesInkFrame"

        def __init__(self, ink: "NoteInk") -> None:
            super().__init__(hexpand=True)
            self.ink = ink
            self.layout = "scroll"
            self.size = "a4"
            self.zoom = 1.0
            self.room = 0.0
            self.lift = 0.0                         # room below the end while a grown bar lifts a picture over it
            self.scale = 1.0
            self.origin = (0.0, 0.0)
            self.offset = (0.0, 0.0)               # where the text view sits on the canvases (sheet units)
            self.pages = 1
            self.extent = (0.0, 0.0, 1.0, 1.0)      # canvas: sheet box of everything, before the pan pad
            self.dark = False
            self.paper = "plain"
            self.paper_colour = ""                  # one of PAPER_TINTS, "#rrggbb", or "" (follows light and dark)
            self.head = None                        # Pages/Canvas: the note's icon and title, on the sheet
            self.head_h = 0.0
            self.lag = (0.0, 0.0)                   # Canvas grew left/up: drawn back until the scroll follows
            self.nudge = (0.0, 0.0)                 # Canvas: the scroll's sub-pixel part, kept in the origin
            self._keeping = False
            self.hold_extent = False
            self.focus = None                       # zooming: (sheet point less offset, viewport point) to hold
            self.handle = None                      # (block, "left"|"right") under the pointer
            self.base_w = 0.0                       # Scroll/Pages: the width at 100 % (zooming keeps the column)
            self.pinch_from = None                  # pinching: frame point under the fingers at the start
            self.pinch_at = None                    # ...and now
            self.pinch_scale = 1.0
            self._pinch_settling = False            # pinch over: its picture stays until the new zoom is laid out

        # sheet geometry
        def column(self, width: float) -> float:
            if self.layout == "pages":
                return page_text_size(self.size)[0]
            if self.layout == "canvas":
                sx = self.ink.shift()[0]
                return max([CANVAS_COLUMN + sx] + [x + sx + w for _l, x, _y, w in self.ink.blocks()])
            return max(1.0, self._base(width))

        def _base(self, width: float) -> float:
            """Scroll/Pages zoomed in: lay out at the width the note had at 100 % (the frame is wider)."""
            return self.base_w if self.zoom != 1.0 and self.base_w > 0 else width

        def pitch(self) -> float:
            return PAPER_SIZES.get(self.size, PAPER_SIZES["a4"])[1] + PAGE_GAP

        _kept = None                            # (where the frame sat, scroll moved): scrolled, not laid out yet

        def _sits(self, scroller):
            found = self.translate_coordinates(scroller, 0, 0)
            return tuple(found[-2:])

        def to_sheet(self, x: float, y: float) -> tuple[float, float]:
            x, y = x + self.lag[0], y + self.lag[1]
            if self._kept is not None:
                # The scroll has what `lag` held back, but the frame moves with it only at the next layout:
                # until then its pixels, and what is on screen, are still the ones before.
                scroller = self._scroller()
                if scroller is not None and self._sits(scroller) == self._kept[0]:
                    x, y = x + self._kept[1][0], y + self._kept[1][1]
                else:
                    self._kept = None
            return (x - self.origin[0]) / self.scale, (y - self.origin[1]) / self.scale

        def text_top(self) -> float:
            """Pages: the top of a page's text area on the sheet (page breaks are measured from it)."""
            return PAGE_MARGIN

        def _head_height(self, column: float) -> float:
            if self.head is None or self.head.get_parent() is not self or not self.head.get_visible():
                return 0.0
            return float(self.head.measure(Gtk.Orientation.VERTICAL, max(1, int(column)))[1])

        def from_sheet(self, x: float, y: float) -> tuple[float, float]:
            return x * self.scale + self.origin[0], y * self.scale + self.origin[1]

        def _text_height(self, column: float) -> float:
            view = self.ink.view
            _m, natural, _b, _n = view.measure(Gtk.Orientation.VERTICAL, max(1, int(column)))
            return float(natural)

        def _content(self, column: float) -> tuple[float, float, float, float]:
            """The box of the text and every placed stroke, in the view's units (text at 0, 0)."""
            x0, y0, x1, y1 = 0.0, -self.head_h, column, self._text_height(column)
            box = self.ink.ink_box()
            if box is not None:
                ox, oy = self.offset
                x0, y0 = min(x0, box[0] - ox), min(y0, box[1] - oy)
                x1, y1 = max(x1, box[2] - ox), max(y1, box[3] - oy)
            return x0, y0, x1, y1

        def _geometry(self, width: float):
            """(scale, origin, view offset, sheet w, sheet h): the canvases' frame starts at `origin` (widget
            pixels) drawn at `scale`; the text view sits at `view offset` in it (sheet units)."""
            column = self.column(width)
            self.head_h = self._head_height(column)
            x0, y0, x1, y1 = self._content(column)
            if self.layout == "pages":
                page_w, _page_h = PAPER_SIZES.get(self.size, PAPER_SIZES["a4"])
                base = self._base(width)
                scale = (min(1.0, max(0.2, base / page_w)) if base > 0 else 1.0) * self.zoom
                pitch = self.pitch()
                self.pages = max(1, int((max(y1, 1.0) + self.head_h + self.room) // pitch) + 1)
                sheet_h = self.pages * pitch - PAGE_GAP + self.lift
                ox = max(0.0, (width - page_w * scale) / 2)
                return scale, (ox, 0.0), (PAGE_MARGIN, PAGE_MARGIN + self.head_h), page_w, sheet_h
            if self.layout == "canvas":
                self.extent = (x0, y0, x1, y1)
                rx0, ry0, rx1, ry1 = self._room_new = self._make_room((x0, y0, x1, y1))
                if self.zoom == 1.0:
                    self.nudge = (0.0, 0.0)          # at 100 % the text sits on whole pixels
                return self.zoom, self.nudge, (-rx0, -ry0), rx1 - rx0, ry1 - ry0 + self.room + self.lift
            return self.zoom, (0.0, 0.0), (0.0, 0.0), column, max(y1, 1.0) + self.room + self.lift

        # ── the Canvas's room: no edge, ever ──
        _room = None                            # (x0, y0, x1, y1) laid out now, sheet units less the offset
        _room_new = None
        _room_queued = False
        _watched = None

        def reset_room(self) -> None:
            """A note or layout shown afresh: the room is made again and the view goes home."""
            self._room = None
            self.nudge = (0.0, 0.0)

        def _scroller(self):
            return self.get_ancestor(Gtk.ScrolledWindow)

        def _window(self, scroller) -> tuple[float, float]:
            if scroller is None or scroller.get_width() <= 0:
                return 1200.0, 800.0
            return float(scroller.get_width()), float(scroller.get_height())

        def view_box(self, zoom: float | None = None):
            """What the window shows, in sheet units less the offset: where a zoom about to be laid out
            puts it (focus), else where the scroll has it now; None before the note is on screen."""
            scroller = self._scroller()
            vw, vh = self._window(scroller)
            if self.focus is not None:
                zoom = self.zoom if zoom is None else zoom
                (sx, sy), (vx, vy) = self.focus
                x0, y0 = sx - vx / zoom, sy - vy / zoom
                return x0, y0, x0 + vw / zoom, y0 + vh / zoom
            if scroller is None or not self.get_mapped() or self._room is None:
                return None
            found = self.translate_coordinates(scroller, 0, 0)
            fx, fy = (found[1], found[2]) if len(found) == 3 else found
            x0, y0 = self.to_sheet(-fx, -fy)
            x0, y0 = x0 - self.offset[0], y0 - self.offset[1]
            return x0, y0, x0 + vw / self.scale, y0 + vh / self.scale

        def home(self, content) -> tuple[float, float]:
            """Where a Canvas note opens: its content's top-left, a little in from the window's."""
            return min(0.0, content[0]) - HOME_MARGIN, content[1] - HOME_MARGIN

        def _make_room(self, content):
            """The sheet's extent (sheet units less the offset): the content and the view, with ROOM_VIEWS
            windows more on every side, inside WORLD. Kept while it still has a window of room around the
            view (no relayout while panning); its left and top only grow except when zooming (a shrink
            there moves the scroll under a pan)."""
            vw, vh = self._window(self._scroller())
            zoom = self.zoom
            view = self.view_box(zoom)
            if view is None:
                hx, hy = self.home(content)
                view = (hx, hy, hx + vw / zoom, hy + vh / zoom)
            px, py = max(CANVAS_PAD, ROOM_VIEWS * vw / zoom), max(CANVAS_PAD, ROOM_VIEWS * vh / zoom)
            need = (min(content[0], view[0]), min(content[1], view[1]),
                    max(content[2], view[2]), max(content[3], view[3]))
            want = (max(-WORLD, need[0] - px), max(-WORLD, need[1] - py),
                    min(WORLD, need[2] + px), min(WORLD, need[3] + py))
            have = self._room
            if have is None:
                return want
            if self.hold_extent:
                # A picture or block is being dragged: the sheet's left/top stay put until it is let go,
                # so the view does not scroll under the finger (the drag would chase itself).
                return (have[0], have[1], max(have[2], want[2]), max(have[3], want[3]))
            mx, my = vw / zoom, vh / zoom
            roomy = (have[0] <= max(-WORLD, need[0] - mx) and have[1] <= max(-WORLD, need[1] - my)
                     and have[2] >= min(WORLD, need[2] + mx) and have[3] >= min(WORLD, need[3] + my))
            snug = (have[0] >= need[0] - 2 * px and have[1] >= need[1] - 2 * py
                    and have[2] <= need[2] + 2 * px and have[3] <= need[3] + 2 * py)
            if roomy and snug:
                return have
            if self.focus is None:
                want = (min(want[0], have[0]), min(want[1], have[1]), want[2], want[3])
            return want

        def shifted(self, dx: float, dy: float) -> None:
            """Canvas: a block went into negative space (or came back) and the text view moved by (-dx, -dy)
            on the sheet to hold it; everything in view units moves by (dx, dy) so nothing shifts on screen."""
            if self._room is not None:
                r = self._room
                self._room = (r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy)
                self.offset = (self.offset[0] - dx, self.offset[1] - dy)
            if self._room_new is not None:
                r = self._room_new
                self._room_new = (r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy)
            x0, y0, x1, y1 = self.extent
            self.extent = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
            if self.focus is not None:
                (fx, fy), at = self.focus
                self.focus = ((fx + dx, fy + dy), at)
            self.queue_resize()

        def grid_origin(self) -> tuple[float, float]:
            """Where the note's (0, 0) sits on the sheet: the dots and the snap grid count from it."""
            sx, sy = self.ink.shift() if self.layout == "canvas" else (0, 0)
            return self.offset[0] + sx, self.offset[1] + sy

        def board(self):
            """The canvas proper (sheet units less the offset): the content and CANVAS_PAD around it."""
            x0, y0, x1, y1 = self.extent
            return x0 - CANVAS_PAD, y0 - CANVAS_PAD, x1 + CANVAS_PAD, y1 + CANVAS_PAD

        def board_px(self, scale, origin):
            x0, y0, x1, y1 = self.board()
            ox, oy = self.offset
            return (origin[0] + (x0 + ox) * scale, origin[1] + (y0 + oy) * scale,
                    origin[0] + (x1 + ox) * scale, origin[1] + (y1 + oy) * scale)

        RESCUE_PART = 0.1                       # of the window's width or height
        RESCUE_MS = 400

        def rescue(self) -> bool:
            """After a gesture: if less than RESCUE_PART of the window shows board on an axis, glide the
            least way that brings that much back (the one thing that moves the view on its own)."""
            scroller = self._scroller()
            if self.layout != "canvas" or scroller is None or self.pinch_from is not None or self.focus is not None:
                return False
            view = self.view_box()
            if view is None:
                return False
            bx0, by0, bx1, by1 = self.board()
            move = []
            for lo, hi, v0, v1 in ((bx0, bx1, view[0], view[2]), (by0, by1, view[1], view[3])):
                want = min(self.RESCUE_PART * (v1 - v0), hi - lo)
                if min(hi, v1) - max(lo, v0) >= want - 1e-6:
                    move.append(0.0)
                elif v0 > hi - want:
                    move.append((hi - want - v0) * self.scale)      # board off to the left/top
                else:
                    move.append((lo + want - v1) * self.scale)      # off to the right/bottom
            if not any(move):
                return False
            h, v = scroller.get_hadjustment(), scroller.get_vadjustment()
            start, t0 = (h.get_value(), v.get_value()), [None]

            def step(_widget, clock):
                now = clock.get_frame_time() / 1000.0
                if t0[0] is None:
                    t0[0] = now
                k = min(1.0, (now - t0[0]) / 320.0)
                ease = 1 - (1 - k) ** 3
                h.set_value(start[0] + move[0] * ease)
                v.set_value(start[1] + move[1] * ease)
                return k < 1.0
            scroller.add_tick_callback(step)
            return True

        def _watch_scroll(self, scroller) -> None:
            if self._watched is scroller:
                return
            self._watched = scroller
            for adj in (scroller.get_hadjustment(), scroller.get_vadjustment()):
                adj.connect("value-changed", lambda *_: (self._near_edge(), self._settle()))

        _settling = 0
        _moved_at = 0

        def _settle(self) -> None:
            """The scroll moved (a finger, a trackpad, the wheel): once it has lain still, _rescue. A finger that
            catches a glide, or a trackpad, ends no pan of the touch router's: the board stayed out of sight."""
            from gi.repository import GLib
            self._moved_at = GLib.get_monotonic_time()
            if self._settling or self.layout != "canvas":
                return

            def still():
                touch = self.ink.touch
                if (GLib.get_monotonic_time() - self._moved_at < self.RESCUE_MS * 1000
                        or (touch is not None and touch.fingers) or self.ink.over.busy):
                    return True
                self._settling = 0
                self.rescue()
                return False
            self._settling = GLib.timeout_add(self.RESCUE_MS // 2, still)

        def _near_edge(self) -> None:
            """Panned to within a window of the room's edge: lay out again, which makes more room."""
            if (self.layout != "canvas" or self._room is None or self._room_queued or self.pinch_from is not None
                    or self.focus is not None):
                return
            view = self.view_box()
            if view is None:
                return
            vw, vh = self._window(self._scroller())
            mx, my = vw / self.scale, vh / self.scale
            x0, y0, x1, y1 = self._room
            if ((view[0] - x0 < mx and x0 > -WORLD) or (view[1] - y0 < my and y0 > -WORLD)
                    or (x1 - view[2] < mx and x1 < WORLD) or (y1 - view[3] < my and y1 < WORLD)):
                self._room_queued = True
                self.queue_resize()

        def do_get_request_mode(self):
            return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

        def do_measure(self, orientation, for_size):
            if orientation == Gtk.Orientation.HORIZONTAL:
                if self.layout == "canvas":
                    scale, _o, _off, sheet_w, _h = self._geometry(CANVAS_COLUMN)
                    natural = int(sheet_w * scale)
                    return natural, natural, -1, -1
                if self.zoom != 1.0 and self.base_w > 0:
                    scale, _o, _off, sheet_w, _h = self._geometry(self.base_w)
                    natural = int(max(self.base_w, sheet_w * scale))
                    return natural, natural, -1, -1
                return 1, 1, -1, -1
            width = for_size if for_size > 0 else (self.get_width() or 600)
            scale, origin, _off, _w, sheet_h = self._geometry(width)
            natural = int(origin[1] + sheet_h * scale) + 1
            return natural, natural, -1, -1

        def _scroll_by(self, scroller, dx: float, dy: float) -> None:
            """Scroll the note by (dx, dy) widget pixels. Until the scroll follows (next idle), the sheet is
            drawn back by that much, so nothing on screen jumps in between. The scroll moves by whole pixels:
            the viewport puts the note at whole pixels (it drops the scroll's fraction), so a fractional lag
            drawn here would be dropped there, a jump of up to a pixel on the frame the scroll follows. On
            the Canvas the fraction is kept in the sheet's origin (nudge), so what shows stays exact."""
            if self.layout == "canvas" and self.zoom != 1.0:
                nx, ny = self.nudge
                ix, iy = float(round(dx - nx)), float(round(dy - ny))
                self.nudge = (nx + ix - dx, ny + iy - dy)
                dx, dy = ix, iy
            else:
                dx, dy = float(round(dx)), float(round(dy))
            if not (dx or dy):
                return
            self.lag = (self.lag[0] + dx, self.lag[1] + dy)
            self.queue_draw()
            if self._keeping:
                return
            self._keeping = True
            from gi.repository import GLib
            def keep():
                self._keeping = False
                lag, self.lag = self.lag, (0.0, 0.0)
                h, v = scroller.get_hadjustment(), scroller.get_vadjustment()
                before, sat = (h.get_value(), v.get_value()), self._sits(scroller)
                for adj, d in ((scroller.get_hadjustment(), lag[0]), (scroller.get_vadjustment(), lag[1])):
                    adj.set_value(adj.get_value() + d)
                went = (h.get_value() - before[0], v.get_value() - before[1])
                self._kept = (sat, went) if any(went) else None
                if self.ink.touch is not None:
                    self.ink.touch.rebase(*lag)          # a pan under way goes on from the moved scroll
                self.queue_draw()
                return False
            GLib.idle_add(keep, priority=GLib.PRIORITY_HIGH_IDLE)

        def _hold_focus(self, scroller, scale, origin, offset) -> None:
            """Zooming: the sheet point under the fingers (or pointer) stays under them."""
            (sx, sy), (vx, vy) = self.focus
            self.focus = None
            px, py = (sx + offset[0]) * scale + origin[0], (sy + offset[1]) * scale + origin[1]
            # the frame need not start at the scrolled content's corner (a centred column has margins)
            found = self.translate_coordinates(scroller, 0, 0)
            fx, fy = (found[1], found[2]) if len(found) == 3 else found
            fx += scroller.get_hadjustment().get_value()
            fy += scroller.get_vadjustment().get_value()
            want = (px + fx - vx, py + fy - vy)
            move = []
            for adj, target, lag in zip((scroller.get_hadjustment(), scroller.get_vadjustment()), want, self.lag):
                now = adj.get_value() + lag              # where the scroll is headed already
                top = max(adj.get_lower(), adj.get_upper() - adj.get_page_size())
                move.append(min(top, max(adj.get_lower(), target)) - now)
            self._scroll_by(scroller, *move)

        def do_size_allocate(self, width, height, _baseline):
            if self.zoom == 1.0 and self.layout != "canvas":
                self.base_w = float(width)
            if self._pinch_settling:
                self._pinch_settling = False
                self.pinch_stop()
            scale, origin, offset, sheet_w, sheet_h = self._geometry(width)
            scroller = self.get_ancestor(Gtk.ScrolledWindow) if self.get_mapped() else None
            if self.layout == "canvas":
                if self._room is None and self.focus is None and scroller is not None:
                    self.focus = (self.home(self.extent), (0.0, 0.0))     # a note shown afresh opens home
                self._room, self._room_queued = self._room_new, False
                if scroller is not None:
                    self._watch_scroll(scroller)
            else:
                self._room = None
            if self.focus is not None and scroller is not None:
                self._hold_focus(scroller, scale, origin, offset)
            elif self.layout == "canvas" and self.offset != offset and scroller is not None:
                # Ink drawn past the left or top edge grew the sheet: keep what is on screen where it is.
                self._scroll_by(scroller, (offset[0] - self.offset[0]) * scale, (offset[1] - self.offset[1]) * scale)
            self.focus = None
            if self.layout == "canvas":
                origin = self.nudge                     # the scroll's fraction, as _scroll_by left it
            moved = self.offset != offset
            self.scale, self.origin, self.offset = scale, origin, offset
            if moved:
                self.ink.relayout(resize=False)
            column = self.column(width)
            def base():
                return Gsk.Transform.new().translate(Graphene.Point().init(*origin)).scale(scale, scale)
            text_h = max(1, int(self._text_height(column)))
            if self.head_h > 0:
                self.head.allocate(max(1, int(column)), max(1, int(self.head_h)), -1,
                                   base().translate(Graphene.Point().init(offset[0], offset[1] - self.head_h)))
            self.ink.view.allocate(max(1, int(column)), text_h, -1,
                                   base().translate(Graphene.Point().init(*offset)))
            wide = max(int(sheet_w), int(width / scale)) + 1
            tall = max(int(sheet_h), int(height / scale)) + 1
            for canvas in (self.ink.under, self.ink.over):
                canvas.view_scale = scale            # tool widths are screen sizes at every zoom
                canvas.allocate(wide, tall, -1, base())
            self.ink.after_allocate()

        def do_dispose(self):
            for child in (self.ink.under, self.head, self.ink.view, self.ink.over):
                if child is not None and child.get_parent() is self:
                    child.unparent()

        # ── a pinch: the note drawn live under the fingers' transform; laid out once at the end ──
        # Everything that comes into view while the fingers are down is drawn (strokes, pictures, text,
        # paper): the children's render nodes are cached by GTK, so a frame is one transform over them. The
        # paper is drawn in screen space at the pinch's scale, so dots and lines keep their on-screen size
        # and the frame after the lift is the same as the last one under the fingers.
        def pinch_start(self, at) -> None:
            self.pinch_from = self.pinch_at = at
            self.pinch_scale = 1.0
            self._pinch_settling = False
            self._show_all_ink(True)            # zooming out shows more than the canvases drew near the view
            self.queue_draw()

        def pinch_move(self, scale: float, at) -> None:
            self.pinch_scale, self.pinch_at = scale, at
            self.queue_draw()

        def pinch_commit(self) -> None:
            """The zoom is set: keep drawing the pinch until the next layout has the new zoom."""
            self._pinch_settling = True

        def pinch_stop(self) -> None:
            self.pinch_from = self.pinch_at = None
            self.pinch_scale = 1.0
            self._show_all_ink(False)
            self.queue_draw()

        def _show_all_ink(self, on: bool) -> None:
            for canvas in (self.ink.under, self.ink.over):
                if canvas is not None and getattr(canvas, "show_all", on) != on:
                    canvas.show_all = on
                    canvas.queue_draw()

        def pinch_view(self):
            """(scale, origin): where the sheet is drawn now, in frame pixels, pinch included."""
            if self.pinch_from is None:
                return self.scale, (self.origin[0] - self.lag[0], self.origin[1] - self.lag[1])
            s = self.pinch_scale
            (fx, fy), (ax, ay) = self.pinch_from, self.pinch_at
            return self.scale * s, (ax + s * (self.origin[0] - self.lag[0] - fx),
                                    ay + s * (self.origin[1] - self.lag[1] - fy))

        def _visible(self):
            scroller = self.get_ancestor(Gtk.ScrolledWindow)
            if scroller is None:
                return Graphene.Rect().init(0, 0, self.get_width(), self.get_height())
            found = scroller.translate_coordinates(self, 0, 0)
            x, y = (found[1], found[2]) if len(found) == 3 else found
            return Graphene.Rect().init(x, y, scroller.get_width(), scroller.get_height())

        def do_snapshot(self, snapshot):
            if self.pinch_from is not None:
                if PINCH_TIMES is not None:
                    t = time.perf_counter()
                    self._pinch_snapshot(snapshot)
                    PINCH_TIMES.append((time.perf_counter() - t) * 1000)
                else:
                    self._pinch_snapshot(snapshot)
                return
            self._paint(snapshot)

        def _pinch_snapshot(self, snapshot):
            if True:
                scale, origin = self.pinch_view()
                r = self._visible()
                background = self._background(scale, origin, (r.get_x(), r.get_y(), r.get_width(), r.get_height()))
                if background is not None:
                    snapshot.append_node(background)
                fx, fy = self.pinch_from
                ax, ay = self.pinch_at
                s = self.pinch_scale
                snapshot.save()
                snapshot.translate(Graphene.Point().init(ax, ay))
                snapshot.scale(s, s)
                snapshot.translate(Graphene.Point().init(-fx, -fy))
                self._paint(snapshot, paper=False)
                snapshot.restore()

        def _paint(self, snapshot, paper: bool = True):
            lagging = self.lag != (0.0, 0.0)
            if lagging:
                snapshot.save()
                snapshot.translate(Graphene.Point().init(-self.lag[0], -self.lag[1]))
            if paper:
                lx, ly = abs(self.lag[0]), abs(self.lag[1])
                background = self._background(self.scale, self.origin, (-lx, -ly, self.get_width() + 2 * lx,
                                                                        self.get_height() + 2 * ly))
                if background is not None:
                    snapshot.append_node(background)
            for child in (self.ink.under, self.head, self.ink.view, self.ink.over):
                if child is self.ink.view:
                    self.ink.paint_pictures(snapshot, front=False)   # pictures sit behind the text...
                    if self.layout != "scroll":
                        self._snapshot_text(snapshot)
                    else:
                        self.snapshot_child(child, snapshot)
                    self.ink.paint_pictures(snapshot, front=True)    # ...unless brought in front of it
                elif child is not None and child.get_parent() is self:
                    self.snapshot_child(child, snapshot)
            if self.handle is not None:
                self._handle(snapshot)
            self.ink.pictures.paint(snapshot)          # the chosen picture's outline, handles, guides
            if lagging:
                snapshot.restore()

        def _background(self, scale, origin, rect):
            """The paper, dots or lines as one render node over `rect` (frame pixels), the sheet drawn at
            `scale` from `origin`; built again only when what they depend on changes. A pen stroke redraws
            the ink canvas, and GTK snapshots its parents again each frame: drawing thousands of dots in
            Python every frame (about 6 ms on a Surface) cost every other frame at 90 Hz."""
            if self.layout not in ("pages", "canvas"):
                return None
            key = (self.layout, self.paper, self.paper_colour, self.dark, self.size, self.pages, scale, origin,
                   self.grid_origin(), rect, self.ink.grid_row() if self.paper != "plain" else None)
            if key != self._bg_key:
                snap = Gtk.Snapshot()
                tint = paper_look(self.paper_colour)
                x, y, w, h = rect
                if self.layout == "canvas":
                    # The board: the content and CANVAS_PAD around it. Outside, the plain background, so
                    # its edge reads as an edge (one can pan and zoom past it freely).
                    ax0, ay0, ax1, ay1 = self.board_px(scale, origin)
                    x, y = max(x, ax0), max(y, ay0)
                    w, h = min(rect[0] + w, ax1) - x, min(rect[1] + h, ay1) - y
                    rect = (x, y, w, h)
                if self.layout == "canvas" and tint is not None and w > 0 and h > 0:
                    snap.append_color(self._rgba(tint[0]), Graphene.Rect().init(x, y, w, h))
                if self.layout == "pages":
                    self._paper(snap, scale, origin)
                elif self.paper == "plain":
                    self._dots(snap, scale, origin, rect)
                else:
                    self._rule(snap, scale, origin, x, y, x + w, y + h)
                self._bg_key, self._bg_node = key, snap.to_node()
            return self._bg_node

        _bg_key = None
        _bg_node = None

        def _snapshot_text(self, snapshot) -> None:
            """The text, each block's share of it moved to where the block is (beside an earlier block)."""
            view = self.ink.view
            boxes = self.ink.block_boxes()
            if not any(box[7] for box in boxes):
                self.snapshot_child(view, snapshot)
                return
            top = self.origin[1] + self.offset[1] * self.scale
            far = float(max(self.get_width(), self.get_height())) + 4096.0
            for k, box in enumerate(boxes):
                y0 = top + box[4] * self.scale if k else -far
                y1 = top + boxes[k + 1][4] * self.scale if k + 1 < len(boxes) else far
                if y1 <= y0:
                    continue
                snapshot.save()
                snapshot.translate(Graphene.Point().init(0, box[7] * self.scale))
                snapshot.push_clip(Graphene.Rect().init(-far, y0, 2 * far, y1 - y0))
                self.snapshot_child(view, snapshot)
                snapshot.pop()
                snapshot.restore()

        def _handle(self, snapshot) -> None:
            """The side of the block under the pointer: a short bar to drag (move on the left, width on
            the right)."""
            k, side = self.handle
            placed = {line for line, *_rest in self.ink.blocks()}
            boxes = [box for box in self.ink.block_boxes() if box[0] in placed]
            if k >= len(boxes):
                return
            _f, _l, x0, x1, _band, top, bottom, dy = boxes[k]
            x, y = self.from_sheet(self.offset[0] + (x0 - 6 if side == "left" else x1 + 6),   # in the gutter
                                   self.offset[1] + (top + bottom) / 2 + dy)
            h = min(28.0, max(12.0, (bottom - top) * self.scale))
            rect = Gsk.RoundedRect()
            rect.init_from_rect(Graphene.Rect().init(x - 2, y - h / 2, 4, h), 2)
            snapshot.push_rounded_clip(rect)
            snapshot.append_color(self._rgba("rgba(61,139,255,0.9)"),
                                  Graphene.Rect().init(x - 2, y - h / 2, 4, h))
            snapshot.pop()

        def _rule(self, snapshot, scale, origin, x0: float, y0: float, x1: float, y1: float) -> None:
            """Lined, Grid or Dots paper over (x0, y0)-(x1, y1) in frame pixels: the baseline grid the
            text snaps to (rows of the body line height from the text's top, 8 pt across); every 4th row
            (16th...) while rows would be closer than 6 px."""
            row = self.ink.grid_row() * scale
            if row <= 0:
                return
            while row < 6:
                row *= 4
            tint = paper_look(self.paper_colour)
            colour = self._rgba(tint[2] if tint else "rgba(255,255,255,0.10)" if self.dark else "rgba(40,60,120,0.13)")
            grid = self.grid_origin()
            top = origin[1] + grid[1] * scale
            left = origin[0] + grid[0] * scale
            first_y = top + math.ceil((y0 - top) / row) * row
            first_x = left + math.ceil((x0 - left) / row) * row
            if self.paper == "dots":
                _repeat_dot(snapshot, colour, DOT_PX, first_x, first_y, x1, y1, row)
                return
            y = first_y
            while y < y1:
                snapshot.append_color(colour, Graphene.Rect().init(x0, y, x1 - x0, 1))
                y += row
            if self.paper == "grid":
                x = first_x
                while x < x1:
                    snapshot.append_color(colour, Graphene.Rect().init(x, y0, 1, y1 - y0))
                    x += row

        def _rgba(self, text: str):
            colour = Gdk.RGBA()
            colour.parse(text)
            return colour

        def _paper(self, snapshot, s, origin):
            page_w, page_h = PAPER_SIZES.get(self.size, PAPER_SIZES["a4"])
            x, top = origin
            tint = paper_look(self.paper_colour)
            # A sheet without a colour of its own is the page's surface (on dark a little lighter), see-through:
            # the page's light lies under it and shows on it.
            paper = self._rgba(tint[0]) if tint else self._rgba(DARK_SHEET) if self.dark else None
            edge = self._rgba("rgba(255,255,255,0.12)" if self.dark else "rgba(0,0,0,0.12)")
            shade = self._rgba("rgba(0,0,0,0.40)" if self.dark else "rgba(30,30,60,0.16)")
            for k in range(self.pages):
                y = top + k * self.pitch() * s
                rect = Graphene.Rect().init(x, y, page_w * s, page_h * s)
                rounded = Gsk.RoundedRect()
                rounded.init_from_rect(rect, 6 * s)
                snapshot.append_outset_shadow(rounded, shade, 0, 2, 0, 14)
                snapshot.push_rounded_clip(rounded)
                if paper is not None:
                    snapshot.append_color(paper, rect)
                if self.paper != "plain":
                    margin = 28 * s
                    self._rule(snapshot, s, origin, x + margin, y + PAGE_MARGIN * s, x + (page_w * s) - margin,
                               y + (page_h - PAGE_MARGIN / 2) * s)
                snapshot.pop()
                snapshot.append_border(rounded, [1.0] * 4, [edge] * 4)
            snapshot.save()
            snapshot.translate(Graphene.Point().init(0, top))
            self.ink.page_numbers(snapshot, x, page_w * s, page_h * s, self.pitch() * s, s)
            snapshot.restore()

        def _dots(self, snapshot, scale, origin, rect):
            """Canvas dots: one dot drawn once, repeated by the renderer over `rect` (a repeat node: the
            cost does not grow with the sheet; thousands of Python append_color calls took ~10 ms on the
            Surface). A dot is DOT_PX on screen at every zoom; the grid is every DOT_STEP units from the
            text's corner, thinned to every 4th (16th...) while closer than DOT_MIN_PX, the finer grid
            fading out on the way (Freeform)."""
            x, y, w, h = rect
            if w <= 0 or h <= 0 or scale <= 0:
                return
            step = DOT_STEP * scale
            while step < DOT_MIN_PX:
                step *= 4
            tint = paper_look(self.paper_colour)
            dot = self._rgba(tint[3] if tint else "rgba(255,255,255,0.14)" if self.dark else "rgba(0,0,0,0.13)")
            grid = self.grid_origin()
            gx, gy = origin[0] + grid[0] * scale, origin[1] + grid[1] * scale
            fade = max(0.0, min(1.0, (step - DOT_MIN_PX) / DOT_MIN_PX))   # 0 where the grid thins out
            levels = [(step, 1.0)] if fade >= 1.0 else [(step * 4, 1.0), (step, fade)]
            for pitch, alpha in levels:
                if alpha <= 0.02:
                    continue
                colour = dot.copy()
                colour.alpha *= alpha
                ox = gx + math.floor((x - gx) / pitch) * pitch
                oy = gy + math.floor((y - gy) / pitch) * pitch
                _repeat_dot(snapshot, colour, DOT_PX, ox, oy, x + w, y + h, pitch)

    _NoteFrame = NoteFrame
    return NoteFrame


_NoteFrame = None
_PAPER_CSS = None
PINCH_TIMES = None      # a list: each pinch frame's snapshot time (ms) is added (tests measure the budget)


def _repeat_dot(snapshot, colour, size: float, x0: float, y0: float, x1: float, y1: float, pitch: float) -> None:
    """A dot of `size` px every `pitch` px from (x0, y0) to (x1, y1), as one repeat node."""
    if x1 <= x0 or y1 <= y0:
        return
    from gi.repository import Graphene, Gsk, Gtk
    tile = Gtk.Snapshot()
    tile.append_color(colour, Graphene.Rect().init(x0, y0, size, size))
    child = tile.to_node()
    snapshot.append_node(Gsk.RepeatNode.new(Graphene.Rect().init(x0, y0, x1 - x0, y1 - y0), child,
                                            Graphene.Rect().init(x0, y0, pitch, pitch)))


def _paper_css() -> None:
    """On a paper with its own colour the text takes the paper's ink, not the appearance's."""
    global _PAPER_CSS
    from gi.repository import Gdk, Gtk
    display = Gdk.Display.get_default()
    if _PAPER_CSS is not None or display is None:
        return
    _PAPER_CSS = Gtk.CssProvider()
    _PAPER_CSS.load_from_string(
        ".nt-on-light-paper textview.view, .nt-on-light-paper text, .nt-on-light-paper label"
        " { color: #1d1d22; caret-color: #1d1d22; }\n"
        ".nt-on-dark-paper textview.view, .nt-on-dark-paper text, .nt-on-dark-paper label"
        " { color: #f2f2f4; caret-color: #f2f2f4; }\n")
    Gtk.StyleContext.add_provider_for_display(display, _PAPER_CSS, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)


class NoteInk:
    """The ink of the open note, drawn around a RichTextPage's text view.

    ``widget`` replaces the text view in the window. ``on_tools(bool)`` is told when the markup tools
    should show (pen near, Draw on) and step back (typing after the pen left); ``on_changed()`` when the
    ink changed (the window saves).
    """

    def __init__(self, page, directory: Path | Callable[[], Path], on_tools: Callable[[bool], None] = lambda _on: None,
                 on_changed: Callable[[], None] = lambda: None, device: str = "local") -> None:
        Gdk, GLib, Gtk = _gtk()
        from luma_appkit import InkCanvas
        from luma_appkit.ink import InkHistory, InkLayer
        self.page, self.view = page, page.view
        self._directory = directory
        self.device = device
        self.on_tools, self.on_changed = on_tools, on_changed
        # The pen tools' details (widths, colours, lasso options) are open: a press outside folds them and
        # does nothing else (Apple Notes, GoodNotes). Returns True when it folded something.
        self.fold_details: Callable[[], bool] = lambda: False
        self.under = InkCanvas(role="under")
        self.over = InkCanvas(role="over")
        self.under.pair(self.over)
        for canvas in (self.under, self.over):
            canvas.placement = self._place
            canvas.placement_token = self._placed
            canvas.set_can_target(False)
        self.over.anchoring = self._anchor
        # The lasso picks up handwriting only: pictures, PDFs and recordings are separate from the writing
        # and move by a tap or a drag of their own (GoodNotes, Apple Notes). pick_boxes() stays for callers.
        self._pick = None                        # [(item, x, y, width)] as picked up, while a lasso drag lasts
        self.over.connect("changed", self._changed)
        self.over.connect("pen-near", lambda _c, near: self._pen(near))
        self.frame = _frame_class()(self)
        for child in (self.under, self.view, self.over):
            child.set_parent(self.frame)
        self.widget = self.frame
        self.widget.set_name("nt-ink")
        # A pen touching the text while the tools are away: that stroke is ink (pens that do not hover).
        # A GestureStylus handles every pen event it sees and so stops it there; it steps aside (phase NONE)
        # while the tools show, so the ink canvas gets the pen (_target).
        watch = Gtk.GestureStylus(stylus_only=True)
        watch.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        watch.connect("proximity", self._pen_watch)
        watch.connect("down", self._pen_watch_down)
        watch.connect("motion", self._pen_watch_motion)
        watch.connect("up", self._pen_watch_up)
        self.widget.add_controller(watch)
        self._pen_watch_ctl = watch
        # The pen comes near and touches down at once (2 to 5 ms apart on a Surface): its first motion made
        # the tools show and the ink canvas targetable, but GTK sends the press to the widget it picked at
        # that motion, the text, and picks again only at the next motion; the text took the press and put a
        # caret there. A pen press that reaches the text while the tools show is ink: it goes to the canvas.
        late = Gtk.GestureStylus(stylus_only=True)
        late.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        late.connect("down", self._pen_late_down)
        late.connect("motion", self._pen_watch_motion)
        late.connect("up", self._pen_watch_up)
        self.view.add_controller(late)
        self._pen_late_ctl = late
        # A pen hovering anywhere over the note wakes the tools: a motion controller only looks (never
        # stops the event), so it can watch the whole page (watch_pen) and not just the text column.
        self._pen_hover_ctl = Gtk.EventControllerMotion(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        self._pen_hover_ctl.connect("motion", self._pen_hover)
        self._pen_hover_ctl.connect("enter", self._pen_hover)
        self.widget.add_controller(self._pen_hover_ctl)
        # Decided 1: a drawing shrunk to fit a narrow column opens full size when tapped.
        tap = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        tap.connect("pressed", self._tap_pressed)
        tap.connect("released", self._tap_released)
        self.widget.add_controller(tap)
        self._tapped = None
        # Two fingers: Canvas zooms; elsewhere spreading them on a shrunk drawing opens it full size.
        # (Pinch and every other finger: notes_touch.TouchRouter on the scroller, see own_touch.)
        self.touch = None
        from .notes_picture_edit import PictureEdit
        self.pictures = PictureEdit(self)        # choose, resize, move, turn, crop pictures by hand
        self._pinch_from = None
        zoom_keys = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        zoom_keys.connect("scroll", self._ctrl_scroll)
        self.widget.add_controller(zoom_keys)
        self.on_layout: Callable[[str], None] = lambda _layout: None
        self._page_serial, self._paginated = 0, -1
        self._paginating = False
        self.block_layout = None                  # the editor's DocumentBlockLayout (page breaks)
        self.shrunk: list[tuple] = []             # (canvas box, stroke ids) of drawings drawn smaller
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.view.add_controller(keys)
        self.page.buffer.connect_after("changed", lambda *_: self.relayout())
        self.view.connect("notify::width", lambda *_: self.relayout())
        # Pages/Canvas, one press gesture before the text sees it: a block's left edge moves the block (its
        # ink goes with it), its right edge sets its width, a tap in empty space starts a block there, and a
        # press on a block drawn beside an earlier one puts the caret (or a drag the selection) in its text.
        edge = Gtk.GestureDrag(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        edge.connect("drag-begin", self._edge_begin)
        edge.connect("drag-update", self._edge_update)
        edge.connect("drag-end", self._edge_end)
        self.widget.add_controller(edge)
        self._edge = None
        hover = Gtk.EventControllerMotion()
        hover.connect("motion", self._edge_hover)
        hover.connect("leave", lambda *_: self._edge_hover(None, -1e9, -1e9))
        self.widget.add_controller(hover)
        self.drawing = False
        self.pen_mode = False
        self._forwarding = False
        self._last_pen = 0.0
        self._last_stroke: tuple[float, dict, tuple] | None = None
        self._marks: dict[str, object] = {}       # item id -> Gtk.TextMark (None: top of note)
        self._mark_at: dict[tuple, object] = {}   # (kind, buffer offset) -> mark, while placing
        self._places: dict[str, tuple] | None = None
        self._ink_box = None       # (the places it was worked out with, box)
        self.kept_run: dict | None = None         # a run whose blob is not here: kept as it is
        self.dark = False
        self._new_layer = lambda: InkLayer(device=self.device)
        self._history = InkHistory
        self.set_layer(self._new_layer())

    # ── the layer ──
    @property
    def directory(self) -> Path:
        return self._directory() if callable(self._directory) else self._directory

    @property
    def layer(self):
        return self.over.layer

    def set_layer(self, layer) -> None:
        history = self._history(layer)
        for canvas in (self.under, self.over):
            canvas.layer, canvas.history = layer, history
        self._places = None
        self.under.refresh()

    def load(self, run: dict | None, body: str) -> None:
        """Show the ink of a note just loaded into the page (after RichTextPage.load)."""
        self._clear_marks()
        layer = read_layer(run, self.directory, self.device)
        self.kept_run = run if run is not None and layer is None else None
        if layer is None:
            layer = self._new_layer()
            if run is not None and isinstance(run.get("id"), str):
                layer.id = run["id"]
        else:
            repair_anchors(layer, body)
        self.set_layer(layer)
        self._last_stroke = None
        self._unfree_tries = 0
        self._pinned_tries = 0
        for item_id, item in layer.items.items():
            self._bind(item_id, item.get("anchor"))
        self.frame.reset_room()
        self._apply_layout()
        self.relayout()

    def run(self, body: str) -> dict | None:
        """The ink run for saving `body`: anchors brought up to date from their marks, the snapshot stored."""
        layer = self.layer
        if not layer.items and not layer.view_at:
            return self.kept_run
        carriers = self.page._carriers()
        for item_id, item in layer.items.items():
            anchor, mark = item.get("anchor"), self._marks.get(item_id)
            if not isinstance(anchor, dict) or mark is None or mark.get_deleted() or "at" in anchor:
                continue
            kind = "on" if "on" in anchor else "after"
            offset = self.page.body_index(self.page.buffer.get_iter_at_mark(mark).get_offset(), carriers)
            now = [offset, make_ctx(body, offset)]
            if anchor[kind] != now:   # the context too: text typed at the mark leaves the offset alone
                anchor[kind] = now
                layer._strokes.pop(item_id, None)
        if self.kept_run is not None:
            layer.id = self.kept_run.get("id", layer.id)
        return write_run(layer, self.directory)

    def merge_from(self, run: dict | None) -> bool:
        """Another save of this page (sync) has ink too: take the union into the open layer."""
        other = read_layer(run, self.directory, self.device)
        if other is None or run.get("src") == (self.kept_run or {}).get("src"):
            return False
        merged = self.layer.merge(other)
        if (set(merged.items) == set(self.layer.items) and merged.erased == self.layer.erased
                and merged.moved == self.layer.moved and merged.view_at == self.layer.view_at
                and (merged.id, merged.width) == (self.layer.id, self.layer.width)):
            return False
        keep_history = self.over.history
        for item_id in set(merged.items) - set(self.layer.items):
            self._bind(item_id, merged.items[item_id].get("anchor"))
        self.layer.items, self.layer.erased, self.layer.moved = merged.items, merged.erased, merged.moved
        self.layer.layout, self.layer.paper, self.layer.size = merged.layout, merged.paper, merged.size
        self.layer.paper_colour = merged.paper_colour
        self.layer.places_for, self.layer.places_kept = merged.places_for, merged.places_kept
        self.layer.view_at = merged.view_at
        self.layer.id, self.layer.width = merged.id, merged.width
        self._unfree_tries = 0
        self._apply_layout()
        self.layer._strokes.clear()
        self.kept_run = None
        self.over.history = self.under.history = keep_history
        self.relayout()
        return True

    # ── modes ──
    def set_drawing(self, on: bool) -> None:
        self.drawing = bool(on)
        self.over.set_drawing(self.drawing)
        self._target()
        self._tools(self.drawing or self.pen_mode)

    @property
    def read_only(self) -> bool:
        """The page takes no input (a deleted page, a page shared to read): no pen, no finger, no handles."""
        return not self.view.get_editable()

    def set_markup(self, on: bool) -> None:
        """The note's Draw toggle: on draws with any pointer (pen, finger, mouse); off is typing, and a
        pen that woke the tools steps back too until it comes near again."""
        on = on and not self.read_only
        if not on:
            self.pen_mode = False
        else:
            self.leave_text()
        self.set_drawing(on)

    def _tools(self, shown: bool) -> None:
        # Decided 4: while the tools show, the sheet ends with room under the last line, so the tool row
        # never covers the end of the note.
        self.frame.room = TOOL_ROOM if shown else 0.0
        self.frame.queue_resize()
        self.on_tools(shown)

    theme_dark = False

    def set_dark(self, dark: bool) -> None:
        """The appearance went light or dark; the paper's own colour, where it has one, decides the ink."""
        self.theme_dark = dark
        self._tone()

    def paper_tint(self) -> str:
        """The paper colour shown: Pages and Canvas only (Scroll has no paper)."""
        colour = getattr(self.layer, "paper_colour", "")
        return colour if self.layout in ("pages", "canvas") and paper_look(colour) is not None else ""

    def _tone(self) -> None:
        tint = paper_look(self.paper_tint())
        dark = tint[1] if tint else self.theme_dark
        self.dark = dark
        self.frame.dark = dark
        self.frame.paper_colour = self.paper_tint()
        self.frame.queue_draw()
        self.under.set_dark(dark)
        self.over.set_dark(dark)
        _paper_css()
        for css, on in (("nt-on-light-paper", tint is not None and not dark), ("nt-on-dark-paper", tint is not None and dark)):
            (self.frame.add_css_class if on else self.frame.remove_css_class)(css)
        tone = None if tint is None else "dark" if dark else "light"
        if tone != self.paper_tone:
            self.paper_tone = tone
            self.on_tone(tone)

    paper_tone = None                              # "light"/"dark" while a coloured paper sets the tone
    on_tone: Callable[[str | None], None] = staticmethod(lambda _tone: None)

    def set_tool(self, tool: str) -> None:
        self.over.set_tool(tool)

    def set_style(self, ink: str | None = None, width: float | None = None) -> None:
        self.over.set_style(ink=ink, width=width)

    def set_eraser(self, mode: str) -> None:
        """'stroke' (whole strokes) or 'partial'."""
        self.over.set_eraser(mode)

    def tools_shown(self) -> bool:
        return self.drawing or self.pen_mode

    def has_pen(self) -> bool:
        """This device writes with a pen: one was seen here, or the seat has a pen digitizer. Then the pen
        always writes and fingers never draw (Apple Notes' "Only Draw with Apple Pencil")."""
        if self._last_pen or self.over.pen_seen or self.under.pen_seen:
            return True
        Gdk = _gtk()[0]
        seat = self.widget.get_display().get_default_seat()
        if seat is None:
            return False
        return bool(seat.get_tools()) or bool(seat.get_devices(Gdk.SeatCapabilities.TABLET_STYLUS))

    def finger_draws(self) -> bool:
        """A finger draws only in the Draw mode, and only on a device without a pen (phones)."""
        return self.drawing and not self.has_pen()

    def finger_stroke(self, phase: str, x: float = 0.0, y: float = 0.0) -> None:
        """The touch router hands over a finger drawing (frame pixels): "begin", "move", "end", "cancel"."""
        if phase == "begin":
            self.over.begin(*self.frame.to_sheet(x, y), None)
        elif phase == "move":
            self.over.extend(*self.frame.to_sheet(x, y), None)
        elif phase == "end":
            self.over.end()
        else:
            self.over.cancel()

    def undo(self) -> bool:
        return self.over.undo()

    def redo(self) -> bool:
        return self.over.redo()

    def _target(self) -> None:
        shown = self.drawing or self.pen_mode
        self.over.set_can_target(shown)
        Gtk = _gtk()[2]
        watch_ctl = self._pen_watch_ctl
        stays = not shown or self._forwarding is watch_ctl   # a stroke it forwards keeps going through it
        watch_ctl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE if stays else Gtk.PropagationPhase.NONE)

    def watch_pen(self, host) -> None:
        """Notice a hovering pen anywhere over ``host`` (the note's scroller), not only over the text."""
        self._pen_hover_ctl.get_widget().remove_controller(self._pen_hover_ctl)
        host.add_controller(self._pen_hover_ctl)

    def _pen_hover(self, controller, _x, _y) -> None:
        if by_pen(controller.get_current_event()):
            self._pen(True)

    def _pen(self, near: bool) -> None:
        if self.read_only:
            return
        self._last_pen = time.monotonic()
        if near and not self.pen_mode:
            self.pen_mode = True
            self._target()
            self._tools(True)

    def _pen_watch(self, gesture, _x, _y) -> None:
        self._pen(True)

    def _pen_watch_down(self, gesture, x, y) -> None:
        # A pen with no hover touches down on the text: that first stroke is ink, not a caret move.
        if self.read_only or self.over.get_can_target():
            return
        self._forward(gesture, x, y)

    def _pen_late_down(self, gesture, x, y) -> None:
        if self.read_only or not self.over.get_can_target() or self._forwarding:
            return                                 # (tools away: the watch above has it)
        self._forward(gesture, x, y)

    def _forward(self, gesture, x, y) -> None:
        """The pen's stroke, pressed on `gesture`'s widget, is ink: it goes to the ink canvas until it lifts."""
        Gdk, _GLib, Gtk = _gtk()
        self._forwarding = gesture                 # before _pen(): this gesture keeps the stroke until it lifts
        self._pen(True)
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        ok, pressure = gesture.get_axis(Gdk.AxisUse.PRESSURE)
        event = gesture.get_current_event()
        self.over.begin(*self._pen_sheet(gesture, x, y), pressure if ok else 1.0,
                        t_ms=event.get_time() if event is not None else None)

    def _pen_sheet(self, gesture, x, y):
        """A point in `gesture`'s widget -> sheet units."""
        widget = gesture.get_widget()
        if widget is not self.frame:
            found = widget.translate_coordinates(self.frame, x, y)
            x, y = (found[1], found[2]) if len(found) == 3 else found
        return self.frame.to_sheet(x, y)

    def _pen_watch_motion(self, gesture, x, y) -> None:
        self._last_pen = time.monotonic()
        if self._forwarding is gesture:
            Gdk = _gtk()[0]
            ok, backlog = gesture.get_backlog()
            last = None
            for c in (backlog or ()) if ok else ():   # every sample, as InkCanvas takes them
                a = c.axes
                last = (c.time, a[int(Gdk.AxisUse.X)], a[int(Gdk.AxisUse.Y)])
                self.over.extend(*self._pen_sheet(gesture, last[1], last[2]), a[int(Gdk.AxisUse.PRESSURE)],
                                 t_ms=c.time)
            event = gesture.get_current_event()
            now = event.get_time() if event is not None else None
            if last is None or (now, x, y) != last:
                ok, pressure = gesture.get_axis(Gdk.AxisUse.PRESSURE)
                self.over.extend(*self._pen_sheet(gesture, x, y), pressure if ok else 1.0, t_ms=now)

    def _pen_watch_up(self, gesture, _x, _y) -> None:
        if self._forwarding is gesture:
            self._forwarding = False
            self.over.end()
            self._target()                         # now the ink canvas takes the pen

    def leave_text(self) -> bool:
        """Typing ends: the caret and the on-screen keyboard go away, and a block a tap started that is
        still empty goes too. Returns whether the text had the focus."""
        self._drop_started()
        if not self.view.has_focus():
            return False
        buffer = self.page.buffer
        buffer.select_range(buffer.get_iter_at_mark(buffer.get_insert()), buffer.get_iter_at_mark(buffer.get_insert()))
        root = self.widget.get_root()
        if root is not None:
            root.set_focus(None)
        return True

    _started = None                               # mark: the paragraph a tap on empty space just started

    def _drop_started(self) -> None:
        started, self._started = self._started, None
        if started is None or started[0].get_deleted():
            return
        mark, inserted = started
        buffer = self.page.buffer
        it = buffer.get_iter_at_mark(mark)
        buffer.delete_mark(mark)
        line = it.get_line()
        if not it.ends_line():
            return                                # written in: it stays
        self.page.places = [p for p in self.page.places if p[0].get_deleted()
                            or buffer.get_iter_at_mark(p[0]).get_line() != line]
        if inserted and buffer.get_line_count() > 1:
            other = it.copy()
            if it.is_end():
                other.backward_char()             # the last paragraph: the line break before it
            else:
                other.forward_char()              # its own line break
            buffer.begin_user_action()
            buffer.delete(other, it)
            buffer.end_user_action()
        self.relayout()
        self.on_changed()

    def _key(self, controller, keyval, _code, state) -> bool:
        Gdk = _gtk()[0]
        if keyval == Gdk.KEY_Escape and not self.over.has_selection and not self.read_only:
            # While a character is composed, Esc ends that and not the typing.
            return self.page.composition_takes(controller) or self.leave_text()
        control = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if control and keyval in (Gdk.KEY_z, Gdk.KEY_Z) and self.tools_shown():
            done = self.redo() if state & Gdk.ModifierType.SHIFT_MASK else self.undo()
            return done
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.tools_shown() and self.over.has_selection:
            return self.over.delete_selection()
        if (self.pen_mode and not self.drawing and not control
                and time.monotonic() - self._last_pen > PEN_AWAY_S):
            # Typing after the pen was put away: the tools step back.
            self.pen_mode = False
            self._target()
            self._tools(False)
        return False

    def busy(self) -> bool:
        """Ink is being written, or a finished stroke is not drawn yet: no moment for a save."""
        return self.over.busy or self.under.busy

    def _changed(self, *_args) -> None:
        self._places = self._places_with_new_strokes()
        if self.frame.layout != "scroll":
            self.frame.queue_resize()   # the sheet holds every stroke: it may have to grow
        self.on_changed()

    # ── anchors ──
    def _clear_marks(self) -> None:
        for mark in {id(m): m for m in self._marks.values() if m is not None}.values():
            if not mark.get_deleted():
                self.page.buffer.delete_mark(mark)
        self._marks.clear()
        self._mark_at.clear()

    def _bind(self, item_id: str, anchor) -> None:
        if not isinstance(anchor, dict):
            return
        kind = "on" if "on" in anchor else "after" if "after" in anchor else None
        if kind is None:
            return
        offset = int(anchor[kind][0])
        if offset < 0:
            self._marks[item_id] = None
            return
        buffer = self.page.buffer
        at = min(self.page.buffer_offset(offset), buffer.get_char_count())
        key = (kind, at)
        mark = self._mark_at.get(key)
        if mark is None or mark.get_deleted():
            mark = buffer.create_mark(None, buffer.get_iter_at_offset(at), False)
            self._mark_at[key] = mark
        self._marks[item_id] = mark

    def relayout(self, resize: bool = True) -> None:
        self._places = None
        self._page_serial += 1
        blocks = (tuple(self.blocks()), self.page.buffer.get_line_count()) if self.frame.layout != "scroll" else ()
        if resize and blocks != self._blocks_placed:      # (resize=False: from the frame's own allocation)
            self._blocks_placed = blocks
            self.place_blocks_now()
        self.under.refresh()
        if resize:
            self.frame.queue_resize()

    _blocks_placed: tuple = ()

    def place_blocks_now(self) -> None:
        """Moved, added or resized blocks take their places in the text before the next frame is drawn, not
        an idle or two later: a picture let go, nudged or dropped never shows a frame at its old left edge
        with its new top (the block's dy follows the place at once, its x only once the text is laid out)."""
        if self.frame.layout == "scroll" or self.block_layout is None:
            return
        self._place_blocks()
        flush = getattr(self.block_layout, "flush", None)
        if flush is not None:
            flush()

    def check_layout(self) -> None:
        """Called as the text draws: when its layout moved anchored words, the ink is placed again."""
        if self._places is None or not self.layer.items:
            return
        places = self._layout()
        if places != self._places:
            self._places = places
            self.under.refresh()
            self.frame.queue_resize()

    def _column(self) -> float:
        width = self.page.column_width() if hasattr(self.page, "column_width") else 0
        return float(width or self.view.get_width() or 1)

    def _origin(self, kind: str, mark):
        """(x, y, line bottom) of an anchor in canvas coordinates."""
        x, y, bottom = self._view_origin(kind, mark)
        ox, oy = self.frame.offset
        return x + ox, y + oy, bottom + oy

    def _view_origin(self, kind: str, mark):
        Gtk = _gtk()[2]
        view = self.view
        if mark is None or mark.get_deleted():
            x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, 0)
            return float(x), float(y), float(y)
        it = self.page.buffer.get_iter_at_mark(mark)
        dy = self._line_dy(it.get_line())
        if kind == "on":
            rect = view.get_iter_location(it)
            x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x, rect.y)
            line_y, line_h = view.get_line_yrange(it)
            _, bottom = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, line_y + line_h)
            return float(x), float(y) + dy, float(bottom) + dy
        line_y, line_h = view.get_line_yrange(it)  # the whole paragraph, every wrapped line
        x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, line_y + line_h)
        return float(x), float(y) + dy, float(y) + dy

    def _layout(self) -> dict:
        """Every stroke's frame position: groups (strokes sharing one anchor) placed together."""
        self.shift()                              # the view's reach into negative space settled first
        groups: dict[tuple, list] = {}
        for stroke in self.layer.strokes():
            anchor = stroke.anchor if isinstance(stroke.anchor, dict) else None
            if anchor is None:
                continue
            if "at" in anchor:
                groups.setdefault(("at", tuple(anchor["at"]), (0, 0)), []).append((stroke, None))
                continue
            kind = "on" if "on" in anchor else "after"
            mark = self._marks.get(stroke.id)
            d = tuple(anchor.get("d", (0, 0)))
            groups.setdefault((kind, id(mark), d), []).append((stroke, mark))
        column = self._column()
        layout = self.frame.layout
        offset_x, offset_y = self.frame.offset
        margins = getattr(self.block_layout, "margins", None)   # the view's own (a block may lend its own)
        left = float(margins[0] if margins else self.view.get_left_margin()) + offset_x
        pitch = self.frame.pitch()
        text_h = page_text_size(self.frame.size)[1]
        places: dict[str, tuple] = {}
        self.shrunk = []
        ax, ay = self.ink_origin()
        for (kind, at, d), members in groups.items():
            if kind == "at":
                fx, fy = float(at[0]) + ax, float(at[1]) + ay
                for stroke, _ in members:
                    places[stroke.id] = (fx, fy, 1.0)
                continue
            mark = members[0][1]
            ox, oy, bottom = self._origin(kind, mark)
            x0 = min(s.bounds()[0] for s, _ in members)
            y0 = min(s.bounds()[1] for s, _ in members)
            x1 = max(s.bounds()[2] for s, _ in members)
            dx, dy = float(d[0]), float(d[1])
            scale = 1.0
            if kind == "on":
                fx, fy = ox + dx, oy + dy
                if (fx + x1 > left + column or fx + x0 < left - 0.5) and layout != "canvas":
                    # No room beside the word on this column: under its line, still with it.
                    width = x1 - x0
                    scale = min(1.0, column / width) if width > 0 else 1.0
                    fx = max(left, min(ox, left + column - width * scale)) - x0 * scale
                    fy = bottom + 2 - y0 * scale
            else:
                if layout != "canvas":
                    # Pages and Scroll: never left of the column or above the paragraph it follows.
                    dx, dy = max(dx, -x0), max(dy, -y0)
                right = dx + x1
                if right > column and layout != "canvas":
                    width = x1 - x0
                    scale = min(1.0, column / width) if width > 0 else 1.0   # only a drawing wider than the column
                    dx = min(dx, column / scale - x1)          # in from the right edge first
                fx, fy = ox + dx * scale, oy + dy * scale
                if layout == "pages":
                    # Decided 4: a drawing that does not fit at the foot of a page starts the next one.
                    y1 = max(s.bounds()[3] for s, _ in members)
                    text_top = self.frame.text_top()
                    top, foot = fy + y0 * scale - text_top, fy + y1 * scale - text_top
                    page = int(top // pitch)
                    if foot - top <= text_h and foot > page * pitch + text_h + 0.5:
                        fy += (page + 1) * pitch - top
            for stroke, _ in members:
                places[stroke.id] = (fx, fy, scale)
            if kind == "after" and scale < 1.0:
                y1 = max(s.bounds()[3] for s, _ in members)
                box = (fx + x0 * scale, fy + y0 * scale, fx + x1 * scale, fy + y1 * scale)
                self.shrunk.append((box, [stroke.id for stroke, _ in members]))
        return places

    # ── a shrunk drawing opens full size ──
    def shrunk_at(self, x: float, y: float) -> list | None:
        """The stroke ids of the shrunk drawing under (x, y) in canvas coordinates, if any."""
        if self._places is None:
            self._places = self._layout()
        for (x0, y0, x1, y1), ids in self.shrunk:
            if x0 - 6 <= x <= x1 + 6 and y0 - 6 <= y <= y1 + 6:
                return ids
        return None

    def _tap_pressed(self, gesture, n_press, x, y) -> None:
        self._tapped = None
        if self.tools_shown() or n_press != 1:
            gesture.set_state(_gtk()[2].EventSequenceState.DENIED)
            return
        ids = self.shrunk_at(*self.frame.to_sheet(x, y))
        if ids is None:
            gesture.set_state(_gtk()[2].EventSequenceState.DENIED)
            return
        gesture.set_state(_gtk()[2].EventSequenceState.CLAIMED)
        self._tapped = ids

    def _tap_released(self, _gesture, _n_press, _x, _y) -> None:
        ids, self._tapped = self._tapped, None
        if ids:
            self.open_full_size(ids)

    def open_full_size(self, ids) -> Path | None:
        """Shows the drawing made of `ids` at full size in the window's lightbox (zoom and pan there)."""
        strokes = [self.layer.stroke(i) for i in ids if i in self.layer.items and i not in self.layer.erased]
        texture = self.over.texture(strokes, scale=2.0, paper="#1e2026" if self.dark else "#ffffff")
        if texture is None:
            return None
        from gi.repository import GLib
        folder = Path(GLib.get_user_cache_dir()) / "luma-notes" / "drawings"
        folder.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(("|".join(sorted(ids)) + repr(self.dark)).encode()).hexdigest()[:24]
        path = folder / f"{key}.png"
        texture.save_to_png(str(path))
        window = self.widget.get_root()
        if window is not None:
            from luma_appkit.lightbox import Lightbox, LightboxItem
            Lightbox.for_window(window).open([LightboxItem(path, "image/png", name="Drawing")],
                                             return_focus=self.view)
        return path

    def _place(self, stroke):
        if self._places is None:
            self._places = self._layout()
        return self._places.get(stroke.id, (0.0, 0.0, 1.0))

    def _places_with_new_strokes(self):
        """Canvas with all its ink free: strokes just drawn move nothing else, so their places join the ones
        worked out before (and the ink's box grows by theirs) instead of every stroke on the page being
        placed again after each one. The places stay the same dict, which tells the ink canvases that what
        they drew before is still in place (_placed). None: anything else changed; place everything again."""
        prev = self._places
        if prev is None or self.frame.layout != "canvas" or self._unfree_tries is not None:
            return None
        ids = self.layer.ids()
        n = len(prev)
        if len(ids) <= n or list(prev) != ids[:n]:
            return None
        ox, oy = self.ink_origin()
        new = []
        for item_id in ids[n:]:
            stroke = self.layer.stroke(item_id)
            at = stroke.anchor.get("at") if isinstance(stroke.anchor, dict) else None
            if at is None:
                return None
            new.append((item_id, stroke, (float(at[0]) + ox, float(at[1]) + oy, 1.0)))
        box = self._ink_box[1] if self._ink_box is not None and self._ink_box[0] is prev else False
        for item_id, stroke, place in new:
            prev[item_id] = place
            if box is not False:
                fx, fy, _scale = place
                x0, y0, x1, y1 = stroke.bounds()
                b = (fx + x0, fy + y0, fx + x1, fy + y1)
                box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]),
                                             max(box[3], b[3]))
        self._ink_box = (prev, box) if box is not False else None
        return prev

    def _placed(self):
        """The ink canvases' placement token: the same object while strokes already placed stay put."""
        if self._places is None:
            self._places = self._layout()
        return self._places

    def _anchor(self, stroke):
        """A finished stroke (canvas coordinates) -> stored in its frame, anchored to the text."""
        x0, y0, x1, y1 = stroke.bounds()
        now = time.monotonic() * 1000
        group = self._last_stroke
        anchor = None
        if group is not None and now - group[0] < GROUP_MS:
            gx0, gy0, gx1, gy1 = group[2]
            reach = 40.0
            if x0 < gx1 + reach and x1 > gx0 - reach and y0 < gy1 + reach and y1 > gy0 - reach:
                anchor = group[1]
        if anchor is None:
            anchor = self._new_anchor(stroke)
        kind = "on" if "on" in anchor else "after" if "after" in anchor else "at"
        mark = self._marks.get(anchor["_key"]) if "_key" in anchor else None
        if kind == "at":
            ax, ay = self.ink_origin()
            fx, fy = anchor["at"][0] + ax, anchor["at"][1] + ay
        else:
            ox, oy, _ = self._origin(kind, mark)
            dx, dy = anchor["d"]
            fx, fy = ox + dx, oy + dy
        stored = stroke.copy([(x - fx, y - fy, p, t, dt) for x, y, p, t, dt in stroke.points])
        stored.anchor = {"at": list(anchor["at"])} if kind == "at" else {kind: list(anchor[kind]), "d": [dx, dy]}
        self._marks[stored.id] = mark
        box = (x0, y0, x1, y1)
        if group is not None and anchor is group[1]:
            box = (min(x0, group[2][0]), min(y0, group[2][1]), max(x1, group[2][2]), max(y1, group[2][3]))
        self._last_stroke = (now, anchor, box)
        return stored

    def _new_anchor(self, stroke, free: bool = False) -> dict:
        Gtk = _gtk()[2]
        view, buffer = self.view, self.page.buffer
        ox, oy = self.frame.offset
        x0, y0, x1, y1 = stroke.bounds()
        if self.frame.layout == "canvas" and not free:   # Canvas ink stays where it is drawn
            ax, ay = self.ink_origin()
            return {"at": [round(x0 - ax, 2), round(y0 - ay, 2)], "d": [0, 0]}
        x0, y0, x1, y1 = x0 - ox, y0 - oy, x1 - ox, y1 - oy
        fx, fy = stroke.points[0][0] - ox, stroke.points[0][1] - oy
        hit = self._hit(fx, fy)
        moved = hit[1] if hit is not None else 0.0     # look up the words where the text lays them out
        y0, y1, fy = y0 - moved, y1 - moved, fy - moved
        bx0, by0 = view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x0), int(y0))
        bx1, by1 = view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x1), int(y1))
        bfx, bfy = view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(fx), int(fy))
        body = self.page.serialize(with_ink=False)[0]
        carriers = self.page._carriers()
        # Does the stroke touch a line of text (or the half-line margin beside it)? Display lines, top down.
        on_iter = None
        y = max(0, by0)
        while y <= by1 and on_iter is None:
            _ok, first = view.get_iter_at_location(0, y)
            if not view.starts_display_line(first):
                view.backward_display_line_start(first)
            rect = view.get_iter_location(first)
            last = first.copy()
            view.forward_display_line_end(last)
            text = buffer.get_text(first, last, False).replace("\u200b", "").replace("\ufffc", "").strip()
            half = rect.height / 2
            if (text and by1 >= rect.y and by0 <= rect.y + rect.height
                    and bx1 >= rect.x - half and bx0 <= view.get_iter_location(last).x + half):
                cy = min(max(bfy, rect.y), rect.y + rect.height - 1)
                _ok, on_iter = view.get_iter_at_location(bfx, cy)
            y = rect.y + rect.height if rect.y + rect.height > y else y + 4
        if on_iter is not None:
            kind, at = "on", on_iter.get_offset()
        else:
            if by0 <= 0:
                kind, at = "after", -1
            else:
                start, _top = view.get_line_at_y(by0 - 1)
                start.set_line_offset(0)
                first_top = view.get_line_yrange(buffer.get_start_iter())[0]
                kind, at = "after", (start.get_offset() if by0 - 1 >= first_top else -1)
                # Never after a picture's own paragraph: ink drawn on a picture belongs to the text before
                # it, so moving, sizing or turning the picture leaves the ink where it is.
                pictures = self._picture_lines()
                while at >= 0 and start.get_line() in pictures:
                    at = start.get_offset() if start.backward_line() else -1
        offset = -1 if at < 0 else self.page.body_index(at, carriers)
        mark = None
        if at >= 0:
            key = (kind, at)
            mark = self._mark_at.get(key)
            if mark is None or mark.get_deleted():
                mark = buffer.create_mark(None, buffer.get_iter_at_offset(at), False)
                self._mark_at[key] = mark
        vx, vy, _ = self._view_origin(kind, mark)
        key = f"new:{id(mark)}"
        self._marks[key] = mark
        return {kind: [offset, make_ctx(body, offset)], "d": [round(x0 - vx, 2), round(y0 + moved - vy, 2)],
                "_key": key}


    def _picture_lines(self) -> set:
        lines = {self.page.picture_line(p) for p in getattr(self.page, "pictures", ())}
        lines.discard(None)
        return lines

    _pinned_tries: int | None = None    # Scroll/Pages ink saved after a picture's paragraph (None: none is)
    _unpinning = False

    def _unpin_from_pictures(self) -> bool:
        """Scroll/Pages: ink saved by earlier builds after a picture's own paragraph is anchored again,
        where it is drawn now, to the text before the picture (as _new_anchor does for new ink), so a
        picture change never moves it. Waits until the text and the ink are drawn with the same places."""
        self._unpinning = False
        if self.frame.layout == "canvas" or self._pinned_tries is None:
            return False
        lines = self._picture_lines()
        buffer = self.page.buffer
        pinned = [s for s in self.layer.strokes() if isinstance(s.anchor, dict) and "after" in s.anchor
                  and (mark := self._marks.get(s.id)) is not None and not mark.get_deleted()
                  and buffer.get_iter_at_mark(mark).get_line() in lines]
        if not pinned:
            self._pinned_tries = None
            return False
        places = self._layout() if self.view.get_width() > 1 and not self._placing else None
        if places is None or places != self._places or any(places[s.id][2] != 1.0 for s in pinned):
            self._pinned_tries += 1
            if self._pinned_tries < 40:
                self._unpinning = True
                GLib = _gtk()[1]
                GLib.timeout_add(80, self._unpin_from_pictures, priority=GLib.PRIORITY_LOW)
            return False
        groups: dict[tuple, list] = {}
        for stroke in pinned:
            groups.setdefault(places[stroke.id][:2], []).append(stroke.id)
        for (fx, fy), ids in groups.items():
            anchor = self._new_anchor(_Spot(fx, fy), free=True)
            kind = "on" if "on" in anchor else "after"
            mark = self._marks.get(anchor.pop("_key", ""), None)
            for item_id in ids:
                self.layer.items[item_id]["anchor"] = {kind: list(anchor[kind]), "d": list(anchor["d"])}
                self.layer._strokes.pop(item_id, None)
                self.layer._shown.pop(item_id, None)
                self._marks[item_id] = mark
        self._pinned_tries = None
        self.relayout()
        self.on_changed()
        return False

    # ── layouts (Scroll, Pages, Canvas) ──
    @property
    def layout(self) -> str:
        return self.layer.layout if self.layer.layout in LAYOUTS else "scroll"

    def set_layout(self, layout: str) -> bool:
        """Show the note as Scroll, Pages or Canvas; the choice is saved with the ink and syncs. Canvas frees
        the ink where it shows; leaving Canvas anchors it to the text again."""
        if layout not in LAYOUTS:
            raise ValueError(layout)
        if layout == self.layout:
            return False
        if self.layout == "canvas":
            # Leaving Canvas re-anchors its free ink; undo brings the canvas back as it was.
            before = {i: json.loads(json.dumps(item.get("anchor"))) for i, item in self.layer.items.items()
                      if isinstance(item.get("anchor"), dict) and "at" in item["anchor"]}
            self._reanchor_free()
            self.over.history.record(lambda: self._back_to_canvas(before),
                                     lambda: self._switch(layout, reanchor=True))
            self._layout_step = self.over.history.undo_steps[-1] if self.over.history.undo_steps else None
        self._switch(layout)
        return True

    _layout_step = None

    def undo_layout(self) -> bool:
        """Undo the last Canvas -> Scroll/Pages switch, if nothing was undone or drawn since."""
        steps = self.over.history.undo_steps
        if self._layout_step is None or not steps or steps[-1] is not self._layout_step:
            return False
        self._layout_step = None
        return self.undo()

    def _switch(self, layout: str, reanchor: bool = False) -> None:
        if reanchor and self.layout == "canvas":
            self._reanchor_free()
        self.leave_text()
        self._hand_over_places(self.layout, layout)
        self.layer.set_view(layout=layout)
        if layout == "canvas":
            self._ink_back_on_the_board()
        self.frame.reset_room()
        self._apply_layout()
        self.relayout()
        self.on_changed()

    # Each layout keeps its own arrangement (Apple Notes / GoodNotes: reading the note another way never
    # rearranges it). The Canvas's block places stay in the text while Pages flows the note in reading
    # order; blocks placed on the pages take the text's places and the Canvas's wait in the ink layer.
    def places_owner(self) -> str:
        """The layout the text's placed blocks belong to ('' : none chosen yet)."""
        return self.layer.places_for or (self.layout if self.layout != "scroll" else "")

    def _keep_places(self) -> list:
        buffer = self.page.buffer
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        kept = []
        for line, x, y, w in self.page.place_blocks():
            it = buffer.get_iter_at_line(line)
            at = (it[1] if isinstance(it, tuple) else it).get_offset()
            kept.append([at, make_ctx(text, at), x, y, w])
        return kept

    def _put_places(self, kept) -> None:
        buffer = self.page.buffer
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        for mark, *_rest in self.page.places:
            if not mark.get_deleted():
                buffer.delete_mark(mark)
        self.page.places = []
        for at, ctx, x, y, w in kept:
            it = buffer.get_iter_at_offset(find_offset(text, int(at), str(ctx)))
            self.page.add_place(it.get_line(), float(x), float(y), float(w), claim=False)

    def _hand_over_places(self, old: str, new: str) -> None:
        if not hasattr(self.page, "place_blocks") or old == new:
            return
        layer = self.layer
        owner = self.places_owner() if old == self.layout else (layer.places_for or old)
        if old in ("canvas", "pages") and not layer.places_for:
            layer.places_for = owner = old
        if new not in ("canvas", "pages") or owner == new:
            return
        if new == "canvas":
            # Back to the board exactly as it was (the pages' own arrangement waits for Pages).
            if owner == "pages":
                layer.places_kept["pages"] = self._keep_places()
                if "canvas" in layer.places_kept:
                    self._put_places(layer.places_kept.pop("canvas"))
            layer.places_for = "canvas"
        elif "pages" in layer.places_kept:
            layer.places_kept["canvas"] = self._keep_places()
            self._put_places(layer.places_kept.pop("pages"))
            layer.places_for = "pages"
        # else: Pages flows the Canvas's blocks in reading order and leaves their places alone

    def claim_places(self) -> None:
        """A block is about to be placed on Pages while the text holds the Canvas's places: those wait in
        the ink layer and the pages start an arrangement of their own."""
        if self.frame.layout != "pages" or self.places_owner() != "canvas" or not hasattr(self.page, "places"):
            return
        live = [p for p in self.page.places if not p[0].get_deleted()]
        if live or "canvas" not in self.layer.places_kept:
            self.layer.places_kept["canvas"] = self._keep_places()
        for mark, *_rest in live:
            self.page.buffer.delete_mark(mark)
        self.page.places = []
        self.layer.places_for = "pages"

    def _ink_back_on_the_board(self) -> None:
        """Entering Canvas: ink that was on the board goes back exactly where it was."""
        for item_id, item in self.layer.items.items():
            spot = item.pop("canvas", None)
            if not isinstance(spot, list) or len(spot) != 2:
                continue
            anchor = item.get("anchor")
            if isinstance(anchor, dict) and "at" in anchor:
                continue
            item["anchor"] = {"at": [float(spot[0]), float(spot[1])]}
            self.layer._strokes.pop(item_id, None)
            self.layer._shown.pop(item_id, None)
            self._marks.pop(item_id, None)
        self._places = None

    def _back_to_canvas(self, anchors: dict) -> None:
        for item_id, anchor in anchors.items():
            if item_id in self.layer.items:
                self.layer.items[item_id]["anchor"] = json.loads(json.dumps(anchor))
                self.layer._strokes.pop(item_id, None)
                self._marks.pop(item_id, None)
        self._switch("canvas")

    def set_paper(self, paper: str | None = None, size: str | None = None, colour: str | None = None) -> None:
        """Lined, Grid, Dots or plain paper, A4 or Letter pages, the paper's colour ('' follows light and
        dark; or a custom '#rrggbb'); saved with the ink like the layout, so it syncs with the note."""
        colour = colour.lower() if colour else colour
        if ((paper in (None, self.layer.paper)) and (size in (None, self.layer.size))
                and colour in (None, self.layer.paper_colour)):
            return
        self.layer.set_view(paper=paper, size=size, paper_colour=colour)
        self._apply_layout()
        self.relayout()
        self.on_changed()

    # The note's icon and title: above the text in Scroll, on the first page or the canvas otherwise.
    head = None
    head_slot = None

    def set_head(self, head, slot) -> None:
        self.head, self.head_slot = head, slot
        self._place_head()

    def _place_head(self) -> None:
        head, slot, frame = self.head, self.head_slot, self.frame
        if head is None:
            return
        inside = self.layout == "pages"     # Canvas: the window's header names the note; nothing on the board
        head.set_visible(self.layout != "canvas")
        if inside and head.get_parent() is not frame:
            if head.get_parent() is not None:
                head.get_parent().remove(head)
            head.set_parent(frame)
            frame.head = head
        elif not inside and head.get_parent() is not slot:
            if head.get_parent() is frame:
                head.unparent()
            frame.head = None
            frame.head_h = 0.0
            slot.append(head)

    def set_zoom(self, zoom: float, at: tuple[float, float] | None = None,
                 hold: tuple[float, float] | None = None) -> float:
        """Zoom the Canvas. `at` (frame pixels, e.g. the pointer) stays where it is on screen; `hold` (sheet
        units less the offset) is put under `at` instead. Without either, the middle of the window stays."""
        low, high = self.zoom_range()
        zoom = min(high, max(low, float(zoom)))
        if abs(zoom - self.frame.zoom) > 1e-4:
            self._focus(at, hold)
            self.frame.zoom = zoom
            self.frame.queue_resize()
            self.on_zoom(zoom)
        return zoom

    def _focus(self, at, hold) -> None:
        frame = self.frame
        scroller = frame.get_ancestor(_gtk()[2].ScrolledWindow)
        if scroller is None:
            return
        adj = (scroller.get_hadjustment().get_value(), scroller.get_vadjustment().get_value())
        if at is None:   # the middle of what shows
            found = scroller.translate_coordinates(frame, scroller.get_width() / 2, scroller.get_height() / 2)
            at = (found[1], found[2]) if len(found) == 3 else found
        if hold is None:
            sx, sy = frame.to_sheet(*at)
            hold = (sx - frame.offset[0], sy - frame.offset[1])
        found = frame.translate_coordinates(scroller, *at)
        frame.focus = (hold, (found[1], found[2]) if len(found) == 3 else found)

    def sheet_point(self, x: float, y: float) -> tuple[float, float]:
        """Frame pixels -> sheet units less the offset (stable while the Canvas grows or zooms)."""
        sx, sy = self.frame.to_sheet(x, y)
        return sx - self.frame.offset[0], sy - self.frame.offset[1]

    on_zoom: Callable[[float], None] = staticmethod(lambda _zoom: None)

    def _apply_layout(self) -> None:
        frame = self.frame
        frame.layout, frame.size = self.layout, self.layer.size if self.layer.size in PAPER_SIZES else "a4"
        frame.paper = self.layer.paper if self.layer.paper in ("plain", "lines", "grid", "dots") else "plain"
        self._tone()
        self._place_head()
        if frame.layout != "canvas":
            frame.offset = (PAGE_MARGIN, PAGE_MARGIN) if frame.layout == "pages" else (0.0, 0.0)
            if frame.zoom < 1.0:
                frame.zoom = 1.0                    # Scroll and Pages never sit below fit width
        if frame.layout != "pages":
            self._unpaginate()
        if frame.layout == "canvas":
            self._unfree_tries = 0
        self._page_serial += 1
        frame.queue_resize()
        self.on_layout(frame.layout)

    def _reanchor_free(self) -> None:
        groups: dict[tuple, list] = {}
        for item_id, item in self.layer.items.items():
            anchor = item.get("anchor")
            if isinstance(anchor, dict) and isinstance(anchor.get("at"), list):
                groups.setdefault(tuple(anchor["at"]), []).append(item_id)
        ox, oy = self.ink_origin()
        for (x, y), ids in groups.items():
            spot = _Spot(x + ox, y + oy)
            anchor = self._new_anchor(spot, free=True)
            kind = "on" if "on" in anchor else "after"
            mark = self._marks.get(anchor.pop("_key", ""), None)
            dx, dy = anchor["d"]
            for item_id in ids:
                self.layer.items[item_id]["canvas"] = [x, y]      # where it goes back to on the Canvas
                self.layer.items[item_id]["anchor"] = {kind: list(anchor[kind]), "d": [max(0.0, dx), dy]}
                self.layer._strokes.pop(item_id, None)
                self._marks[item_id] = mark

    def ink_box(self):
        """The box of every placed stroke in canvas coordinates, or None. Worked out once per placing
        (layout asks for it several times per pass)."""
        if self._places is None:
            self._places = self._layout()
        if self._ink_box is not None and self._ink_box[0] is self._places:
            return self._ink_box[1]
        places = self._places
        box = None
        for stroke in self.layer.strokes():
            place = self._place(stroke)
            if place is None:
                continue
            fx, fy, scale = place
            x0, y0, x1, y1 = stroke.bounds()
            b = (fx + x0 * scale, fy + y0 * scale, fx + x1 * scale, fy + y1 * scale)
            box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
        if places is self._places:
            self._ink_box = (places, box)
        return box

    def page_numbers(self, snapshot, x: float, width: float, height: float, pitch: float,
                     scale: float | None = None) -> None:
        if self.frame.pages < 2:
            return
        from gi.repository import Gdk, Graphene
        colour = Gdk.RGBA()
        colour.parse("rgba(255,255,255,0.45)" if self.dark else "rgba(0,0,0,0.45)")
        for k in range(self.frame.pages):
            layout = self.view.create_pango_layout(f"{k + 1} of {self.frame.pages}")
            from gi.repository import Pango
            font = Pango.FontDescription.from_string("Figtree 9")
            layout.set_font_description(font)
            w, h = layout.get_pixel_size()
            snapshot.save()
            snapshot.translate(Graphene.Point().init(x + (width - w) / 2, k * pitch + height - 36 * (self.frame.scale if scale is None else scale) - h / 2))
            snapshot.append_layout(layout, colour)
            snapshot.restore()

    # Pages: a paragraph that would cross the foot of a page starts the next one. The break is extra
    # space above it in the editor's transient block layout (LumaUI DocumentBlockLayout); never saved.
    def after_allocate(self) -> None:
        if self.frame.layout != "scroll" and not self._placing:
            self._placing = True
            _gtk()[1].idle_add(self._place_blocks)
        if self.frame.layout == "canvas" and self._unfree_tries is not None and not self._freeing:
            self._freeing = True
            GLib = _gtk()[1]
            GLib.timeout_add(80, self._free_canvas_ink, priority=GLib.PRIORITY_LOW)
        if self.frame.layout != "canvas" and self._pinned_tries is not None and not self._unpinning:
            self._unpinning = True
            GLib = _gtk()[1]
            GLib.timeout_add(80, self._unpin_from_pictures, priority=GLib.PRIORITY_LOW)
        if self.frame.layout == "pages" and self._paginated != self._page_serial and not self._paginating:
            self._paginating = True
            _gtk()[1].idle_add(self._paginate, priority=_gtk()[1].PRIORITY_LOW)

    _unfree_tries: int | None = None    # Canvas ink may still be anchored to the text (None: none is)
    _freeing = False

    def _free_canvas_ink(self) -> bool:
        """Canvas: ink still anchored to the text becomes free ink exactly where it is drawn now (sheet
        units), so typing or tapping in a new paragraph never moves it. Waits until the text, its blocks
        and the ink have been drawn with the same places; idempotent (free ink is left alone)."""
        self._freeing = False
        if self.frame.layout != "canvas" or self._unfree_tries is None:
            return False
        bound = [s for s in self.layer.strokes() if isinstance(s.anchor, dict) and "at" not in s.anchor]
        if not bound:
            self._unfree_tries = None
            return False
        places = self._layout() if self.view.get_width() > 1 and not self._placing else None
        if places is None or places != self._places or any(places[s.id][2] != 1.0 for s in bound):
            self._unfree_tries += 1
            if self._unfree_tries < 40:   # not drawn like this yet: look again after the next frame
                self._freeing = True
                GLib = _gtk()[1]
                GLib.timeout_add(80, self._free_canvas_ink, priority=GLib.PRIORITY_LOW)
            return False
        ox, oy = self.ink_origin()
        for stroke in bound:
            fx, fy, _scale = places[stroke.id]
            self.layer.items[stroke.id]["anchor"] = {"at": [round(fx - ox, 2), round(fy - oy, 2)]}
            self.layer._strokes.pop(stroke.id, None)
            self.layer._shown.pop(stroke.id, None)
            self._marks.pop(stroke.id, None)
        self._unfree_tries = None
        self.relayout()
        self.on_changed()
        return False

    def _paginate(self) -> bool:
        self._paginating = False
        if self.frame.layout != "pages" or self.block_layout is None:
            return False
        self._paginated = self._page_serial
        buffer, view = self.page.buffer, self.view
        have = self.block_layout.breaks
        lines, before = [], 0
        blocks = self.blocks()
        for n in range(blocks[0][0] if blocks else buffer.get_line_count()):
            it = buffer.get_iter_at_line(n)
            it = it[1] if isinstance(it, tuple) else it
            y, h = view.get_line_yrange(it)
            push = have.get(n, 0)
            lines.append((n, y - before + self.frame.head_h, h - push))
            before += push
        text_h = page_text_size(self.frame.size)[1]
        breaks = paginate(lines, text_h, self.frame.pitch())
        # A placed block stays where it was put; its later paragraphs that would cross a page's foot move
        # to the top of the next page, like the lead text's (where it shows: laid out + dy).
        firsts = {b[0] for b in blocks}
        for first, last, *_rest, dy in self.block_boxes():
            if first not in firsts:
                continue
            lines, before = [], 0
            for n in range(first + 1, last + 1):
                it = buffer.get_iter_at_line(n)
                it = it[1] if isinstance(it, tuple) else it
                y, h = view.get_line_yrange(it)
                push = have.get(n, 0)
                lines.append((n, y - before + dy + self.frame.head_h, h - push))
                before += push
            breaks.update(paginate(lines, text_h, self.frame.pitch()))
        self.block_layout.set_breaks(breaks)
        return False

    def _unpaginate(self) -> None:
        if self.block_layout is not None:
            self.block_layout.set_breaks({})
            if self.frame.layout == "scroll":
                self.block_layout.set_places({})   # Scroll shows the blocks in reading order

    # Placed text blocks (Pages, Canvas): one text view lays the blocks out one after another; every line
    # of a block gets its margins, its first line the space that brings it down to its row. A block whose
    # row is above where the text puts it (beside an earlier block) is drawn moved up by `dy` instead.
    _placing = False
    EDGE = 12.0                                   # how near a block's side a press takes the side

    def blocks(self) -> list:
        """The placed blocks the current layout shows: Canvas its own; Pages the ones placed on the pages
        (a note last arranged on a Canvas flows on its pages, in reading order); Scroll none."""
        if self.frame.layout == "scroll" or not hasattr(self.page, "place_blocks"):
            return []
        if self.frame.layout == "pages" and self.places_owner() == "canvas":
            return []
        return self.page.place_blocks()

    _shift_seen = (0, 0)

    def shift(self) -> tuple[int, int]:
        """Canvas: how far the text view reaches left of and above the note's (0, 0) so that blocks put in
        negative space (a picture dragged up and left past the text) are drawn where they were put: the view
        lays every block out (dx, dy) further in. Blocks keep their note positions (x, y < 0 allowed)."""
        found = (0, 0)
        if self.frame.layout == "canvas":
            blocks = self.blocks()
            if blocks:
                found = (max(0, math.ceil(-min(b[1] for b in blocks))), max(0, math.ceil(-min(b[2] for b in blocks))))
        was = self._shift_seen
        if found != was:
            self._shift_seen = found
            self._places = None
            self.frame.shifted(found[0] - was[0], found[1] - was[1])
        return found

    def ink_origin(self) -> tuple[float, float]:
        """Where the note's (0, 0) sits on the sheet: free (Canvas) ink is stored from it."""
        sx, sy = self.shift()
        return self.frame.offset[0] + sx, self.frame.offset[1] + sy

    def _lead_right(self, column: float) -> float:
        """Canvas: the text before the first block keeps the first column's width as blocks widen the sheet."""
        return max(0.0, column - self.shift()[0] - CANVAS_COLUMN) if self.frame.layout == "canvas" else 0.0

    def _block_x(self, x: float, column: float) -> float:
        """Where a block's text starts across. Pages: inside the page's text column. Canvas: where it was
        put, always (the sheet grows to hold it; a column not yet grown pulled a block just dropped or
        moved right to its old right edge for a frame or two; one in negative space: the view reaches out
        to it, see shift)."""
        if self.frame.layout == "canvas":
            return x + self.shift()[0]
        return max(0.0, min(x, column - 40))

    def _place_blocks(self) -> bool:
        self._placing = False
        layout = self.block_layout
        if self.frame.layout == "scroll" or layout is None:
            return False
        blocks = self.blocks()
        column = self._column()
        buffer, view = self.page.buffer, self.view
        have = layout.places
        wanted, cum_old, cum_new = {}, 0, 0
        lead = int(self._lead_right(column))
        sx, sy = self.shift()
        k = -1
        for n in range(buffer.get_line_count()):
            while k + 1 < len(blocks) and blocks[k + 1][0] <= n:
                k += 1
            cum_old += have.get(n, (0, 0, 0))[2]
            if k < 0:
                if not (lead or sx or sy):
                    continue
                first, x, y, right = 0, float(sx), 0.0, lead     # the lead text sits at the note's (0, 0)
            else:
                first, x, y, w = blocks[k]
                x = self._block_x(x, column)
                right = max(0.0, column - x - w)
            y += sy
            above = 0
            if n == first:
                it = buffer.get_iter_at_line(n)
                top = view.get_iter_location(it[1] if isinstance(it, tuple) else it).y   # the glyphs' top
                natural = top - cum_old + cum_new
                above = max(0, int(round(y - natural)))
                cum_new += above
            wanted[n] = (int(x), int(right), above)
        layout.set_places(wanted)
        return False

    def block_boxes(self) -> list:
        """Where the text is drawn, in the view's units: [(first line, last line, x0, x1, band top, top,
        bottom, dy)] for the text before the first block (if any) and each placed block. `band top`..next
        band top is the block's share of the laid-out text, drawn `dy` lower (dy <= 0 beside an earlier
        block); `top`..`bottom` is its text as laid out (add dy for where it shows)."""
        if self.frame.layout == "scroll" or not hasattr(self.page, "place_blocks"):
            return []
        Gtk = _gtk()[2]
        buffer, view = self.page.buffer, self.view
        count = buffer.get_line_count()
        column = self._column()
        blocks = self.blocks()
        sx, sy = self.shift()
        lead = float(sy) if sx or sy else None
        starts = ([(0, float(sx), lead, column - sx - self._lead_right(column))]
                  if not blocks or blocks[0][0] > 0 else [])
        starts += [(line, self._block_x(x, column), y + sy, w) for line, x, y, w in blocks]
        boxes = []
        for k, (first, x, y, w) in enumerate(starts):
            last = (starts[k + 1][0] - 1) if k + 1 < len(starts) else count - 1
            first_it = buffer.get_iter_at_line(first)
            first_it = first_it[1] if isinstance(first_it, tuple) else first_it
            last_it = buffer.get_iter_at_line(last)
            last_it = last_it[1] if isinstance(last_it, tuple) else last_it
            band = view.get_line_yrange(first_it)[0]
            top = view.get_iter_location(first_it).y
            y1, h1 = view.get_line_yrange(last_it)
            band = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, band)[1]
            top = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, top)[1]
            bottom = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, y1 + h1)[1]
            dy = 0.0 if y is None else float(y) - top
            if abs(dy) < 1:
                dy = 0.0
            boxes.append((first, last, x, min(column, x + w), float(band), float(top), float(bottom), dy))
        return boxes

    def _hit(self, x: float, y: float, boxes=None):
        """The text block drawn at (x, y) in the view's units: (box index, dy) or None for empty space."""
        boxes = self.block_boxes() if boxes is None else boxes
        for k in range(len(boxes) - 1, -1, -1):
            _f, _l, x0, x1, _band, top, bottom, dy = boxes[k]
            if x0 <= x <= x1 and top + dy - 2 <= y <= bottom + dy:
                return k, dy
        return None

    def _line_dy(self, line: int) -> float:
        for first, last, *_rest, dy in self.block_boxes():
            if first <= line <= last:
                return dy
        return 0.0

    def block_edge(self, x: float, y: float):
        """The placed block with a side at (x, y) in the view's units: (index, "left"|"right", x, y, w)."""
        blocks = self.blocks()
        boxes = [box for box in self.block_boxes() if box[0] in {b[0] for b in blocks}]
        for k in range(len(boxes) - 1, -1, -1):
            _f, _l, x0, x1, _band, top, bottom, dy = boxes[k]
            if not top + dy - 4 <= y <= bottom + dy + 4:
                continue
            _line, bx, by, bw = blocks[k]
            if abs(x - x0) <= self.EDGE:
                return k, "left", bx, by, bw
            if abs(x - x1) <= self.EDGE:
                return k, "right", bx, by, bw
        return None

    def block_at_edge(self, x: float, y: float):
        """The placed block whose left edge is at (x, y) in the view's units: (index, x, y, w) or None."""
        found = self.block_edge(x, y)
        return (found[0], *found[2:]) if found is not None and found[1] == "left" else None

    def move_block(self, index: int, x: float, y: float, grid: bool = True, carry_ink: bool = True) -> None:
        """Put block `index` at (x, y), snapped to the grid (`grid`; a picture goes where it is put, its
        own snap guides decided it). Canvas ink drawn on a text block goes with it (the strokes on it when
        the drag began); a picture's block (`carry_ink` False) never takes ink along: a picture and a drawing
        are separate things (Apple Notes, GoodNotes, Freeform)."""
        line, bx, by, w = self.blocks()[index]
        row = self._body_line()
        if grid:
            nx, ny = round(x / GRID_X) * GRID_X, round(y / row) * row
        else:
            nx, ny = round(x, 1), round(y, 1)
        if self.frame.layout != "canvas":   # a page has edges; the Canvas has none (it grows left and up)
            nx, ny = max(0.0, nx), max(0.0, ny)
        carry = self._carry if self._carry is not None and self._carry[0] == line else None
        if not carry_ink:
            carry = (line, [])
        elif carry is None:
            carry = (line, self._ink_on_block(index))
            if self._edge is not None:
                self._carry = carry
        self.page.add_place(line, nx, ny, w)
        if (nx, ny) != (bx, by):
            for item_id in carry[1]:
                anchor = self.layer.items[item_id]["anchor"]
                anchor["at"] = [round(anchor["at"][0] + nx - bx, 2), round(anchor["at"][1] + ny - by, 2)]
                self.layer._strokes.pop(item_id, None)
                self.layer._shown.pop(item_id, None)
        self.relayout()

    _carry: tuple | None = None   # (block line, stroke ids) carried along while a block drag lasts

    def _ink_on_block(self, index: int) -> list:
        """Canvas: the free strokes at least half on block `index` as it shows."""
        if self.frame.layout != "canvas":
            return []
        boxes = [box for box in self.block_boxes() if box[0] in {b[0] for b in self.blocks()}]
        if index >= len(boxes):
            return []
        _f, _l, x0, x1, _band, top, bottom, dy = boxes[index]
        top, bottom = top + dy, bottom + dy
        ox, oy = self.frame.offset
        found = []
        for stroke in self.layer.strokes():
            if not isinstance(stroke.anchor, dict) or "at" not in stroke.anchor:
                continue
            fx, fy, scale = self._place(stroke)
            sx0, sy0, sx1, sy1 = stroke.bounds()
            sx0, sx1 = fx - ox + sx0 * scale, fx - ox + sx1 * scale
            sy0, sy1 = fy - oy + sy0 * scale, fy - oy + sy1 * scale
            area = max(1.0, (sx1 - sx0) * (sy1 - sy0))
            inside = max(0.0, min(sx1, x1) - max(sx0, x0)) * max(0.0, min(sy1, bottom) - max(sy0, top))
            if (sx1 - sx0) * (sy1 - sy0) < 1:   # a dot or a straight line: its middle
                cx, cy = (sx0 + sx1) / 2, (sy0 + sy1) / 2
                inside = area if x0 <= cx <= x1 and top <= cy <= bottom else 0.0
            if inside >= area / 2:
                found.append(stroke.id)
        return found

    def size_block(self, index: int, w: float) -> None:
        """Make block `index` `w` wide (8 pt steps, at least 120; on a page, no wider than its text)."""
        line, x, y, _w = self.blocks()[index]
        w = max(120.0, round(w / GRID_X) * GRID_X)
        if self.frame.layout == "pages":
            w = min(w, max(120.0, page_text_size(self.frame.size)[0] - x))
        self.page.add_place(line, x, y, w)
        self.relayout()

    def _view_point(self, x: float, y: float) -> tuple[float, float]:
        sx, sy = self.frame.to_sheet(x, y)
        return sx - self.frame.offset[0], sy - self.frame.offset[1]

    def _edge_begin(self, gesture, x, y) -> None:
        Gtk = _gtk()[2]
        self._edge, self._carry = None, None
        vx, vy = self._view_point(x, y)
        device = gesture.get_device() if hasattr(gesture, "get_device") else None
        pen = by_pen(gesture.get_current_event()) if hasattr(gesture, "get_current_event") else False
        touch = device is not None and device.get_source() == _gtk()[0].InputSource.TOUCHSCREEN
        if not touch and self.fold_details():
            # The tools' details were open: this press (pen or mouse) only folds them; it never draws.
            self._edge = ("folded", None)
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            return
        if (self.tools_shown() and not pen and not touch and gesture.get_current_button() == 1
                and not self.over.has_selection
                and (self._typing_spot(x, y) is not None or self._picture_spot(x, y) is not None)):
            # The pen tools show and the mouse presses on the text or a picture: a click is typing again
            # (the tools fold, the caret goes there) or chooses the picture, as a finger tap does; in the
            # Draw mode a drag still draws.
            self._edge = ("fold", [x, y, False])
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            return
        hit = None
        if not pen and not self.read_only and not self.tools_shown() and gesture.get_current_button() in (0, 1):
            hit = self.pictures.hit(vx, vy, touch=touch)      # the pen never picks a picture: it writes
        if self.pictures.crop is not None:
            if hit is None or hit[1] == "crop-out":
                self.pictures.crop_apply()                   # a press outside the crop keeps it (Photos)
                self.page.on_chosen()
                hit = None
        if hit is None and getattr(self.page, "chosen", None) is not None:
            self.page.choose_picture(None)          # a press anywhere else lets go of the chosen picture
        if hit is not None:
            # A picture (any layout): press chooses it, a drag moves it, its corners scale it, its top
            # handle turns it (notes_picture_edit).
            self.pictures.begin(hit[0], hit[1], vx, vy)
            self._edge = ("picture", hit)
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.frame.hold_extent = True
            return
        if self.frame.layout == "scroll" or self.tools_shown() or gesture.get_current_button() not in (0, 1):
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        found = self.block_edge(vx, vy) if not self.read_only else None
        if found is not None:
            self._edge = ("edge", found)
        else:
            boxes = self.block_boxes()
            hit = self._hit(vx, vy, boxes)
            right = float("inf") if self.frame.layout == "canvas" else self._column() + GRID_X * 4
            if hit is None and not self.read_only and -GRID_X * 4 <= vx <= right and vy >= 0:
                # Typing: a tap on empty space ends it (caret and keyboard go away); otherwise it starts a block.
                self._edge = ("leave" if self.view.has_focus() else "tap", (vx, vy))
            elif hit is not None and hit[1]:
                # Drawn beside an earlier block: the text view would find other words under the press.
                it = self._iter_at(vx, vy - hit[1])
                self.page.buffer.place_cursor(it)
                self.view.grab_focus()
                self._edge = ("select", (hit[1], self.page.buffer.create_mark(None, it, True)))
        gesture.set_state(Gtk.EventSequenceState.CLAIMED if self._edge else Gtk.EventSequenceState.DENIED)
        self.frame.hold_extent = self._edge is not None and self._edge[0] in ("edge", "picture")

    def _iter_at(self, x: float, y: float):
        Gtk = _gtk()[2]
        bx, by = self.view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        found = self.view.get_iter_at_location(bx, by)
        return found[1] if isinstance(found, tuple) else found

    def _edge_update(self, gesture, dx, dy) -> None:
        if self._edge is None:
            return
        kind, what = self._edge
        if kind == "edge":
            k, side, x, y, w = what
            if side == "left":
                self.move_block(k, x + dx / self.frame.scale, y + dy / self.frame.scale)
            else:
                self.size_block(k, w + dx / self.frame.scale)
        elif kind == "picture":
            ok, sx, sy = gesture.get_start_point()
            state = gesture.get_current_event_state() if hasattr(gesture, "get_current_event_state") else None
            alt = bool(state & _gtk()[0].ModifierType.ALT_MASK) if state is not None else False
            self.pictures.update(*self._view_point(sx + dx, sy + dy), alt=alt)
        elif kind == "fold":
            if self.drawing and (what[2] or math.hypot(dx, dy) >= CLICK_SLOP):
                if not what[2]:
                    what[2] = True
                    self.over.begin(*self.frame.to_sheet(what[0], what[1]), None)
                self.over.extend(*self.frame.to_sheet(what[0] + dx, what[1] + dy), None)
        elif kind == "select":
            moved, mark = what
            ok, sx, sy = gesture.get_start_point()
            vx, vy = self._view_point(sx + dx, sy + dy)
            buffer = self.page.buffer
            buffer.select_range(self._iter_at(vx, vy - moved), buffer.get_iter_at_mark(mark))

    def _edge_end(self, _gesture, dx, dy) -> None:
        if self.frame.hold_extent:
            self.frame.hold_extent = False
            self.frame.queue_resize()
        edge, self._edge = self._edge, None
        self._carry = None
        if edge is None:
            return
        kind, what = edge
        if kind == "folded":
            return
        if kind == "fold":
            if what[2]:
                self.over.end()
            elif math.hypot(dx, dy) < CLICK_SLOP:
                self.click_to_type(what[0], what[1])
            return
        if kind == "picture":
            self.pictures.end()                      # chosen at the press (a moved one: its new self)
        elif kind == "edge":
            self.on_changed()
        elif kind == "select":
            self.page.buffer.delete_mark(what[1])
        elif kind == "leave" and abs(dx) < 6 and abs(dy) < 6:
            self.leave_text()
        elif kind == "tap" and abs(dx) < 6 and abs(dy) < 6:
            self.type_at(*what)

    def _edge_hover(self, _motion, x, y) -> None:
        """A handle on the side of the block under the pointer: move on the left, width on the right."""
        found = picture = None
        device = _motion.get_current_event_device() if _motion is not None else None
        if device is not None and device.get_source() == _gtk()[0].InputSource.TOUCHSCREEN:
            return                                 # a finger does not hover: nothing to work out per move
        if self.read_only:
            x = -1e9
        if self.frame.layout != "scroll" and not self.tools_shown() and x > -1e8:
            vx, vy = self._view_point(x, y)
            picture = self.pictures.hit(vx, vy)
            found = self.block_edge(vx, vy) if picture is None else None
        elif self.frame.layout == "scroll" and not self.tools_shown() and x > -1e8:
            picture = self.pictures.hit(*self._view_point(x, y))
        handle = (found[0], found[1]) if found is not None else None
        cursor = None if handle is None else ("grab" if handle[1] == "left" else "ew-resize")
        if picture is not None:
            # A picture: drag it anywhere; its corners scale it, its top handle turns it.
            cursor = self.pictures.cursor(picture[1])
        if handle != self.frame.handle or cursor != getattr(self.frame, "cursor_name", None):
            self.frame.handle, self.frame.cursor_name = handle, cursor
            self.frame.set_cursor_from_name(cursor)
            self.frame.queue_draw()

    # Pictures and recordings on Pages/Canvas live in placed blocks: older apps show them in reading order.
    CORNER = 24.0                                 # a chosen picture's resize corner, in sheet units

    def _block_of_line(self, line: int):
        """(index, first line, x, y, w) of the placed block holding `line`, or None (the lead text)."""
        found = None
        for k, (first, x, y, w) in enumerate(self.blocks()):
            if first <= line:
                found = (k, first, x, y, w)
        return found

    def picture_room(self, picture, most: bool = False) -> float | None:
        """How wide a picture in a placed block may be shown (`most`: may become, the block growing with
        it); None in Scroll and in the lead text (the text column decides)."""
        if self.frame.layout == "scroll":
            return None
        line = self.page.picture_line(picture)
        block = self._block_of_line(line) if line is not None else None
        if block is None:
            return None
        _k, _first, x, _y, w = block
        if not most:
            return w
        return max(120.0, page_text_size(self.frame.size)[0] - x) if self.frame.layout == "pages" else 4000.0

    def picture_resized(self, picture) -> None:
        """A picture resized in a placed block: the block widens (or narrows) to hold it."""
        line = self.page.picture_line(picture) if self.frame.layout != "scroll" else None
        block = self._block_of_line(line) if line is not None else None
        if block is None or not picture.width:
            return
        _k, first, x, y, w = block
        wanted = max(120.0, float(picture.width))
        if first == line or wanted > w:
            self.page.add_place(first, x, y, wanted)
            self.relayout()

    def _picture_at(self, x: float, y: float):
        """The picture drawn at (x, y) in the view's units, the top one first: (picture, (x, y, w, h) of its
        box, (x, y) in the picture's own unturned units)."""
        for picture in reversed(self.page.stacked_pictures()):
            line = self.page.picture_line(picture)
            ok, bounds = picture.compute_bounds(self.view)
            if line is None or not ok:
                continue
            px, py = bounds.get_x(), bounds.get_y() + self._line_dy(line)
            pw, ph = bounds.get_width(), bounds.get_height()
            lx, ly = _unturn(x - px - pw / 2, y - py - ph / 2, picture.rotation)
            lx, ly = lx + pw / 2, ly + ph / 2
            if 0 <= lx <= pw and 0 <= ly <= ph:
                return picture, (px, py, pw, ph), (lx, ly)
        return None

    def _picture_zone(self, found) -> str:
        """What a press on a picture does: "rotate" (its top handle, while chosen), "size" (its corner)
        or "move"."""
        picture, (_px, _py, pw, ph), (lx, ly) = found
        if picture.rotate_handle.get_visible() and abs(lx - pw / 2) <= 20 and ly <= 44:
            return "rotate"
        return "size" if lx >= pw - self.CORNER and ly >= ph - self.CORNER else "move"

    def paint_pictures(self, snapshot, front: bool) -> None:
        if not getattr(self.page, "pictures", None):
            return
        boxes = self.block_boxes()

        def dy(picture):
            line = self.page.picture_line(picture)
            for first, last, *_rest, shift in boxes:
                if line is not None and first <= line <= last:
                    return shift
            return 0.0
        self.page.paint_pictures(snapshot, self.frame, front, dy)

    def _own_block(self, picture):
        """The placed block that starts with `picture` (or a recording's anchor): (index, x, y). One in
        running text is picked out of it where it is drawn; the text after it stays where it is (its own
        block)."""
        Gtk = _gtk()[2]
        buffer, view = self.page.buffer, self.view
        line = self._item_line(picture)
        if line is None:
            return None
        for k, (first, x, y, _w) in enumerate(self.blocks()):
            if first == line:
                return k, x, y
        box = next((b for b in self.block_boxes() if b[0] <= line <= b[1]), None)
        if box is None:
            return None
        _f, last, x0, x1, _band, _top, _bottom, dy = box

        def top(n: int) -> float:
            it = buffer.get_iter_at_line(n)
            it = it[1] if isinstance(it, tuple) else it
            return view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, view.get_iter_location(it).y)[1] + dy

        blank = buffer.get_iter_at_line(line + 1) if line + 1 <= last else None
        blank = blank[1] if isinstance(blank, tuple) else blank
        after = line + 2 if blank is not None and blank.ends_line() else line + 1
        # The picture's paragraph and the blank one after it (insert_picture) go; what follows stays put.
        sx, sy = self.shift()
        if after <= last and after < buffer.get_line_count():
            self.page.add_place(after, x0 - sx, top(after) - sy, x1 - x0)
        bounds = self._item_bounds(picture)
        self.page.add_place(line, x0 - sx, top(line) - sy, max(120.0, bounds[2] if bounds else x1 - x0))
        self.relayout()
        for k, (first, x, y, _w) in enumerate(self.blocks()):
            if first == line:
                return k, x, y
        return None

    # Pictures and recordings as InkCanvas pickables (not registered: the lasso takes handwriting only).
    def _items(self) -> list:
        """Pictures and recordings in the note (NotePicture, or a recording's TextChildAnchor)."""
        return list(self.page.pictures) + [anchor for anchor, meta in getattr(self.page, "files", ())
                                           if meta.get("kind") == "recording"]

    def _item_line(self, item):
        if hasattr(item, "anchor"):
            return self.page.picture_line(item)
        found = self.page._anchor_iter(item)
        return found.get_line() if found is not None else None

    def _item_bounds(self, item):
        """(x, y, w, h) as laid out in the view (add the line's dy for where it shows)."""
        widgets = [item] if hasattr(item, "anchor") else list(item.get_widgets())
        for widget in widgets:
            ok, b = widget.compute_bounds(self.view)
            if ok and b.get_width() > 0:
                return b.get_x(), b.get_y(), b.get_width(), b.get_height()
        return None

    def pick_boxes(self) -> dict:
        if self.frame.layout == "scroll":
            return {}                             # Scroll: they are in the text
        ox, oy = self.frame.offset
        boxes = {}
        for item in self._items():
            line, b = self._item_line(item), self._item_bounds(item)
            if line is None or b is None:
                continue
            x, y, w, h = b
            y += self._line_dy(line)
            boxes[item] = (x + ox, y + oy, x + w + ox, y + h + oy)
        return boxes

    def pick_carried(self, items) -> list:
        """Ink anchored to the lines of these items' blocks moves with the blocks."""
        lines = set()
        for item in items:
            line = self._item_line(item)
            block = self._block_of_line(line) if line is not None else None
            if line is not None:
                lines.update((line, line + 1) if block is None or block[1] != line else
                             range(line, self._block_end(block[0])))
        carried = []
        for stroke_id, mark in self._marks.items():
            if mark is not None and not mark.get_deleted() and \
                    self.page.buffer.get_iter_at_mark(mark).get_line() in lines:
                carried.append(stroke_id)
        return carried

    def _block_end(self, index: int) -> int:
        blocks = self.blocks()
        return blocks[index + 1][0] if index + 1 < len(blocks) else self.page.buffer.get_line_count()

    def pick_move(self, items, m, final: bool) -> None:
        """Move/resize the picked items by the canvas affine `m` since pick-up (live while dragging)."""
        if self._pick is None:
            if final and m == (1.0, 0.0, 0.0, 1.0, 0.0, 0.0):
                return
            self._pick = []
            self._pick_places = self.pictures.places()     # before running text is split around them
            for item in items:
                start = self._own_block(item)
                if start is not None:
                    self._pick.append((item, start[1], start[2], getattr(item, "width", 0) or 0))
        k, _b, _c, _d, ex, fy = m
        ox, oy = self.frame.offset
        for item, x, y, width in self._pick:
            line = self._item_line(item)
            index = next((n for n, block in enumerate(self.blocks()) if block[0] == line), None)
            if index is None:
                continue
            if k != 1.0 and width:
                item.width = int(max(48, width * k))
                self.picture_resized(item)
                item.fit()
            # The selection moves as one: the picked blocks by exactly what the strokes move (no grid snap),
            # and never taking ink of their own along (picked ink moves once, with the selection).
            self.move_block(index, k * (x + ox) + ex - ox, k * (y + oy) + fy - oy, grid=False, carry_ink=False)
        if final:
            before = (self._pick_places, [(item, width) for item, _x, _y, width in self._pick])
            after = (self.pictures.places(), [(item, getattr(item, "width", 0) or 0) for item, *_r in self._pick])
            self._pick = None
            history = self.over.history
            if history is not None and after != before:
                # Undo puts every block back as it was before the pick-up (running text whole again), the
                # pictures as wide; redo moves them again.
                history.record(lambda: self._place_picked(before, after), lambda: self._place_picked(after, before))
            self.page.changed()
            self.on_changed()

    _pick_places: tuple = ()

    def _place_picked(self, state, other) -> None:
        places, widths = state
        for item, width in widths:
            if width and getattr(item, "width", width) != width:
                item.width = width
                item.fit()
        self.pictures.put_places(places, other[0])
        self.relayout()
        self.page.changed()
        self.on_changed()

    def pick_delete(self, items) -> None:
        for item in items:
            if hasattr(item, "anchor"):
                self.page.delete_picture(item)
                continue
            found = self.page._anchor_iter(item)
            if found is None:
                continue
            end = found.copy()
            end.forward_char()
            if end.get_char() == "\n":
                end.forward_char()
            self.page.buffer.begin_user_action()
            self.page.buffer.delete(found, end)
            self.page.buffer.end_user_action()
        self.page.changed()
        self.relayout()
        self.on_changed()

    PDF_GAP = PAGE_GAP

    def free_row(self) -> float:
        """The first row (view units) below every block of text and all the ink: where pages go."""
        bottom = 0.0
        for box in self.block_boxes():
            bottom = max(bottom, box[6] + box[7])
        drawn = self.ink_box()
        if drawn is not None:
            bottom = max(bottom, drawn[3] - self.frame.offset[1])
        return bottom + self._body_line()

    def place_at(self, x: float, y: float) -> bool:
        """Something dropped at (x, y) in the view's units: in empty space on Pages/Canvas a block starts
        there (a paragraph for it and a blank one after) and the caret waits in it. False elsewhere."""
        if self.frame.layout == "scroll" or not hasattr(self.page, "add_place") or self._hit(x, y) is not None:
            return False
        self.place_text(x, y)
        buffer = self.page.buffer
        buffer.insert_at_cursor("\n")
        it = buffer.get_iter_at_mark(buffer.get_insert())
        it.backward_char()
        buffer.place_cursor(it)
        return True

    def place_text(self, x: float, y: float) -> None:
        """Start a text block at (x, y) in the view's units: snapped to 8 pt across and to the body-line
        grid down, as a new paragraph in reading order (top, then left: what Scroll and older apps show),
        caret in it."""
        self._drop_started()
        buffer = self.page.buffer
        row = self._body_line()
        if self.frame.layout == "canvas":
            sx, sy = self.shift()
            x, y = round((x - sx) / GRID_X) * GRID_X, round((y - sy) / row) * row
        else:
            x = max(0.0, round(x / GRID_X) * GRID_X)
            y = max(0.0, round(y / row) * row)
        if self.frame.layout == "pages":
            w = max(120.0, page_text_size(self.frame.size)[0] - x)
            x = min(x, page_text_size(self.frame.size)[0] - w)
            # Not in the gap between pages: a block whose first line would not fit starts the next page.
            pitch, top = self.frame.pitch(), y + self.frame.head_h
            page = int(top // pitch)
            if top + row > page * pitch + page_text_size(self.frame.size)[1]:
                y = math.ceil(((page + 1) * pitch - self.frame.head_h) / row) * row
        else:
            w = max(240.0, CANVAS_COLUMN - max(0.0, x))
        later = [b for b in self.blocks() if (b[2], b[1]) > (y, x)]
        count = buffer.get_char_count()
        buffer.begin_user_action()
        if later:
            line, *before = later[0]
            if line == 0:
                # The new paragraph goes in front of everything: the block that started the text moves down.
                buffer.insert(buffer.get_start_iter(), "\n")
                self.page.add_place(1, *before)
            else:
                at = buffer.get_iter_at_line(line)
                at = at[1] if isinstance(at, tuple) else at
                at.backward_char()
                buffer.insert(at, "\n")
        else:
            end = buffer.get_end_iter()
            if end.get_line_offset() > 0 or buffer.get_line_count() == 1 and buffer.get_char_count():
                buffer.insert(end, "\n")
            line = buffer.get_line_count() - 1
        buffer.end_user_action()
        self.page.add_place(line, x, y, w)
        at = buffer.get_iter_at_line(line)
        at = at[1] if isinstance(at, tuple) else at
        buffer.place_cursor(at)
        self._started = (buffer.create_mark(None, at, True), buffer.get_char_count() > count)
        self.view.grab_focus()
        self.relayout()
        self.on_changed()

    def page_breaks(self) -> dict:
        """{paragraph: pixels added above it} for the paragraphs Pages moved to a new page."""
        return dict(self.block_layout.breaks) if self.block_layout is not None else {}

    # Typing in empty space: Pages and Canvas start a line on the tapped row of the baseline grid.
    def grid_row(self) -> float:
        it = self.page.buffer.get_start_iter()
        return float(max(12, self.view.get_line_yrange(it)[1] if self.page.buffer.get_char_count() == 0
                         else self._body_line()))

    def _body_line(self) -> float:
        layout = self.view.create_pango_layout("Ag")
        return layout.get_pixel_size()[1] + self.view.get_pixels_inside_wrap()

    def type_at(self, x: float, y: float) -> bool:
        """A tap at (x, y) in the view's units below the text: blank lines down to that grid row, caret
        there. Returns whether it did."""
        buffer, view = self.page.buffer, self.view
        if self.frame.layout != "scroll" and hasattr(self.page, "add_place"):
            if self._hit(x, y) is not None:
                return False
            self.place_text(x, y)
            return True
        end = buffer.get_end_iter()
        top, height = view.get_line_yrange(end)
        bottom = top + height
        if y <= bottom + 2:
            return False
        row = self._body_line()
        lines = max(1, int(round((y - bottom) / row)))
        buffer.begin_user_action()
        buffer.insert(buffer.get_end_iter(), "\n" * lines)
        buffer.end_user_action()
        buffer.place_cursor(buffer.get_end_iter())
        view.grab_focus()
        return True

    def _ctrl_scroll(self, controller, _dx, dy) -> bool:
        state = controller.get_current_event_state()
        if not state & _gtk()[0].ModifierType.CONTROL_MASK:
            return False
        self.set_zoom(self.frame.zoom * (1.1 ** -dy), at=self._pointer_now())
        return True

    def _pointer_now(self) -> tuple[float, float] | None:
        """The pointer over the note now, in frame pixels. Asked of the surface at each step, not kept from
        the last motion: a zoom step moves the note under a still pointer and no motion follows it."""
        native = self.frame.get_native()
        # The seat's pointer: asking for the event's own (physical) device crashes in GTK's Wayland code.
        device = native.get_display().get_default_seat().get_pointer() if native is not None else None
        if device is None:
            return None
        ok, x, y, _state = native.get_surface().get_device_position(device)
        if not ok:
            return None
        tx, ty = native.get_surface_transform()
        found = native.translate_coordinates(self.frame, x - tx, y - ty)
        return (found[1], found[2]) if len(found) == 3 else found

    # ── touch (notes_touch.TouchRouter owns every finger on the note) ──
    def own_touch(self, scroller):
        from .notes_touch import TouchRouter
        self.touch = TouchRouter(self, scroller)
        return self.touch

    def touch_on_chosen_picture(self, x: float, y: float) -> bool:
        """A finger pressing on the chosen picture (frame pixels): its own drag moves/resizes/turns it."""
        if getattr(self.page, "chosen", None) is None or self.tools_shown():
            return False
        return self.pictures.hit(*self._view_point(x, y), touch=True, chosen_only=True) is not None

    def touch_picture(self, phase: str, points) -> bool:
        """The touch router hands over fingers that began on the chosen picture (frame pixels):
        "begin"/"move"/"end"/"cancel" with one point, "twist"/"twist-move"/"twist-end" with two."""
        edit = self.pictures
        views = [self._view_point(x, y) for x, y in points]
        if phase == "begin":
            hit = edit.hit(*views[0], touch=True, chosen_only=True)
            if hit is None:
                return False
            if edit.crop is not None and hit[1] == "crop-out":
                return False
            edit.begin(hit[0], hit[1], *views[0])
            self.frame.hold_extent = True            # as for the pointer: the room's left/top stay put
        elif phase == "move":
            edit.update(*views[0])
        elif phase in ("end", "cancel"):
            if phase == "end":
                edit.end()
            else:
                edit.cancel()
            if self.frame.hold_extent:
                self.frame.hold_extent = False
                self.frame.queue_resize()
        elif phase == "twist":
            return edit.twist_begin(*views)
        elif phase == "twist-move":
            edit.twist_update(*views)
        elif phase == "twist-end":
            edit.twist_end()
        return True

    def touch_tap(self, x: float, y: float) -> str:
        """A finger tapped (frame pixels) without moving. Text: caret there and the keyboard; a picture:
        choose it; empty space: nothing (typing ends). While the pen tools show, a tap on the text is typing
        again: the tools fold away and the caret goes there (a pen near brings them back); anything else, or
        a tap while the pen was just writing (the hand), does nothing. A tap on a picture while they show
        chooses it the same way: the tools fold and the bar is the picture's (Apple Notes, GoodNotes: a finger
        picks an object, the pen writes over it). Returns what it did (tests, probe)."""
        if self.tools_shown():
            if time.monotonic() - self._last_pen < PEN_TAP_S or (
                    self._typing_spot(x, y) is None and self._picture_spot(x, y) is None):
                return "none"
            self.set_markup(False)
        if self.pictures.crop is not None:
            self.pictures.crop_apply()                 # a tap outside the crop keeps it (Photos)
            self.page.on_chosen()
            return "crop"
        ids = self.shrunk_at(*self.frame.to_sheet(x, y))
        if ids:
            self.open_full_size(ids)                   # a drawing shrunk to fit opens full size
            return "drawing"
        if self.read_only:
            return "none"
        vx, vy = self._view_point(x, y)
        found = self._picture_at(vx, vy)
        if found is not None:
            self.page.choose_picture(found[0], show_bar=False)
            return "picture"
        if getattr(self.page, "chosen", None) is not None:
            self.page.choose_picture(None)
        dy = self._text_at(vx, vy)
        if dy is None:
            if self.view.has_focus():
                self.leave_text()
            return "none"
        it = self._iter_at(vx, vy - dy)
        self.page.buffer.place_cursor(it)
        self._touch_focus()
        check = getattr(self.page, "_check_clicked", None)
        if check is not None:
            check(_NoGesture(), 1, vx, vy - dy)
        return "text"

    def _typing_spot(self, x: float, y: float) -> float | None:
        """While the pen tools show: (frame pixels) on the text, not on a picture or a shrunk drawing, where
        a tap or click goes back to typing: the offset of its block (None: not such a spot)."""
        vx, vy = self._view_point(x, y)
        if self.shrunk_at(*self.frame.to_sheet(x, y)) or self._picture_at(vx, vy) is not None:
            return None
        return self._text_at(vx, vy)

    def _picture_spot(self, x: float, y: float):
        """While the pen tools show: the picture at (frame pixels) a tap or click chooses (not under a shrunk
        drawing, which opens full size instead), or None."""
        if self.shrunk_at(*self.frame.to_sheet(x, y)):
            return None
        found = self._picture_at(*self._view_point(x, y))
        return found[0] if found is not None else None

    def click_to_type(self, x: float, y: float) -> bool:
        """A mouse click (frame pixels) on the text while the pen tools show: they fold and the caret goes
        there (a finger's tap: touch_tap). On a picture: they fold and it is chosen. Empty space, a drawing:
        nothing."""
        if not self.tools_shown():
            return False
        picture = self._picture_spot(x, y)
        if picture is not None:
            self.set_markup(False)
            self.page.choose_picture(picture, show_bar=False)
            return True
        dy = self._typing_spot(x, y)
        if dy is None:
            return False
        self.set_markup(False)
        vx, vy = self._view_point(x, y)
        it = self._iter_at(vx, vy - dy)
        self.page.buffer.place_cursor(it)
        self.view.grab_focus()
        check = getattr(self.page, "_check_clicked", None)
        if check is not None:
            check(_NoGesture(), 1, vx, vy - dy)
        return True

    def _text_at(self, vx: float, vy: float) -> float | None:
        """A tap at (vx, vy) in the view lands in the text: the offset of the block it is in (None: not)."""
        if self.frame.layout == "scroll":
            inside = 0 <= vx <= self.view.get_width() and 0 <= vy <= self.view.get_height()
            return 0.0 if inside else None
        hit = self._hit(vx, vy, self.block_boxes())
        return hit[1] if hit is not None else None

    def _touch_focus(self) -> None:
        """Focus the text for typing. Focus-in enables the text input, which shows the on-screen keyboard
        after a touch; when the text had focus already (keyboard put away), focus it again to bring it back."""
        root = self.view.get_root()
        if self.view.has_focus() and root is not None:
            root.set_focus(None)
        self.view.grab_focus()

    def pinch_begin(self, at) -> None:
        self._pinch_from = (self.frame.zoom, at)
        self.frame.pinch_start(at)

    def pinch_move(self, scale: float, at) -> None:
        if self._pinch_from is None:
            return
        zoom0, _at0 = self._pinch_from
        low, high = self.zoom_range()
        # a little give past the ends while the fingers are down (it settles back at the end)
        zoom = min(high * 1.15, max(low * 0.85, zoom0 * scale))
        self.frame.pinch_move(zoom / zoom0, at)

    def pinch_end(self) -> None:
        if self._pinch_from is None:
            return
        zoom0, at0 = self._pinch_from
        self._pinch_from = None
        frame = self.frame
        s, at = frame.pinch_scale, frame.pinch_at or at0
        zoom = self.settle_zoom(zoom0 * s)
        hold = self.sheet_point(*at0)
        GLib = _gtk()[1]
        GLib.timeout_add(120, lambda: frame.rescue() and False)
        if abs(zoom - zoom0) > 1e-4:
            frame.pinch_commit()
            self.set_zoom(zoom, at=at, hold=hold)
        else:
            frame.pinch_stop()
            scroller = frame.get_ancestor(_gtk()[2].ScrolledWindow)
            if scroller is not None:
                for adj, d in ((scroller.get_hadjustment(), at0[0] - at[0]), (scroller.get_vadjustment(), at0[1] - at[1])):
                    adj.set_value(adj.get_value() + d)

    def zoom_range(self) -> tuple[float, float]:
        return ZOOM_RANGE if self.frame.layout == "canvas" else PAGE_ZOOM_RANGE

    def settle_zoom(self, zoom: float) -> float:
        """Where a pinch comes to rest: inside the range; within 8 % of 100 % it settles at 100 %."""
        low, high = self.zoom_range()
        zoom = min(high, max(low, zoom))
        return 1.0 if abs(zoom - 1.0) < ZOOM_SNAP else zoom


def by_pen(event) -> bool:
    """Whether a pen made this event. Asked of its tool: on Wayland GTK gives a pen's events a pointer device
    whose source says "mouse"."""
    return event is not None and event.get_device_tool() is not None


class _NoGesture:
    """Stands in for a click gesture when a touch tap is handed on (claims nothing: the router has it)."""
    def set_state(self, _state) -> bool:
        return True

def _unturn(x: float, y: float, degrees: float) -> tuple[float, float]:
    """(x, y) about a middle, turned back by `degrees` (clockwise on screen)."""
    a = -math.radians(degrees)
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def _snap_turn(degrees: float) -> int:
    from .notes_richtext import snap_turn
    return snap_turn(degrees)


class _Spot:
    """A point standing in for a stroke when free ink is anchored again."""

    def __init__(self, x: float, y: float) -> None:
        self.points = [(x, y, 1.0, 0, 0)]

    def bounds(self):
        x, y = self.points[0][:2]
        return x, y, x + 1, y + 1
