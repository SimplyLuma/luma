# SPDX-License-Identifier: Apache-2.0
"""InkCanvas: draws and edits an InkLayer (luma_appkit.ink) with a pen, mouse or finger.

Latency: finished ink is one cached render node, rebuilt only when the layer changes; each frame adds just
the live stroke, filled as a GskPath on the GPU. Every hardware sample is kept with its own time: GTK hands
over one motion event per frame, carrying the samples since the last one as its history (the backlog), and
the event's own sample comes after those. Redraws ride the frame clock (queue_draw). A pen in range shows
no cursor and no hover mark over the canvas: the ink appears where the tip touches.

Input: a pen draws with the chosen tool and its eraser end always erases. A mouse, touchpad or finger draws
only while `drawing` is on (the app's Draw key); once a pen has been seen, touch never draws and is ignored
while the pen is near or down and for half a second after (palm rejection). `pen-near` is emitted when a
pen comes into range or touches down, so the app can show its tool row; nothing is switched here.

role= lets an app stack two canvases on one layer: "under" (highlighter, behind text) and "over" (the rest).
`pair()` joins them: the one that takes input draws its live stroke on whichever canvas shows that tool, and
erases from both.

Lasso (tool "lasso") picks up whole strokes; dragging inside the selection moves it, the corner handle
resizes it. A move is an affine per item (InkLayer.moved), given in each stroke's own frame, so placement
composes it. `pickables` (set_pickables) lets the lasso pick up the app's own things on the sheet too
(Notes: pictures and recordings): `pick_boxes()` -> {key: (x0, y0, x1, y1)} in canvas coordinates,
`pick_carried(keys)` -> stroke ids that already move with them, `pick_move(keys, m, final)` with the affine
since pick-up (final on release), `pick_delete(keys)`. Holding the pen still at the end of a stroke snaps it to a clean shape; the "shapes" tool snaps
every stroke (a straight line when nothing fits). `eraser` = 'partial' rubs out only what it passes over.

Placement: an app whose ink follows something else (Notes: words that reflow) stores strokes in their own
frames. `placement(stroke)` returns where a frame sits now, `(x, y, scale)` (None hides the stroke);
`anchoring(stroke)` turns a finished stroke, drawn in canvas coordinates, into its stored frame. Erasing and
hit tests go through the same placement, so what you rub out is what you see.
"""
from __future__ import annotations

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, GObject, Graphene, Gsk, Gtk

from ._weakly import ref, weakly
from .ink import (TOOL_OPACITY, InkHistory, InkLayer, StrokeBuilder, affine, encircled, erase_partial, inside, hits,
                  snap)

ERASER_RADIUS = 8.0
HOLD_MS = 450      # a stroke held still this long snaps to the shape it looks like
HOLD_REACH = 3.0   # points of drift that still count as holding still
HANDLE = 12.0      # the lasso selection's resize handle
_SELECT = '#3d8bff'
_PALM_MS = 500


def from_pen(event) -> bool:
    """Whether a pen made this event. Asked of its tool: on Wayland GTK hands a pen's events over with a
    pointer device whose source says "mouse", so a pen taken by its source counts as the mouse."""
    return event is not None and event.get_device_tool() is not None


class InkCanvas(Gtk.Widget):
    __gtype_name__ = 'LumaInkCanvas'
    __gsignals__ = {
        'changed': (GObject.SignalFlags.RUN_LAST, None, ()),
        'pen-near': (GObject.SignalFlags.RUN_LAST, None, (bool,)),
        'selection-changed': (GObject.SignalFlags.RUN_LAST, None, ()),
    }

    def __init__(self, layer: InkLayer | None = None, history: InkHistory | None = None, role: str = 'all'):
        super().__init__()
        self.layer = layer or InkLayer()
        self.history = history or InkHistory(self.layer)
        self.role = role
        self.tool, self.ink, self.width = 'pen', 'ink', 3.0
        # Pixels per canvas unit the host draws this canvas at (its zoom). A tool's width, the eraser and the
        # handles are screen sizes: a stroke stores width / view_scale, so it looks the same at any zoom.
        self.view_scale = 1.0
        self.eraser = 'stroke'  # or 'partial'
        self.drawing = False
        self.dark = False
        self.pen_seen = False
        self._builder: StrokeBuilder | None = None
        self._erasing = None  # last eraser point while rubbing
        self._node = None      # finished ink: one container of the strokes' own nodes (False: none)
        self._kept = {}        # stroke id -> (stroke, where, shape, node) as last built, reused while unchanged
        self._kept_dark = None
        self._nodes = []       # the finished strokes' nodes, in drawing order
        self._built = None     # (ids drawn, placement token, theme) of the finished ink as last built
        self._appended = False  # since then only strokes drawn here were added (end()), nothing else
        self._gen = 0          # bumped when the finished strokes' nodes are made afresh (not only added to)
        self._near = None      # (kept box, generation, nodes seen, node, nodes picked): see _ink_near
        self._node_box = {}    # id(node) -> (node, bounds) for _ink_near
        self._watched = None   # (scroller, [(adjustment, handler)]) whose scrolling _ink_near follows
        self.show_all = False  # draw every finished stroke, not only those near the view (a pinch shows more)
        self._pen_busy_until = 0
        self._pen_down = False
        self._cursor_hidden = False
        self._partner: 'InkCanvas | None' = None
        self.placement = None  # stroke -> (x, y, scale) | None
        # () -> a token that stays the same object while strokes already placed stay where they are (None:
        # no placement, nothing moves). With it a new stroke is added to the finished ink on its own.
        self.placement_token = None
        self.anchoring = None  # finished stroke (canvas coordinates) -> stroke as stored
        self._snapped = None   # the live stroke snapped to a shape (held still)
        self._hold = None      # (x, y, ms) where the live stroke last stood still
        self._lasso = None     # lasso samples while drawing one
        self._grab = None      # ('move' | 'resize', start x, start y, box) while dragging a selection
        self._sel = {'ids': [], 'preview': None, 'picked': []}  # shared with a paired canvas
        self.pickables = None  # the app's things the lasso picks up too (see the module notes)
        self.set_focusable(False)
        self._attach_input()

    # ── the app's controls ──
    def set_tool(self, tool: str) -> None:
        if tool != self.tool and (self._sel['ids'] or self._sel['picked']):
            self.clear_selection()
        self.tool = tool

    def set_eraser(self, mode: str) -> None:
        """'stroke' rubs out whole strokes, 'partial' only what the eraser passes over."""
        self.eraser = 'partial' if mode == 'partial' else 'stroke'

    # ── lasso selection ──
    @property
    def selection(self) -> list:
        return [i for i in self._sel['ids'] if i in self.layer.items and i not in self.layer.erased]

    @property
    def picked(self) -> list:
        """The app's things (pickables keys) in the selection."""
        boxes = self._pick_boxes()
        return [key for key in self._sel['picked'] if key in boxes]

    @property
    def busy(self) -> bool:
        """A stroke, rub, lasso or drag under way, or finished ink not drawn since it changed (the app
        keeps heavy work such as saving off those frames)."""
        return (self._pen_down or self._builder is not None or self._erasing is not None or self._lasso is not None
                or self._grab is not None or (self._node is None and self.get_mapped()))

    @property
    def has_selection(self) -> bool:
        return bool(self.selection or self.picked)

    def set_pickables(self, pickables) -> None:
        self.pickables = pickables

    def _pickables(self):
        if self.pickables is not None:
            return self.pickables
        return self._partner.pickables if self._partner is not None else None

    def _pick_boxes(self) -> dict:
        pickables = self._pickables()
        return pickables.pick_boxes() if pickables is not None else {}

    def select(self, ids, picked=()) -> None:
        self._sel['ids'] = list(ids)
        self._sel['picked'] = list(picked)
        self._sel['preview'] = None
        self.refresh()
        self.emit('selection-changed')

    def clear_selection(self) -> None:
        self.select([])

    def delete_selection(self) -> bool:
        ids, picked = self.selection, self.picked
        if not ids and not picked:
            return False
        if ids:
            self.history.erase(ids)
        self._sel['ids'], self._sel['picked'] = [], []
        if picked:
            self._pickables().pick_delete(picked)
        self._changed()
        self.emit('selection-changed')
        return True

    def selection_box(self):
        """The selection's box on the canvas (x0, y0, x1, y1), or None."""
        boxes = []
        for i in self.selection:
            stroke = self.layer.stroke(i)
            where = self.place(stroke)
            if where is None:
                continue
            x, y, k = where
            bx0, by0, bx1, by1 = stroke.bounds()
            boxes.append((x + bx0 * k, y + by0 * k, x + bx1 * k, y + by1 * k))
        if self._sel['picked']:
            found = self._pick_boxes()
            boxes += [found[key] for key in self._sel['picked'] if key in found]
        if not boxes:
            return None
        return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))

    def transform_selection(self, m) -> None:
        """Move/resize the selection by the canvas affine `m` (scale + move) as one undo step; each
        stroke gets the same change in its own frame, so anchored ink keeps its anchor."""
        k, _b, _c, _d, ex, fy = m
        self.history.begin()
        for i in self.selection:
            where = self.place(self.layer.stroke(i))
            if where is None:
                continue
            tx, ty, s = where
            self.history.move([i], (k, 0.0, 0.0, k, (k * tx + ex - tx) / s, (k * ty + fy - ty) / s))
        self.history.commit()
        self._changed()

    def _k(self) -> float:
        return self.view_scale if self.view_scale > 0 else 1.0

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

    def pair(self, other: 'InkCanvas') -> None:
        """Two canvases over one layer (role under + over): live strokes and erasing reach both."""
        other.layer, other.history = self.layer, self.history
        self._partner, other._partner = other, self

    def refresh(self) -> None:
        """The layer changed from outside (sync, merge, reflow): rebuild the cached ink."""
        for canvas in (self, self._partner):
            if canvas is not None:
                canvas._node = None
                canvas._appended = False
                canvas.queue_draw()

    def _refresh_added(self) -> None:
        """Strokes were only added (a stroke finished here): each canvas adds them to its finished ink,
        unless something else changed meanwhile (then refresh() has asked for the whole of it)."""
        for canvas in (self, self._partner):
            if canvas is not None:
                if canvas._node is not None:
                    canvas._appended = True
                canvas._node = None
                canvas.queue_draw()

    def _redraw(self) -> None:
        self.queue_draw()
        if self._partner is not None:
            self._partner.queue_draw()

    def place(self, stroke):
        """Where a stored stroke's frame is drawn now: (x, y, scale), or None when hidden."""
        return (0.0, 0.0, 1.0) if self.placement is None else self.placement(stroke)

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
        if not (tool == 'highlighter' and len(ink) == 9 and ink.startswith('#')):
            rgba.alpha *= TOOL_OPACITY.get(tool, 1.0)   # '#rrggbbaa': the highlighter's own opacity, as chosen
        return rgba

    def _shows(self, tool: str) -> bool:
        return self.role == 'all' or (self.role == 'under') == (tool == 'highlighter')

    def _fill(self, snapshot, stroke, live: bool = False, where=None) -> None:
        if not self._shows(stroke.tool):
            return
        if where is None:
            where = (0.0, 0.0, 1.0) if live else self.place(stroke)
        if where is None:
            return
        shape = stroke.outline()
        if len(shape) < 3:
            return
        b = Gsk.PathBuilder.new()
        b.move_to(*shape[0])
        for x, y in shape[1:]:
            b.line_to(x, y)
        b.close()
        x, y, scale = where
        moved = (x, y, scale) != (0.0, 0.0, 1.0)
        if moved:
            snapshot.save()
            snapshot.translate(Graphene.Point().init(x, y))
            snapshot.scale(scale, scale)
        snapshot.append_fill(b.to_path(), Gsk.FillRule.WINDING, self.colour(stroke.ink, stroke.tool))
        if moved:
            snapshot.restore()

    def texture(self, strokes, scale: float = 2.0, pad: float = 16.0, paper: str | None = None):
        """The strokes as stored (their own frames, no placement) on a picture of their size plus `pad`,
        at `scale` pixels per point, on `paper` (a colour; None: transparent). For showing a drawing full
        size elsewhere (Notes opens a shrunk drawing in the lightbox)."""
        strokes = list(strokes)
        if not strokes:
            return None
        x0 = min(s.bounds()[0] for s in strokes) - pad
        y0 = min(s.bounds()[1] for s in strokes) - pad
        x1 = max(s.bounds()[2] for s in strokes) + pad
        y1 = max(s.bounds()[3] for s in strokes) + pad
        w, h = int((x1 - x0) * scale + 0.5), int((y1 - y0) * scale + 0.5)
        snap = Gtk.Snapshot()
        if paper is not None:
            rgba = Gdk.RGBA()
            rgba.parse(paper)
            snap.append_color(rgba, Graphene.Rect().init(0, 0, w, h))
        snap.scale(scale, scale)
        snap.translate(Graphene.Point().init(-x0, -y0))
        role, self.role = self.role, 'all'
        try:
            for stroke in strokes:
                self._fill(snap, stroke, live=True)
        finally:
            self.role = role
        node = snap.to_node()
        native = self.get_native()
        renderer = native.get_renderer() if native is not None else None
        own = renderer is None
        if own:
            renderer = Gsk.CairoRenderer.new()
            renderer.realize_for_display(Gdk.Display.get_default())
        try:
            return renderer.render_texture(node, Graphene.Rect().init(0, 0, w, h))
        finally:
            if own:
                renderer.unrealize()

    _lifted = None   # (stroke ids, dx, dy): strokes an app's object carries while a hand drags it

    def lift(self, ids, dx: float = 0.0, dy: float = 0.0) -> None:
        """Paint strokes `ids` moved by (dx, dy), canvas units, until lift(None): ink lying on an app's
        object (a picture) goes with it while it is dragged; the app moves them for real when it lands."""
        was = self._lifted
        ids = frozenset(i for i in (ids or ()) if i in self.layer.items)
        self._lifted = (ids, float(dx), float(dy)) if ids else None
        if (was[0] if was else None) != (ids or None):
            self._node = None
            self._appended = False      # the finished ink leaves out other strokes now: built afresh
        if was is not None or self._lifted is not None:
            self.queue_draw()

    def _ink_node(self):
        """Finished ink as one node. Each stroke keeps its own node while it, its place and the theme stay
        the same, so a new stroke costs one stroke's work (not the page's) and the renderer, seeing the
        same nodes as last frame, repaints only where the new one is."""
        if self._node is None:
            lifted = set(self._sel['ids']) if self._sel['preview'] is not None else set()
            if self._lifted is not None:
                lifted |= self._lifted[0]
            added, self._appended = self._appended, False
            ids = self.layer.ids()
            token = self.placement_token() if self.placement_token is not None else None
            built = self._built
            self._built = (list(ids), token, self.dark) if not lifted else None
            if (added and not lifted and built is not None and built[1] is token and built[2] == self.dark
                    and (token is not None or self.placement is None)
                    and len(ids) >= len(built[0]) and ids[:len(built[0])] == built[0]):
                # Only new strokes: theirs are the only nodes made; the rest are the same objects, so the
                # renderer repaints just where the new ones are.
                nodes = list(self._nodes)
                for item_id in ids[len(built[0]):]:
                    self._keep(self.layer.stroke(item_id), self._kept, {}, nodes)
                self._nodes = nodes
                self._node = (nodes[0] if len(nodes) == 1 else Gsk.ContainerNode.new(nodes)) if nodes else False
                return self._node or None
            old = self._kept if self._kept_dark == self.dark else {}
            self._gen += 1
            kept, nodes = {}, []
            for stroke in self.layer.strokes():
                # lifted strokes keep their nodes (a carried stroke is drawn from it while it moves)
                self._keep(stroke, kept, old, nodes if stroke.id not in lifted else [])
            self._kept, self._kept_dark, self._nodes = kept, self.dark, nodes
            self._node = (nodes[0] if len(nodes) == 1 else Gsk.ContainerNode.new(nodes)) if nodes else False
        return self._node or None

    def _keep(self, stroke, kept: dict, old: dict, nodes: list) -> None:
        """A finished stroke's node into `kept` and `nodes`: the one in `old` while the stroke and its place
        are the same, moved when only its place changed, else filled again."""
        if not self._shows(stroke.tool):
            return
        where = self.place(stroke)
        if where is None:
            return
        x, y, scale = where
        hit = old.get(stroke.id)
        if hit is not None and hit[0] is stroke and hit[1] == where:
            shape, node = hit[2], hit[3]
        else:
            if hit is not None and hit[0] is stroke and hit[1][2] == scale:
                shape = hit[2]          # only moved (the sheet grew left or up): same shape, new place
            else:
                snap = Gtk.Snapshot()
                self._fill(snap, stroke, where=(0.0, 0.0, scale))
                shape = snap.to_node()
            node = shape
            if shape is not None and (x, y) != (0.0, 0.0):
                node = Gsk.TransformNode.new(shape, Gsk.Transform.new().translate(Graphene.Point().init(x, y)))
        kept[stroke.id] = (stroke, where, shape, node)
        if node is not None:
            nodes.append(node)

    NEAR_MIN = 300      # finished strokes before only those near the view are drawn

    def _ink_near(self):
        """The finished ink to draw: all of it, or, with many strokes in a scrolled view, the strokes within
        half a view's size of what shows. The Cairo renderer draws every node it is given wherever it lies
        (2,000 strokes off screen cost ~2.5 ms a frame on the build rig), so each frame of a pan drew all
        of a page's ink. The node is kept while what shows stays a quarter view inside the kept box; nearer
        its edge the canvas is drawn again (_view_moved). Strokes keep their order."""
        node = self._ink_node()
        if node is None or self.show_all or len(self._nodes) < self.NEAR_MIN:
            self._near = None
            return node
        view = self._view_box()
        if view is None:
            self._near = None
            return node
        near = self._near
        if near is not None and near[1] == self._gen and _inside(view, _shrunk(near[0], view)):
            if near[2] == len(self._nodes):
                return near[3]
            box = near[0]           # strokes were only added since: the near ones among them join
            picked = near[4] + [n for n in self._nodes[near[2]:] if _meets(self._box(n), box)]
        else:
            if near is None or near[1] != self._gen:
                self._node_box = {id(n): self._node_box[id(n)] for n in self._nodes
                                  if id(n) in self._node_box and self._node_box[id(n)][0] is n}
            x0, y0, x1, y1 = view
            w, h = (x1 - x0) / 2, (y1 - y0) / 2
            box = (x0 - w, y0 - h, x1 + w, y1 + h)
            picked = [n for n in self._nodes if _meets(self._box(n), box)]
        out = Gsk.ContainerNode.new(picked) if picked else None
        self._near = (box, self._gen, len(self._nodes), out, picked)
        return out

    def _box(self, node):
        hit = self._node_box.get(id(node))
        if hit is None or hit[0] is not node:
            r = node.get_bounds()
            hit = self._node_box[id(node)] = (node, (r.get_x(), r.get_y(), r.get_x() + r.get_width(),
                                                     r.get_y() + r.get_height()))
        return hit[1]

    def _view_box(self):
        """What the scrolled view around this canvas shows, in canvas units; None outside one."""
        scroller = self.get_ancestor(Gtk.ScrolledWindow)
        if scroller is None or scroller.get_width() <= 0 or scroller.get_height() <= 0:
            return None
        if self._watched is None or self._watched[0] is not scroller:
            self._watch(scroller)
        found = [scroller.compute_point(self, Graphene.Point().init(x, y))
                 for x, y in ((0, 0), (scroller.get_width(), scroller.get_height()))]
        if not all(ok for ok, _p in found):
            return None
        (_a, a), (_b, b) = found
        return min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)

    def _watch(self, scroller) -> None:
        if self._watched is not None:
            for adj, handler in self._watched[1]:
                adj.disconnect(handler)
        me = ref(self)

        def moved(_adj):
            canvas = me()
            if canvas is not None:
                canvas._view_moved()
        self._watched = (scroller, [(adj, adj.connect('value-changed', moved))
                                    for adj in (scroller.get_hadjustment(), scroller.get_vadjustment())])

    def _view_moved(self) -> None:
        """Scrolled: draw again when what shows nears the edge of the ink kept near it."""
        near = self._near
        if near is None:
            return
        view = self._view_box()
        if view is None or not _inside(view, _shrunk(near[0], view)):
            self.queue_draw()

    def do_snapshot(self, snapshot) -> None:
        node = self._ink_near()
        if node is not None:
            snapshot.append_node(node)
        if self._lifted is not None:
            ids, dx, dy = self._lifted
            snapshot.save()
            snapshot.translate(Graphene.Point().init(dx, dy))
            for item_id in self.layer.ids():
                if item_id in ids:
                    stroke = self.layer.stroke(item_id)
                    hit = self._kept.get(item_id)
                    if hit is not None and hit[0] is stroke and hit[1] == self.place(stroke):
                        if hit[3] is not None:
                            snapshot.append_node(hit[3])
                    else:
                        self._fill(snapshot, stroke)
            snapshot.restore()
        preview = self._sel['preview']
        if preview is not None:
            k, _b, _c, _d, ex, fy = preview
            snapshot.save()
            snapshot.translate(Graphene.Point().init(ex, fy))
            snapshot.scale(k, k)
            for i in self.selection:
                self._fill(snapshot, self.layer.stroke(i))
            snapshot.restore()
        for canvas in (self, self._partner):
            if canvas is None:
                continue
            if canvas._snapped is not None:
                self._fill(snapshot, canvas._snapped, live=True)
            elif canvas._builder is not None and len(canvas._builder.points) > 1:
                self._fill(snapshot, canvas._builder.stroke(), live=True)
        if self.role != 'under':
            self._selection_chrome(snapshot)

    def _dashed(self, snapshot, points, closed: bool) -> None:
        if len(points) < 2:
            return
        b = Gsk.PathBuilder.new()
        b.move_to(*points[0][:2])
        for p in points[1:]:
            b.line_to(*p[:2])
        if closed:
            b.close()
        line = Gsk.Stroke.new(1.5)
        line.set_dash([5.0, 4.0])
        rgba = Gdk.RGBA()
        rgba.parse(_SELECT)
        snapshot.append_stroke(b.to_path(), line, rgba)

    def _selection_chrome(self, snapshot) -> None:
        if self._lasso:
            self._dashed(snapshot, self._lasso, False)
        # While dragging, the box as picked up (the app's things already move live).
        box = self._grab[3] if self._grab is not None else self.selection_box()
        if box is None:
            return
        preview = self._sel['preview']
        if preview is not None:
            k, _b, _c, _d, ex, fy = preview
            box = (k * box[0] + ex, k * box[1] + fy, k * box[2] + ex, k * box[3] + fy)
        x0, y0, x1, y1 = box
        self._dashed(snapshot, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], True)
        rgba = Gdk.RGBA()
        rgba.parse(_SELECT)
        h = HANDLE / 2
        rect = Graphene.Rect().init(x1 - h, y1 - h, HANDLE, HANDLE)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(rect, 3)
        snapshot.push_rounded_clip(rounded)
        snapshot.append_color(rgba, rect)
        snapshot.pop()

    # ── input ──
    def _attach_input(self) -> None:
        stylus = Gtk.GestureStylus(stylus_only=True)
        stylus.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        stylus.connect('proximity', weakly(self._on_proximity))
        stylus.connect('down', weakly(self._on_pen_down))
        stylus.connect('motion', weakly(self._on_pen_motion))
        stylus.connect('up', weakly(self._on_pen_up))
        self.add_controller(stylus)
        drag = Gtk.GestureDrag(button=0)
        drag.connect('drag-begin', weakly(self._on_drag_begin))
        drag.connect('drag-update', weakly(self._on_drag_update))
        drag.connect('drag-end', weakly(self._on_drag_end))
        drag.connect('cancel', weakly(self, lambda self, *_: self.cancel()))
        self.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', weakly(self._on_pointer_motion))
        motion.connect('leave', weakly(self._on_leave))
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

    @staticmethod
    def _event_ms(gesture):
        event = gesture.get_current_event()
        return event.get_time() if event is not None else None

    def _pen_cursor(self, hidden: bool) -> None:
        if hidden != self._cursor_hidden:
            self._cursor_hidden = hidden
            self.set_cursor_from_name('none' if hidden else None)

    def _on_proximity(self, gesture, x, y) -> None:
        first = not self.pen_seen
        self.pen_seen = True
        self._pen_busy_until = self._now() + _PALM_MS
        self._pen_cursor(True)
        if first or not self._pen_down:
            self.emit('pen-near', True)

    def _on_pointer_motion(self, motion, _x, _y) -> None:
        device = motion.get_current_event_device()
        if (device is not None and not from_pen(motion.get_current_event())
                and device.get_source() != Gdk.InputSource.TOUCHSCREEN):
            self._pen_cursor(False)   # the mouse or touchpad is back: its cursor shows again

    def _on_leave(self, *_args) -> None:
        if not self._pen_down:
            self._pen_cursor(False)

    def _on_pen_down(self, gesture, x, y) -> None:
        self.pen_seen = self._pen_down = True
        self._pen_cursor(True)
        self.emit('pen-near', True)
        self.begin(x, y, self._axis(gesture, Gdk.AxisUse.PRESSURE, 1.0), tool=self._tool_of(gesture),
                   t_ms=self._event_ms(gesture))

    def _on_pen_motion(self, gesture, x, y) -> None:
        if not self._pen_down:
            return
        ok, backlog = gesture.get_backlog()
        now = self._event_ms(gesture)
        last = None
        for c in (backlog or ()) if ok else ():
            a = c.axes
            last = (c.time, a[int(Gdk.AxisUse.X)], a[int(Gdk.AxisUse.Y)])
            self.extend(last[1], last[2], a[int(Gdk.AxisUse.PRESSURE)], t_ms=c.time)
        # The event's own sample follows its history (GTK leaves it out of the backlog).
        if last is None or (now, x, y) != last:
            self.extend(x, y, self._axis(gesture, Gdk.AxisUse.PRESSURE, 1.0), t_ms=now)

    def _on_pen_up(self, gesture, x, y) -> None:
        self._pen_down = False
        self._pen_busy_until = self._now() + _PALM_MS
        if self._builder is not None:
            self.extend(x, y, self._builder.points[-1][2] if self._builder.points else None,
                        t_ms=self._event_ms(gesture))
        self.end()

    def _on_drag_begin(self, gesture, x, y) -> None:
        device = gesture.get_current_event_device()
        source = device.get_source() if device is not None else None
        if from_pen(gesture.get_current_event()) or source == Gdk.InputSource.TABLET_PAD:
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
        if (self._builder is not None or self._erasing is not None or self._lasso is not None
                or self._grab is not None):
            ox, oy = self._drag_origin
            self.extend(ox + dx, oy + dy, None)

    def _on_drag_end(self, gesture, dx, dy) -> None:
        self.end()

    # ── strokes: also the API tests and other input paths use ──
    def begin(self, x: float, y: float, pressure: float | None = 1.0, tool: str | None = None,
              t_ms: float | None = None) -> None:
        tool = tool or self.tool
        if tool == 'lasso':
            self._lasso_begin(x, y)
            return
        self.history.begin()
        if tool == 'eraser':
            self._erasing = (x, y)
            self._erase((x, y), (x, y))
            return
        self._builder = StrokeBuilder('pen' if tool == 'shapes' else tool, self.ink, round(self.width / self._k(), 3))
        self._builder.add(x, y, pressure, t_ms=t_ms)
        self._shape_tool = tool == 'shapes'
        self._snapped = None
        self._hold = (x, y, self._now())
        GLib.timeout_add(100, self._hold_tick)
        self._redraw()

    def extend(self, x: float, y: float, pressure: float | None = 1.0, t_ms: float | None = None) -> None:
        if self._lasso is not None or self._grab is not None:
            self._lasso_extend(x, y)
        elif self._erasing is not None:
            self._erase(self._erasing, (x, y))
            self._erasing = (x, y)
        elif self._builder is not None and self._snapped is None:
            self._builder.add(x, y, pressure, t_ms=t_ms)
            hx, hy, _t = self._hold
            if abs(x - hx) > HOLD_REACH or abs(y - hy) > HOLD_REACH:
                self._hold = (x, y, self._now())
            self._redraw()

    def _hold_tick(self) -> bool:
        if self._builder is None or self._snapped is not None:
            return False
        if self._now() - self._hold[2] >= HOLD_MS:
            self.hold()
            return False
        return True

    def hold(self) -> bool:
        """The pen stood still at the end of the live stroke: snap it to the shape it looks like."""
        if self._builder is None or self._snapped is not None or self._builder.tool == 'highlighter':
            return False
        self._snapped = snap(self._builder.stroke())
        if self._snapped is not None:
            self._redraw()
        return self._snapped is not None

    def end(self) -> None:
        if self._lasso is not None or self._grab is not None:
            self._lasso_end()
            return
        if self._builder is not None:
            stroke = self._snapped or self._builder.finish()
            if stroke is not None and self._snapped is None and getattr(self, '_shape_tool', False):
                stroke = snap(stroke, straight=True)
            self._builder = None
            self._snapped = None
            if stroke is not None and self.anchoring is not None:
                stroke = self.anchoring(stroke)
            if stroke is not None:
                self.history.draw(stroke)
        erasing, self._erasing = self._erasing is not None, None
        self.history.commit()
        if erasing:
            self.refresh()
        else:
            self._refresh_added()
        self.emit('changed')

    def cancel(self) -> None:
        """A gesture taken back (palm, a second finger): drop the live stroke."""
        self._builder = None
        self._snapped = None
        self._erasing = None
        self._lasso = None
        self._grab = None
        self._sel['preview'] = None
        self.history.commit()
        self.refresh()

    def _lasso_begin(self, x: float, y: float) -> None:
        box = self.selection_box()
        if box is not None:
            x0, y0, x1, y1 = box
            if abs(x - x1) <= HANDLE and abs(y - y1) <= HANDLE:
                self._grab = ('resize', x, y, box)
            elif x0 - 4 <= x <= x1 + 4 and y0 - 4 <= y <= y1 + 4:
                self._grab = ('move', x, y, box)
            if self._grab is not None:
                self._sel['preview'] = affine()
                self.refresh()
                return
            self.clear_selection()
        self._lasso = [(x, y)]
        self._redraw()

    def _lasso_extend(self, x: float, y: float) -> None:
        if self._lasso is not None:
            self._lasso.append((x, y))
        else:
            kind, sx, sy, (x0, y0, x1, y1) = self._grab
            if kind == 'move':
                self._sel['preview'] = affine(dx=x - sx, dy=y - sy)
            else:  # resize about the top-left corner, along the diagonal
                dw, dh = x1 - x0, y1 - y0
                k = ((x - x0) * dw + (y - y0) * dh) / max(1.0, dw * dw + dh * dh)
                self._sel['preview'] = affine(max(0.1, k), about=(x0, y0))
            picked = self.picked
            if picked:
                self._pickables().pick_move(picked, self._sel['preview'], False)
        self._redraw()

    def _lasso_end(self) -> None:
        if self._lasso is not None:
            polygon, self._lasso = self._lasso, None
            chosen = []
            for stroke in self.layer.strokes():
                where = self.place(stroke)
                if where is None:
                    continue
                x, y, k = where
                local = [((px - x) / k, (py - y) / k) for px, py in polygon]
                if encircled(stroke, local):
                    chosen.append(stroke.id)
            picked, pickables = [], self._pickables()
            if pickables is not None and len(polygon) >= 3:
                for key, (x0, y0, x1, y1) in pickables.pick_boxes().items():
                    if inside(polygon, (x0 + x1) / 2, (y0 + y1) / 2):
                        picked.append(key)
                if picked:   # ink that moves with them is not moved twice
                    carried = set(pickables.pick_carried(picked))
                    chosen = [i for i in chosen if i not in carried]
            self.select(chosen, picked)
            return
        m, self._sel['preview'], self._grab = self._sel['preview'], None, None
        picked = self.picked
        # One undo step for the whole lasso move: the picked blocks (recorded by the app) and the strokes.
        history = self.history
        opened = history is not None and history._open is None
        if opened:
            history.begin()
        try:
            if picked:
                self._pickables().pick_move(picked, m if m is not None else affine(), True)
            if m is not None and m != affine() and self.selection:
                self.transform_selection(m)
            else:
                self.refresh()
        finally:
            if opened:
                history.commit()

    def _erase(self, a, b) -> None:
        hit = False
        for stroke in self.layer.strokes():
            if self._partner is None and not self._shows(stroke.tool):
                continue
            where = self.place(stroke)
            if where is None:
                continue
            x, y, scale = where
            la = ((a[0] - x) / scale, (a[1] - y) / scale)
            lb = ((b[0] - x) / scale, (b[1] - y) / scale)
            radius = ERASER_RADIUS / self._k() / scale
            if self.eraser == 'partial':
                pieces = erase_partial(stroke, la, lb, radius)
                if pieces is not None:
                    self.history.split(stroke.id, pieces)
                    hit = True
            elif hits(stroke, la, lb, radius):
                self.history.erase([stroke.id])
                hit = True
        if hit:
            self.refresh()


def _meets(a, b) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _inside(a, b) -> bool:
    return a[0] >= b[0] and a[1] >= b[1] and a[2] <= b[2] and a[3] <= b[3]


def _shrunk(box, view):
    """`box` less a quarter of `view`'s size on every side."""
    w, h = (view[2] - view[0]) / 4, (view[3] - view[1]) / 4
    return box[0] + w, box[1] + h, box[2] - w, box[3] - h
