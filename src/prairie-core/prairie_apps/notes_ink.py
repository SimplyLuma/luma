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
anchor, so a handwritten word never splits. While a note is open the anchors ride text marks.

Two InkCanvas widgets share the layer: ``under`` (highlighter, behind the text) and ``over`` (everything
else, on top; it takes the pen, and the mouse or finger while Draw is on).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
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
        keep = write_run(la.merge(lb), directory)
        keep["id"] = a["id"]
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
        self.under = InkCanvas(role="under")
        self.over = InkCanvas(role="over")
        self.under.pair(self.over)
        for canvas in (self.under, self.over):
            canvas.placement = self._place
            canvas.set_can_target(False)
        self.over.anchoring = self._anchor
        self.over.connect("changed", self._changed)
        self.over.connect("pen-near", lambda _c, near: self._pen(near))
        self.widget = Gtk.Overlay(hexpand=True)
        self.widget.set_name("nt-ink")
        self.widget.set_child(self.under)
        self.widget.add_overlay(self.view)
        self.widget.set_measure_overlay(self.view, True)
        self.widget.add_overlay(self.over)
        # A pen near the page (or touching it) wakes the tools even while the text view has the pointer.
        watch = Gtk.GestureStylus(stylus_only=True)
        watch.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        watch.connect("proximity", self._pen_watch)
        watch.connect("down", self._pen_watch_down)
        watch.connect("motion", self._pen_watch_motion)
        watch.connect("up", self._pen_watch_up)
        self.widget.add_controller(watch)
        # Decided 1: a drawing shrunk to fit a narrow column opens full size when tapped.
        tap = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        tap.connect("pressed", self._tap_pressed)
        tap.connect("released", self._tap_released)
        self.widget.add_controller(tap)
        self._tapped = None
        self.shrunk: list[tuple] = []             # (canvas box, stroke ids) of drawings drawn smaller
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.view.add_controller(keys)
        self.page.buffer.connect_after("changed", lambda *_: self.relayout())
        self.view.connect("notify::width", lambda *_: self.relayout())
        self.drawing = False
        self.pen_mode = False
        self._forwarding = False
        self._last_pen = 0.0
        self._last_stroke: tuple[float, dict, tuple] | None = None
        self._marks: dict[str, object] = {}       # item id -> Gtk.TextMark (None: top of note)
        self._mark_at: dict[tuple, object] = {}   # (kind, buffer offset) -> mark, while placing
        self._places: dict[str, tuple] | None = None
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
        for item_id, item in layer.items.items():
            self._bind(item_id, item.get("anchor"))
        self.relayout()

    def run(self, body: str) -> dict | None:
        """The ink run for saving `body`: anchors brought up to date from their marks, the snapshot stored."""
        layer = self.layer
        if not layer.items:
            return self.kept_run
        carriers = self.page._carriers()
        for item_id, item in layer.items.items():
            anchor, mark = item.get("anchor"), self._marks.get(item_id)
            if not isinstance(anchor, dict) or mark is None or mark.get_deleted():
                continue
            kind = "on" if "on" in anchor else "after"
            offset = self.page.body_index(self.page.buffer.get_iter_at_mark(mark).get_offset(), carriers)
            if anchor[kind][0] != offset:
                anchor[kind] = [offset, make_ctx(body, offset)]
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
        if set(merged.items) == set(self.layer.items) and merged.erased == self.layer.erased:
            return False
        keep_history = self.over.history
        for item_id in set(merged.items) - set(self.layer.items):
            self._bind(item_id, merged.items[item_id].get("anchor"))
        self.layer.items, self.layer.erased, self.layer.moved = merged.items, merged.erased, merged.moved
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
        self.on_tools(self.drawing or self.pen_mode)

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        self.under.set_dark(dark)
        self.over.set_dark(dark)

    def set_tool(self, tool: str) -> None:
        self.over.set_tool(tool)

    def set_style(self, ink: str | None = None, width: float | None = None) -> None:
        self.over.set_style(ink=ink, width=width)

    def set_eraser(self, mode: str) -> None:
        """'stroke' (whole strokes) or 'partial'."""
        self.over.set_eraser(mode)

    def tools_shown(self) -> bool:
        return self.drawing or self.pen_mode

    def undo(self) -> bool:
        return self.over.undo()

    def redo(self) -> bool:
        return self.over.redo()

    def _target(self) -> None:
        self.over.set_can_target(self.drawing or self.pen_mode)

    def _pen(self, near: bool) -> None:
        self._last_pen = time.monotonic()
        if near and not self.pen_mode:
            self.pen_mode = True
            self._target()
            self.on_tools(True)

    def _pen_watch(self, gesture, _x, _y) -> None:
        self._pen(True)

    def _pen_watch_down(self, gesture, x, y) -> None:
        # A pen with no hover touches down on the text: that first stroke is ink, not a caret move.
        if self.over.get_can_target():
            return
        self._pen(True)
        self._forwarding = True
        gesture.set_state(_gtk()[2].EventSequenceState.CLAIMED)
        ok, pressure = gesture.get_axis(_gtk()[0].AxisUse.PRESSURE)
        self.over.begin(x, y, pressure if ok else 1.0)

    def _pen_watch_motion(self, gesture, x, y) -> None:
        self._last_pen = time.monotonic()
        if self._forwarding:
            ok, pressure = gesture.get_axis(_gtk()[0].AxisUse.PRESSURE)
            self.over.extend(x, y, pressure if ok else 1.0)

    def _pen_watch_up(self, _gesture, _x, _y) -> None:
        if self._forwarding:
            self._forwarding = False
            self.over.end()

    def _key(self, _controller, keyval, _code, state) -> bool:
        Gdk = _gtk()[0]
        control = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if control and keyval in (Gdk.KEY_z, Gdk.KEY_Z) and self.tools_shown():
            done = self.redo() if state & Gdk.ModifierType.SHIFT_MASK else self.undo()
            return done
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.tools_shown() and self.over.selection:
            return self.over.delete_selection()
        if (self.pen_mode and not self.drawing and not control
                and time.monotonic() - self._last_pen > PEN_AWAY_S):
            # Typing after the pen was put away: the tools step back.
            self.pen_mode = False
            self._target()
            self.on_tools(False)
        return False

    def _changed(self, *_args) -> None:
        self._places = None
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
            mark = buffer.create_mark(None, buffer.get_iter_at_offset(at), kind == "after")
            self._mark_at[key] = mark
        self._marks[item_id] = mark

    def relayout(self) -> None:
        self._places = None
        self.under.refresh()

    def check_layout(self) -> None:
        """Called as the text draws: when its layout moved anchored words, the ink is placed again."""
        if self._places is None or not self.layer.items:
            return
        places = self._layout()
        if places != self._places:
            self._places = places
            self.under.refresh()

    def _column(self) -> float:
        width = self.page.column_width() if hasattr(self.page, "column_width") else 0
        return float(width or self.view.get_width() or 1)

    def _origin(self, kind: str, mark):
        """(x, y, line bottom) of an anchor in canvas coordinates."""
        Gtk = _gtk()[2]
        view = self.view
        if mark is None or mark.get_deleted():
            x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, 0)
            return float(x), float(y), float(y)
        it = self.page.buffer.get_iter_at_mark(mark)
        if kind == "on":
            rect = view.get_iter_location(it)
            x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, rect.x, rect.y)
            line_y, line_h = view.get_line_yrange(it)
            _, bottom = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, line_y + line_h)
            return float(x), float(y), float(bottom)
        line_y, line_h = view.get_line_yrange(it)  # the whole paragraph, every wrapped line
        x, y = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, line_y + line_h)
        return float(x), float(y), float(y)

    def _layout(self) -> dict:
        """Every stroke's frame position: groups (strokes sharing one anchor) placed together."""
        groups: dict[tuple, list] = {}
        for stroke in self.layer.strokes():
            anchor = stroke.anchor if isinstance(stroke.anchor, dict) else None
            if anchor is None:
                continue
            kind = "on" if "on" in anchor else "after"
            mark = self._marks.get(stroke.id)
            d = tuple(anchor.get("d", (0, 0)))
            groups.setdefault((kind, id(mark), d), []).append((stroke, mark))
        column = self._column()
        left = float(self.view.get_left_margin())
        places: dict[str, tuple] = {}
        self.shrunk = []
        for (kind, _m, d), members in groups.items():
            mark = members[0][1]
            ox, oy, bottom = self._origin(kind, mark)
            x0 = min(s.bounds()[0] for s, _ in members)
            y0 = min(s.bounds()[1] for s, _ in members)
            x1 = max(s.bounds()[2] for s, _ in members)
            dx, dy = float(d[0]), float(d[1])
            scale = 1.0
            if kind == "on":
                fx, fy = ox + dx, oy + dy
                if fx + x1 > left + column:
                    # No room beside the word on this column: under its line, still with it.
                    width = x1 - x0
                    scale = min(1.0, column / width) if width > 0 else 1.0
                    fx = max(left, min(ox, left + column - width * scale)) - x0 * scale
                    fy = bottom + 2 - y0 * scale
            else:
                right = dx + x1
                if right > column:
                    scale = column / right
                fx, fy = ox + dx * scale, oy + dy * scale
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
        ids = self.shrunk_at(x, y)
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
        kind = "on" if "on" in anchor else "after"
        mark = self._marks.get(anchor["_key"]) if "_key" in anchor else None
        ox, oy, _ = self._origin(kind, mark)
        dx, dy = anchor["d"]
        fx, fy = ox + dx, oy + dy
        stored = stroke.copy([(x - fx, y - fy, p, t, dt) for x, y, p, t, dt in stroke.points])
        stored.anchor = {kind: list(anchor[kind]), "d": [dx, dy]}
        self._marks[stored.id] = mark
        box = (x0, y0, x1, y1)
        if group is not None and anchor is group[1]:
            box = (min(x0, group[2][0]), min(y0, group[2][1]), max(x1, group[2][2]), max(y1, group[2][3]))
        self._last_stroke = (now, anchor, box)
        return stored

    def _new_anchor(self, stroke) -> dict:
        Gtk = _gtk()[2]
        view, buffer = self.view, self.page.buffer
        x0, y0, x1, y1 = stroke.bounds()
        fx, fy = stroke.points[0][0], stroke.points[0][1]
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
        offset = -1 if at < 0 else self.page.body_index(at, carriers)
        mark = None
        if at >= 0:
            key = (kind, at)
            mark = self._mark_at.get(key)
            if mark is None or mark.get_deleted():
                mark = buffer.create_mark(None, buffer.get_iter_at_offset(at), kind == "after")
                self._mark_at[key] = mark
        ox, oy, _ = self._origin(kind, mark)
        key = f"new:{id(mark)}"
        self._marks[key] = mark
        return {kind: [offset, make_ctx(body, offset)], "d": [round(x0 - ox, 2), round(y0 - oy, 2)], "_key": key}

