# SPDX-License-Identifier: Apache-2.0
"""InkCanvas: draws and edits an InkLayer (luma_appkit.ink) with a pen, mouse or finger.

Latency: finished ink is one cached render node, rebuilt only when the layer changes; each frame adds just
the live stroke, filled as a GskPath on the GPU. Every hardware sample is used (the stylus backlog), so a
240 Hz pen draws its real curve, not one point per frame. Redraws ride the frame clock (queue_draw).

Input: a pen draws with the chosen tool and its eraser end always erases. A mouse, touchpad or finger draws
only while `drawing` is on (the app's Draw key); once a pen has been seen, touch never draws and is ignored
while the pen is near or down and for half a second after (palm rejection). `pen-near` is emitted when a
pen comes into range or touches down, so the app can show its tool row; nothing is switched here.

role= lets an app stack two canvases on one layer: "under" (highlighter, behind text) and "over" (the rest).
"""
from __future__ import annotations

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, GObject, Graphene, Gsk, Gtk

from .ink import TOOL_OPACITY, InkHistory, InkLayer, StrokeBuilder, erase_partial, hits

ERASER_RADIUS = 8.0
_PALM_MS = 500


class InkCanvas(Gtk.Widget):
    __gtype_name__ = 'LumaInkCanvas'
    __gsignals__ = {
        'changed': (GObject.SignalFlags.RUN_LAST, None, ()),
        'pen-near': (GObject.SignalFlags.RUN_LAST, None, (bool,)),
    }

    def __init__(self, layer: InkLayer | None = None, history: InkHistory | None = None, role: str = 'all'):
        super().__init__()
        self.layer = layer or InkLayer()
        self.history = history or InkHistory(self.layer)
        self.role = role
        self.tool, self.ink, self.width = 'pen', 'ink', 3.0
        self.eraser = 'stroke'  # or 'partial'
        self.drawing = False
        self.dark = False
        self.pen_seen = False
        self._builder: StrokeBuilder | None = None
        self._erasing = None  # last eraser point while rubbing
        self._node = None
        self._pen_busy_until = 0
        self._pen_down = False
        self._hover = None
        self.set_focusable(False)
        self._attach_input()

    # ── the app's controls ──
    def set_tool(self, tool: str) -> None:
        self.tool = tool

    def set_style(self, ink: str | None = None, width: float | None = None) -> None:
        if ink is not None:
            self.ink = ink
        if width is not None:
            self.width = float(width)

    def set_drawing(self, on: bool) -> None:
        self.drawing = bool(on)

    def set_dark(self, dark: bool) -> None:
        if dark != self.dark:
            self.dark = dark
            self.refresh()

    def undo(self) -> bool:
        return self._changed(self.history.undo())

    def redo(self) -> bool:
        return self._changed(self.history.redo())

    def refresh(self) -> None:
        """The layer changed from outside (sync, merge): rebuild the cached ink."""
        self._node = None
        self.queue_draw()

    def _changed(self, did: bool = True) -> bool:
        if did:
            self.refresh()
            self.emit('changed')
        return did

    # ── drawing ──
    def colour(self, ink: str, tool: str) -> Gdk.RGBA:
        rgba = Gdk.RGBA()
        if ink == 'ink' or not rgba.parse(ink):
            rgba.parse('#f2f2f4' if self.dark else '#1d1d22')
        rgba.alpha *= TOOL_OPACITY.get(tool, 1.0)
        return rgba

    def _shows(self, tool: str) -> bool:
        return self.role == 'all' or (self.role == 'under') == (tool == 'highlighter')

    def _fill(self, snapshot, stroke) -> None:
        shape = stroke.outline()
        if len(shape) < 3 or not self._shows(stroke.tool):
            return
        b = Gsk.PathBuilder.new()
        b.move_to(*shape[0])
        for x, y in shape[1:]:
            b.line_to(x, y)
        b.close()
        snapshot.append_fill(b.to_path(), Gsk.FillRule.WINDING, self.colour(stroke.ink, stroke.tool))

    def _ink_node(self):
        if self._node is None:
            snap = Gtk.Snapshot()
            for stroke in self.layer.strokes():
                self._fill(snap, stroke)
            self._node = snap.to_node() or False
        return self._node or None

    def do_snapshot(self, snapshot) -> None:
        node = self._ink_node()
        if node is not None:
            snapshot.append_node(node)
        if self._builder is not None and len(self._builder.points) > 1:
            self._fill(snapshot, self._builder.stroke())
        if self._hover is not None and self.role != 'under':
            x, y, r = self._hover
            rect = Graphene.Rect().init(x - r, y - r, 2 * r, 2 * r)
            rounded = Gsk.RoundedRect()
            rounded.init_from_rect(rect, r)
            c = self.colour(self.ink, 'pen')
            snapshot.append_border(rounded, [1.2] * 4, [c] * 4)

    # ── input ──
    def _attach_input(self) -> None:
        stylus = Gtk.GestureStylus(stylus_only=True)
        stylus.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        stylus.connect('proximity', self._on_proximity)
        stylus.connect('down', self._on_pen_down)
        stylus.connect('motion', self._on_pen_motion)
        stylus.connect('up', self._on_pen_up)
        self.add_controller(stylus)
        drag = Gtk.GestureDrag(button=0)
        drag.connect('drag-begin', self._on_drag_begin)
        drag.connect('drag-update', self._on_drag_update)
        drag.connect('drag-end', self._on_drag_end)
        drag.connect('cancel', lambda *_: self.cancel())
        self.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect('leave', self._on_leave)
        self.add_controller(motion)

    def _now(self) -> int:
        return GLib.get_monotonic_time() // 1000

    def _tool_of(self, gesture) -> str:
        dt = gesture.get_device_tool()
        if dt is not None and dt.get_tool_type() == Gdk.DeviceToolType.ERASER:
            return 'eraser'
        return self.tool

    def _axis(self, gesture, axis, default=None):
        ok, value = gesture.get_axis(axis)
        return value if ok else default

    def _on_proximity(self, gesture, x, y) -> None:
        first = not self.pen_seen
        self.pen_seen = True
        self._pen_busy_until = self._now() + _PALM_MS
        r = ERASER_RADIUS if self._tool_of(gesture) == 'eraser' else max(2.0, self.width / 2)
        self._hover = (x, y, r)
        self.queue_draw()
        if first or not self._pen_down:
            self.emit('pen-near', True)

    def _on_leave(self, *_args) -> None:
        if self._hover is not None:
            self._hover = None
            self.queue_draw()

    def _on_pen_down(self, gesture, x, y) -> None:
        self.pen_seen = self._pen_down = True
        self._hover = None
        self.emit('pen-near', True)
        self.begin(x, y, self._axis(gesture, Gdk.AxisUse.PRESSURE, 1.0), tool=self._tool_of(gesture))

    def _on_pen_motion(self, gesture, x, y) -> None:
        if not self._pen_down:
            return
        ok, backlog = gesture.get_backlog()
        if ok and backlog:
            for c in backlog:
                a = c.axes
                self.extend(a[int(Gdk.AxisUse.X)], a[int(Gdk.AxisUse.Y)], a[int(Gdk.AxisUse.PRESSURE)],
                            t_ms=c.time)
        else:
            self.extend(x, y, self._axis(gesture, Gdk.AxisUse.PRESSURE, 1.0))

    def _on_pen_up(self, gesture, x, y) -> None:
        self._pen_down = False
        self._pen_busy_until = self._now() + _PALM_MS
        self.end()

    def _on_drag_begin(self, gesture, x, y) -> None:
        device = gesture.get_current_event_device()
        source = device.get_source() if device is not None else None
        if source == Gdk.InputSource.PEN or source == Gdk.InputSource.TABLET_PAD:
            gesture.set_state(Gtk.EventSequenceState.DENIED)  # the stylus gesture has it
            return
        touch = source == Gdk.InputSource.TOUCHSCREEN
        palm = touch and (self.pen_seen or self._pen_down or self._now() < self._pen_busy_until)
        if not self.drawing or palm:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._drag_origin = (x, y)
        self.begin(x, y, None)

    def _on_drag_update(self, gesture, dx, dy) -> None:
        if self._builder is not None or self._erasing is not None:
            ox, oy = self._drag_origin
            self.extend(ox + dx, oy + dy, None)

    def _on_drag_end(self, gesture, dx, dy) -> None:
        self.end()

    # ── strokes: also the API tests and other input paths use ──
    def begin(self, x: float, y: float, pressure: float | None = 1.0, tool: str | None = None,
              t_ms: float | None = None) -> None:
        tool = tool or self.tool
        self.history.begin()
        if tool == 'eraser':
            self._erasing = (x, y)
            self._erase((x, y), (x, y))
            return
        self._builder = StrokeBuilder(tool, self.ink, self.width)
        self._builder.add(x, y, pressure, t_ms=t_ms)
        self.queue_draw()

    def extend(self, x: float, y: float, pressure: float | None = 1.0, t_ms: float | None = None) -> None:
        if self._erasing is not None:
            self._erase(self._erasing, (x, y))
            self._erasing = (x, y)
        elif self._builder is not None:
            self._builder.add(x, y, pressure, t_ms=t_ms)
            self.queue_draw()

    def end(self) -> None:
        if self._builder is not None:
            stroke = self._builder.finish()
            self._builder = None
            if stroke is not None:
                self.history.draw(stroke)
                self._node = None
        self._erasing = None
        self.history.commit()
        self.queue_draw()
        self.emit('changed')

    def cancel(self) -> None:
        """A gesture taken back (palm, a second finger): drop the live stroke."""
        self._builder = None
        self._erasing = None
        self.history.commit()
        self.queue_draw()

    def _erase(self, a, b) -> None:
        hit = False
        for stroke in self.layer.strokes():
            if not self._shows(stroke.tool):
                continue
            if self.eraser == 'partial':
                pieces = erase_partial(stroke, a, b, ERASER_RADIUS)
                if pieces is not None:
                    self.history.split(stroke.id, pieces)
                    hit = True
            elif hits(stroke, a, b, ERASER_RADIUS):
                self.history.erase([stroke.id])
                hit = True
        if hit:
            self.refresh()
