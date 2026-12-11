# SPDX-License-Identifier: Apache-2.0
"""Pictures in a note, edited by hand (finger, mouse; never the pen): choose, resize from any corner with
the aspect kept, move with snap guides, turn by the handle above the top edge or with two fingers, crop.

While a hand moves a picture only its painting changes (NotePicture.live: offset, scale, turn about its
middle); the note is laid out once, when the hand lets go. Every change is one undo step in the note's ink
history (the same Undo as drawing). Apple Notes / GoodNotes / Freeform practice:

- a tap or click chooses; a thin outline, four round corner handles, a turn handle above the top edge;
- corners scale with the aspect kept (no stretching); a picture is never smaller than 48 px a side;
- a drag on the picture moves it; edges and middles snap to the page and to other pictures (Alt: no snap);
  in a Scroll note pictures sit in the text, and a move puts the picture between other paragraphs;
- turning snaps to right angles within 5 degrees and shows the angle while it turns;
- two fingers on the chosen picture twist and scale it about the fingers' middle;
- a picture and a drawing are separate things: moving, sizing, turning, nudging or duplicating a picture
  never moves, scales or removes ink, in any layout (the lasso moves ink on its own, or both together).

Undo puts back everything a step changed: the picture, every placed block (a picture moved out of running
text splits it), so the text sits exactly where it did; an insert or drop is one step with its block.
"""
from __future__ import annotations

import contextlib
import math

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Graphene, Gsk, Gtk, Pango  # noqa: E402

ACCENT = "#3d8bff"           # the selection colour of the ink canvas (lasso)
MIN_SIDE = 48.0              # view units
SNAP_PX = 6.0                # screen px
TURN_SNAP = 5.0              # degrees
HANDLE_R = 6.5               # screen px, drawn
TURN_GAP = 30.0              # screen px from the top edge to the turn handle's middle
HIT_TOUCH = 24.0             # screen px around a handle a finger takes
HIT_MOUSE = 10.0
CORNERS = {"nw": (-1, -1), "ne": (1, -1), "se": (1, 1), "sw": (-1, 1)}
CROP_ZONES = {"crop-nw": (-1, -1), "crop-ne": (1, -1), "crop-se": (1, 1), "crop-sw": (-1, 1),
              "crop-n": (0, -1), "crop-s": (0, 1), "crop-w": (-1, 0), "crop-e": (1, 0)}
CROP_MIN = 24.0              # view units


def _rgba(value: str, alpha: float | None = None) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.parse(value)
    if alpha is not None:
        rgba.alpha = alpha
    return rgba


def turn(x: float, y: float, degrees: float) -> tuple[float, float]:
    """(x, y) turned clockwise on screen (y down) by `degrees`."""
    a = math.radians(degrees)
    c, s = math.cos(a), math.sin(a)
    return x * c - y * s, x * s + y * c


def snap_angle(degrees: float, within: float = TURN_SNAP) -> float:
    """A turn in degrees [0, 360); within `within` of a right angle it settles on it."""
    degrees %= 360.0
    square = round(degrees / 90.0) * 90.0
    return square % 360.0 if abs(degrees - square) <= within else degrees


def extents(w: float, h: float, degrees: float) -> tuple[float, float]:
    """Half width and half height of the upright box around a w x h box turned by `degrees`."""
    a = math.radians(degrees)
    c, s = abs(math.cos(a)), abs(math.sin(a))
    return w / 2 * c + h / 2 * s, w / 2 * s + h / 2 * c


def corner_scale(fixed, corner, point) -> float:
    """Aspect-locked scale for a corner dragged from `corner` to `point`, `fixed` the opposite corner:
    the drag projected on the diagonal (Freeform, Keynote)."""
    dx, dy = corner[0] - fixed[0], corner[1] - fixed[1]
    px, py = point[0] - fixed[0], point[1] - fixed[1]
    length = dx * dx + dy * dy
    return (px * dx + py * dy) / length if length > 0 else 1.0


class PictureEdit:
    """One per note (NoteInk.pictures). Points are in the text view's units unless said otherwise."""

    def __init__(self, ink) -> None:
        self.ink = ink
        self.drag = None          # the hand's edit: dict (see begin)
        self.twist = None         # two fingers on the chosen picture
        self.guides = []          # snap guides to draw: ("x"|"y", at, from, to)
        self.readout = None       # text shown while turning
        self.drop = None          # Scroll: (y, x0, x1) where the moved picture goes in the text
        self.crop = None          # crop mode: {"picture", "box": crop fractions being edited}
        self.active = False       # the last change was a picture's: Ctrl+Z undoes it (cleared by typing)
        self._quiet = 0           # buffer changes made here (not typing)
        self._adding = None       # what a picture insert, drop or duplicate is putting in (adding())
        self._icon = None
        ink.page.buffer.connect("changed", self._typed)

    def _typed(self, _buffer) -> None:
        if not self._quiet and not getattr(self.page, "loading", False):
            self.active = False

    @contextlib.contextmanager
    def quiet(self):
        self._quiet += 1
        try:
            yield
        finally:
            self._quiet -= 1

    # ── geometry ──
    @property
    def page(self):
        return self.ink.page

    @property
    def zoom(self) -> float:
        return max(0.05, float(self.ink.frame.scale))

    def box(self, picture, real: bool = False):
        """(cx, cy, w, h, degrees) of `picture` as shown (`real`: without the hand's live change)."""
        line = self.page.picture_line(picture)
        if line is None:
            return None
        live = picture.live
        if real:
            picture.live = None
        try:
            return self.page.picture_box(picture, self.ink._line_dy(line))
        finally:
            picture.live = live

    def _local(self, box, x: float, y: float) -> tuple[float, float]:
        cx, cy, _w, _h, rot = box
        return turn(x - cx, y - cy, -rot)

    def _world(self, box, lx: float, ly: float) -> tuple[float, float]:
        cx, cy, _w, _h, rot = box
        x, y = turn(lx, ly, rot)
        return cx + x, cy + y

    def hit(self, x: float, y: float, touch: bool = False, chosen_only: bool = False):
        """What a press at (x, y) takes: (picture, zone) with zone "rotate", a corner ("nw", "ne", "se",
        "sw"), "move", or a crop zone while cropping; None for nothing."""
        r = (HIT_TOUCH if touch else HIT_MOUSE) / self.zoom
        if self.crop is not None:
            picture = self.crop["picture"]
            box = self.crop_box()
            if box is None:
                return None
            lx, ly = self._local(box, x, y)
            _cx, _cy, w, h, _rot = box
            best = None
            for zone, (sx, sy) in CROP_ZONES.items():
                if not (sx and sy):
                    continue
                d = math.hypot(lx - sx * w / 2, ly - sy * h / 2)
                if d <= r * 1.2 and (best is None or d < best[0]):
                    best = (d, zone)
            if best is not None:
                return picture, best[1]
            # an edge takes a press anywhere along it (Photos)
            if abs(ly) <= h / 2:
                if abs(lx + w / 2) <= r:
                    return picture, "crop-w"
                if abs(lx - w / 2) <= r:
                    return picture, "crop-e"
            if abs(lx) <= w / 2:
                if abs(ly + h / 2) <= r:
                    return picture, "crop-n"
                if abs(ly - h / 2) <= r:
                    return picture, "crop-s"
            return (picture, "crop-move") if abs(lx) <= w / 2 and abs(ly) <= h / 2 else (picture, "crop-out")
        chosen = getattr(self.page, "chosen", None)
        if chosen is not None and chosen in self.page.pictures and self.editable():
            box = self.box(chosen)
            if box is not None:
                _cx, _cy, w, h, _rot = box
                lx, ly = self._local(box, x, y)
                if math.hypot(lx, ly + h / 2 + TURN_GAP / self.zoom) <= r:
                    return chosen, "rotate"
                for zone, (sx, sy) in CORNERS.items():
                    if math.hypot(lx - sx * w / 2, ly - sy * h / 2) <= r:
                        return chosen, zone
                if abs(lx) <= w / 2 and abs(ly) <= h / 2:
                    return chosen, "move"
        if chosen_only:
            return None
        found = self.ink._picture_at(x, y)
        return (found[0], "move") if found is not None else None

    def editable(self) -> bool:
        return bool(self.page.view.get_editable())

    def cursor(self, zone: str | None) -> str | None:
        if zone is None:
            return None
        if zone in ("nw", "se", "crop-nw", "crop-se"):
            return "nwse-resize"
        if zone in ("ne", "sw", "crop-ne", "crop-sw"):
            return "nesw-resize"
        if zone in ("crop-n", "crop-s"):
            return "ns-resize"
        if zone in ("crop-w", "crop-e"):
            return "ew-resize"
        if zone == "rotate":
            return "grab"
        if zone in ("crop-move", "crop-out"):
            return "default"
        return "move"

    # ── one hand: begin, follow, let go ──
    def begin(self, picture, zone: str, x: float, y: float) -> None:
        if zone.startswith("crop"):
            self.drag = {"picture": picture, "zone": zone, "start": (x, y), "crop0": self.crop["box"],
                         "moved": False}
            return
        self.page.choose_picture(picture, show_bar=False)
        box = self.box(picture, real=True)
        if box is None:
            self.drag = None
            return
        self.drag = {"picture": picture, "zone": zone, "start": (x, y), "box": box, "moved": False}
        if zone == "rotate":
            cx, cy = box[:2]
            self.drag["angle"] = math.degrees(math.atan2(y - cy, x - cx))
        elif zone in CORNERS:
            sx, sy = CORNERS[zone]
            _cx, _cy, w, h, _rot = box
            self.drag["corner"] = self._world(box, sx * w / 2, sy * h / 2)
            self.drag["fixed"] = self._world(box, -sx * w / 2, -sy * h / 2)
        elif zone == "move" and self.ink.frame.layout != "scroll":
            self.drag["targets"] = self._snap_targets(picture, box)

    def update(self, x: float, y: float, alt: bool = False) -> None:
        d = self.drag
        if d is None:
            return
        picture, zone = d["picture"], d["zone"]
        dx, dy = x - d["start"][0], y - d["start"][1]
        if not d["moved"] and math.hypot(dx, dy) * self.zoom < 3:
            return
        d["moved"] = True
        if zone.startswith("crop"):
            self._crop_drag(dx, dy)
            return
        cx, cy, w, h, rot = d["box"]
        self.guides, self.readout, self.drop = [], None, None
        if zone == "move":
            if self.ink.frame.layout == "scroll":
                self._set_live(picture, cx + dx, cy + dy, w, rot)
                self.drop = self._drop_line(picture, cy + dy)
            else:
                ox, oy = (0.0, 0.0) if alt else self._snap(d, cx + dx, cy + dy, w, h, rot)
                self._set_live(picture, cx + dx + ox, cy + dy + oy, w, rot)
        elif zone in CORNERS:
            fixed, corner = d["fixed"], d["corner"]
            k = corner_scale(fixed, corner, (corner[0] + dx, corner[1] + dy))
            k = max(k, MIN_SIDE / max(1.0, min(w, h)), 0.01)
            most = self.page.picture_room(picture, most=True) if self.ink.frame.layout != "scroll" else None
            most = most or self.page.picture_room(picture) or 4000.0
            k = min(k, max(most, MIN_SIDE) / w)
            mx, my = (fixed[0] + corner[0]) / 2, (fixed[1] + corner[1]) / 2
            ncx, ncy = fixed[0] + (mx - fixed[0]) * k, fixed[1] + (my - fixed[1]) * k
            if self.ink.frame.layout == "scroll":
                ncx, ncy = cx - w / 2 + w * k / 2, cy - h / 2 + h * k / 2   # the text keeps its top left
            self._set_live(picture, ncx, ncy, w * k, rot)
        elif zone == "rotate":
            now = math.degrees(math.atan2(y - cy, x - cx))
            angle = snap_angle(rot + now - d["angle"])
            self._set_live(picture, cx, cy, w, angle)
            self.readout = f"{round(angle) % 360}°"
        self.ink.frame.queue_draw()

    def end(self) -> bool:
        """The hand let go: lay the change out once, as one undo step. True when something changed."""
        d, self.drag = self.drag, None
        self.guides, self.readout = [], None
        drop, self.drop = self.drop, None
        if d is None:
            return False
        if d["zone"].startswith("crop"):
            self.ink.frame.queue_draw()
            self.page.on_chosen()                    # the bar: Reset shows once the crop differs
            return False
        picture = d["picture"]
        if not d["moved"] or picture.live is None:
            picture.live = None
            self.ink.frame.queue_draw()
            return False
        return self.commit(picture, d["zone"], drop)

    def cancel(self) -> None:
        d, self.drag, self.twist = self.drag, None, None
        self.guides, self.readout, self.drop = [], None, None
        if d is not None and "picture" in d:
            d["picture"].live = None
        self.ink.frame.queue_draw()

    # ── two fingers ──
    def twist_begin(self, p1, p2) -> bool:
        """Two fingers (view points) on the chosen picture: it turns and scales with them."""
        chosen = getattr(self.page, "chosen", None)
        if chosen is None or self.crop is not None or not self.editable():
            return False
        if self.drag is not None:
            self.drag = None
        self.guides, self.readout, self.drop = [], None, None
        shown = self.box(chosen)
        if shown is None:
            return False
        self.twist = {"picture": chosen, "box": shown, "p": (p1, p2)}
        return True

    def twist_update(self, p1, p2) -> None:
        t = self.twist
        if t is None:
            return
        (a1, a2), (cx, cy, w, h, rot) = t["p"], t["box"]
        d0 = math.hypot(a2[0] - a1[0], a2[1] - a1[1])
        d1 = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if d0 < 1:
            return
        k = max(d1 / d0, MIN_SIDE / max(1.0, min(w, h)))
        k = min(k, 4000.0 / w)
        spin = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]) - math.atan2(a2[1] - a1[1], a2[0] - a1[0]))
        angle = snap_angle(rot + spin)
        spin = angle - rot
        m0 = ((a1[0] + a2[0]) / 2, (a1[1] + a2[1]) / 2)
        m1 = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
        ox, oy = turn((cx - m0[0]) * k, (cy - m0[1]) * k, spin)    # the point under the fingers stays there
        self._set_live(t["picture"], m1[0] + ox, m1[1] + oy, w * k, angle % 360.0)
        self.readout = f"{round(angle) % 360}°"
        self.ink.frame.queue_draw()

    def twist_end(self) -> bool:
        t, self.twist = self.twist, None
        self.readout = None
        if t is None:
            return False
        picture = t["picture"]
        if picture.live is None:
            return False
        return self.commit(picture, "twist", None)

    # ── live painting ──
    def _set_live(self, picture, cx: float, cy: float, w: float, rot: float) -> None:
        real = self.box(picture, real=True)
        if real is None:
            return
        rx, ry, rw, _rh, _rrot = real
        picture.live = {"dx": cx - rx, "dy": cy - ry, "k": w / rw if rw else 1.0, "rot": rot}

    # ── snapping ──
    def _snap_targets(self, picture, box):
        """Lines a moving picture's edges and middle snap to: ([(x, y0, y1)], [(y, x0, x1)])."""
        xs, ys = [], []
        frame = self.ink.frame
        if frame.layout == "pages":
            from .notes_ink import PAGE_MARGIN, PAPER_SIZES
            pw, ph = PAPER_SIZES.get(frame.size, PAPER_SIZES["a4"])
            pitch = frame.pitch()
            page = max(0, int((box[1] + PAGE_MARGIN) // pitch))
            top = page * pitch - PAGE_MARGIN
            for x in (-PAGE_MARGIN, 0.0, pw / 2 - PAGE_MARGIN, pw - 2 * PAGE_MARGIN, pw - PAGE_MARGIN):
                xs.append((x, top, top + ph))
            for y in (top, top + PAGE_MARGIN, top + ph / 2, top + ph - PAGE_MARGIN, top + ph):
                ys.append((y, -PAGE_MARGIN, pw - PAGE_MARGIN))
        for other in self.page.pictures:
            if other is picture:
                continue
            b = self.box(other, real=True)
            if b is None:
                continue
            ex, ey = extents(b[2], b[3], b[4])
            for x in (b[0] - ex, b[0], b[0] + ex):
                xs.append((x, b[1] - ey, b[1] + ey))
            for y in (b[1] - ey, b[1], b[1] + ey):
                ys.append((y, b[0] - ex, b[0] + ex))
        return xs, ys

    def _snap(self, d, cx: float, cy: float, w: float, h: float, rot: float) -> tuple[float, float]:
        xs, ys = d.get("targets") or ([], [])
        ex, ey = extents(w, h, rot)
        reach = SNAP_PX / self.zoom
        shift = [0.0, 0.0]
        for axis, lines, middle, half in ((0, xs, cx, ex), (1, ys, cy, ey)):
            best = None
            for at, lo, hi in lines:
                for edge in (middle - half, middle, middle + half):
                    gap = at - edge
                    if abs(gap) <= reach and (best is None or abs(gap) < abs(best[0])):
                        best = (gap, at, lo, hi)
            if best is not None:
                shift[axis] = best[0]
                gap, at, lo, hi = best
                if axis == 0:
                    y0, y1 = min(lo, cy - ey), max(hi, cy + ey)
                    self.guides.append(("x", at, y0, y1))
                else:
                    x0, x1 = min(lo, cx - ex), max(hi, cx + ex)
                    self.guides.append(("y", at, x0, x1))
        return shift[0], shift[1]

    # ── Scroll: a move puts the picture between paragraphs ──
    def _drop_line(self, picture, y: float):
        """(line, y) of the paragraph the picture goes before, its middle at text y `y`."""
        view, buffer = self.page.view, self.page.buffer
        bx, by = view.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, 0, int(y))
        found = view.get_line_at_y(by)
        it = found[0] if isinstance(found, tuple) else found
        top, height = view.get_line_yrange(it)
        line = it.get_line() + (1 if by > top + height / 2 else 0)
        line = min(line, buffer.get_line_count())
        if line < buffer.get_line_count():
            start = buffer.get_iter_at_line(line)
            start = start[1] if isinstance(start, tuple) else start
            at = view.get_line_yrange(start)[0]
        else:
            at = top + height
        own = self.page.picture_line(picture)
        if own is not None and line in (own, own + 1):
            return None
        _x, wy = view.buffer_to_window_coords(Gtk.TextWindowType.WIDGET, 0, at)
        return line, float(wy)

    # ── committing ──
    def state(self, picture) -> dict:
        """What undo needs to put `picture` back as it is."""
        place = None
        line = self.page.picture_line(picture)
        if self.ink.frame.layout != "scroll" and line is not None:
            place = next(((x, y, w) for first, x, y, w in self.ink.blocks() if first == line), None)
        return {"width": picture.width, "rotation": picture.rotation, "z": picture.z, "flip": picture.flip,
                "border": picture.border, "shadow": picture.shadow, "rounding": picture.rounding,
                "crop": picture.crop, "name": picture.name, "place": place, "places": self.places()}

    def places(self) -> tuple:
        """Every placed block (Pages/Canvas), as undo puts them back: a picture moved out of running text
        splits it into blocks of its own, and the text after it may move with it."""
        if self.ink.frame.layout == "scroll" or not hasattr(self.page, "place_blocks"):
            return ()
        return tuple(self.page.place_blocks())

    def put_places(self, places: tuple, base: tuple | None = None) -> None:
        """The placed blocks as `places()` gave them (the text's lines are as they were then). With `base`
        (the other side of the step) only the blocks the step changed are put back: a block moved since by
        other means stays where it is."""
        if self.ink.frame.layout == "scroll" or not hasattr(self.page, "place_blocks"):
            return
        current = {b[0]: tuple(b) for b in self.page.place_blocks()}
        want = {b[0]: tuple(b) for b in places}
        if base is not None:
            old = {b[0]: tuple(b) for b in base}
            target = dict(current)
            for line in set(want) | set(old):
                if want.get(line) != old.get(line):
                    if line in want:
                        target[line] = want[line]
                    else:
                        target.pop(line, None)
            want = target
        if want == current:
            return
        places = [want[line] for line in sorted(want)]
        buffer = self.page.buffer
        for mark, *_rest in self.page.places:
            if not mark.get_deleted():
                buffer.delete_mark(mark)
        self.page.places = []
        for line, x, y, w in places:
            if line < buffer.get_line_count():
                self.page.add_place(line, x, y, w)
        self.ink.relayout()

    def ordinal(self, picture) -> int:
        return self.ordered().index(picture)

    def ordered(self) -> list:
        def where(p):
            found = self.page._anchor_iter(p.anchor) if p.anchor is not None else None
            return found.get_offset() if found is not None else 1 << 30
        return sorted(self.page.pictures, key=where)

    def apply_state(self, picture, state: dict, base: tuple | None = None) -> None:
        reload = (state["name"], state["crop"]) != (picture.name, picture.crop)
        picture.width = state["width"]
        picture.rotation = state["rotation"]
        picture.z = state["z"]
        picture.flip, picture.border = state["flip"], state["border"]
        picture.shadow, picture.rounding = state["shadow"], state["rounding"]
        self._renamed(picture, state["name"])
        picture.name, picture.crop = state["name"], state["crop"]
        picture.live = None
        if reload:
            picture.load()
        picture.set_rotation(picture.rotation)
        picture.fit()
        place = state.get("place")
        line = self.page.picture_line(picture)
        if "places" in state:
            self.put_places(state["places"], base)
        elif place is not None and line is not None:
            self.page.add_place(line, *place)
            self.ink.relayout()
        self._changed()

    def record(self, picture, before: dict) -> None:
        """One undo step: `picture` from `before` to how it is now."""
        after = self.state(picture)
        if after == before:
            return
        n = self.ordinal(picture)

        def put(state, other):
            pictures = self.ordered()
            if n < len(pictures):
                self.apply_state(pictures[n], state, other.get("places"))
        self._record(lambda: put(before, after), lambda: put(after, before))

    def _record(self, undo, redo) -> None:
        history = getattr(self.ink.over, "history", None)
        if history is None:
            return
        def quietly(fn):
            def run():
                with self.quiet():
                    fn()
            return run
        history.record(quietly(undo), quietly(redo))
        self.active = True

    def _changed(self) -> None:
        self.page.changed()
        self.ink.on_changed()
        self.ink.frame.queue_draw()

    def commit(self, picture, zone: str, drop) -> bool:
        live, picture.live = picture.live, None
        before = self.state(picture)
        real = self.box(picture, real=True)
        if real is None:
            return False
        rx, ry, rw, rh, rrot = real
        cx, cy = rx + live.get("dx", 0.0), ry + live.get("dy", 0.0)
        k, rot = live.get("k", 1.0), live.get("rot", rrot)
        if self.ink.frame.layout == "scroll":
            if zone == "move":
                if drop is not None:
                    self.move_in_text(picture, drop[0])
                self.ink.frame.queue_draw()
                return drop is not None
            cx, cy = rx, ry          # the text decides where it sits
        if abs(k - 1.0) > 1e-3:
            picture.width = int(round(max(MIN_SIDE, rw * k)))
            picture.fit()
            if self.ink.frame.layout != "scroll":
                self.ink.picture_resized(picture)
        if abs((rot - rrot + 180) % 360 - 180) > 1e-3:
            picture.set_rotation(rot)
        if self.ink.frame.layout != "scroll" and (abs(cx - rx) > 0.25 or abs(cy - ry) > 0.25 or abs(k - 1) > 1e-3):
            self.place_centre(picture, real, cx, cy, rw * k, rh * k)
        self.record_from(picture, before)
        return True

    def nudge(self, picture, dx: float, dy: float) -> bool:
        """Pages/Canvas, an arrow key: move `picture` by (dx, dy) in the note's units, its block going along
        (never the ink), as one undo step (Freeform). Scroll: the text decides where it sits."""
        if self.ink.frame.layout == "scroll" or self.crop is not None or self.drag is not None:
            return False
        real = self.box(picture, real=True)
        if real is None:
            return False
        before = self.state(picture)
        rx, ry, rw, rh, _rot = real
        self.place_centre(picture, real, rx + dx, ry + dy, rw, rh)
        self.record_from(picture, before)
        return True

    def record_from(self, picture, before) -> None:
        self.record(picture, before)
        self._changed()

    def place_centre(self, picture, real, cx: float, cy: float, w: float, h: float) -> None:
        """Pages/Canvas: move the picture's own block so the picture's middle is at (cx, cy)."""
        own = self.ink._own_block(picture)
        if own is None:
            return
        index, bx, by = own
        rx, ry, rw, rh, _rot = real
        ox, oy = rx - rw / 2 - bx, ry - rh / 2 - by            # the picture's place in its block
        self.ink.move_block(index, cx - w / 2 - ox, cy - h / 2 - oy, grid=False, carry_ink=False)

    # ── the bar's commands (one undo step each) ──
    def change(self, picture, **fields) -> None:
        before = self.state(picture)
        reload = "crop" in fields or "name" in fields
        if "name" in fields:
            self._renamed(picture, fields["name"])
        for key, value in fields.items():
            setattr(picture, key, value)
        if reload:
            picture.load()
        if "rotation" in fields:
            picture.set_rotation(picture.rotation)
        picture.fit()
        self.record_from(picture, before)

    def _renamed(self, picture, name) -> None:
        """Another image in the picture's place: the old one is one the person removed (the editor's record)."""
        if picture.name and name != picture.name:
            self.page.removed[("image", str(picture.name))] += 1

    def rotate_quarter(self, picture) -> None:
        self.change(picture, rotation=(int(round(picture.rotation / 90.0)) * 90 + 90) % 360)

    def flip(self, picture) -> None:
        self.change(picture, flip=not picture.flip)

    def replace(self, picture, name: str) -> None:
        """Another image in the same place, as wide and as turned; the crop belonged to the old image."""
        width = picture.width or int(round(picture.frame.get_width())) or 0
        self.change(picture, name=name, crop=None, width=width)

    def delete(self, picture) -> None:
        if not self.editable():
            return
        n, state = self.ordinal(picture), self.state(picture)
        found = self.page._anchor_iter(picture.anchor) if picture.anchor else None
        if found is None:
            return
        offset = found.get_offset()
        with self.quiet():
            self.page.delete_picture(picture)
        gone = self.places()

        def undo():
            again = self.insert_at(offset, state)
            self.put_places(state["places"], gone)
            if again is not None:
                self.page.choose_picture(again, show_bar=False)

        def redo():
            pictures = self.ordered()
            if n < len(pictures):
                self.page.delete_picture(pictures[n])
        self._changed()
        self._record(undo, redo)

    @contextlib.contextmanager
    def adding(self):
        """Everything a picture insert, drop or duplicate puts in the note, as one undo step: undo takes out
        exactly the text and pictures it added and puts the blocks back as they were; redo adds them again.
        Nested, the outer one records. A gesture that also deleted text (a selection replaced) is left to
        the text's own undo."""
        if self._adding is not None or getattr(self.page, "loading", False):
            yield
            return
        buffer = self.page.buffer
        rec = self._adding = {"edits": [], "places": self.places(), "pictures": list(self.page.pictures)}
        ids = [buffer.connect("insert-text", lambda _b, it, text, _n: rec["edits"].append(("text", it.get_offset(), text))),
               buffer.connect("insert-child-anchor", lambda _b, it, a: rec["edits"].append(("anchor", it.get_offset(), a))),
               buffer.connect("delete-range", lambda _b, a, _e: rec["edits"].append(("gone", a.get_offset(), None)))]
        try:
            yield
        finally:
            for handler in ids:
                buffer.disconnect(handler)
            self._adding = None
        new = {p.anchor: p for p in self.page.pictures if p not in rec["pictures"] and p.anchor is not None}
        if not new or any(kind == "gone" for kind, _at, _v in rec["edits"]):
            return
        edits = []
        for kind, at, value in rec["edits"]:
            if kind == "anchor":
                if value not in new:
                    return                               # a recording or file card: not ours to redo
                picture = new[value]
                line = self.page.picture_line(picture)
                value = (dict(self.state(picture)), self.page.block_of_line(line) if line is not None else None)
            edits.append((kind, at, value))
        before, after = rec["places"], self.places()

        def undo():
            self.page.choose_picture(None)
            for kind, at, _value in reversed(edits):
                start = buffer.get_iter_at_offset(at)
                end = buffer.get_iter_at_offset(at + (len(_value) if kind == "text" else 1))
                if kind == "anchor":
                    for picture in [p for p in self.page.pictures if p.anchor is not None
                                    and (found := self.page._anchor_iter(p.anchor)) is not None
                                    and found.get_offset() == at]:
                        self.page.pictures.remove(picture)
                        self.page.removed[("image", str(picture.name))] += 1   # the person's undo
                buffer.delete(start, end)
            self.put_places(before, after)
            self._changed()

        def redo():
            added = None
            for kind, at, value in edits:
                where = buffer.get_iter_at_offset(at)
                if kind == "text":
                    buffer.insert(where, value)
                    continue
                state, block = value
                look = {k: state[k] for k in ("rotation", "z", "flip", "border", "shadow", "rounding", "crop")}
                self.page._place_picture(where, state["name"], state["width"], **look)
                added = self.page.pictures[-1]
                line = self.page.picture_line(added)
                if block is not None and line is not None:
                    self.page.set_line_block(line, block)
            self.put_places(after, before)
            self._changed()
            if added is not None:
                self.page.choose_picture(added, show_bar=False)
        self._record(undo, redo)

    def insert_at(self, offset: int, state: dict):
        """A picture back at text `offset` (a line start), in its own paragraph, as `state` says."""
        with self.quiet():
            return self._insert_at(offset, state)

    def _insert_at(self, offset: int, state: dict):
        buffer = self.page.buffer
        at = buffer.get_iter_at_offset(min(offset, buffer.get_char_count()))
        if not at.starts_line():
            buffer.insert(at, "\n")
            at = buffer.get_iter_at_offset(min(offset + 1, buffer.get_char_count()))
            offset += 1
        look = {k: state[k] for k in ("rotation", "z", "flip", "border", "shadow", "rounding", "crop")}
        anchor = self.page._place_picture(at, state["name"], state["width"], **look)
        after = buffer.get_iter_at_child_anchor(anchor)
        after.forward_char()
        if not after.ends_line() or after.is_end():
            buffer.insert(after, "\n")              # a picture sits on a line of its own
        picture = self.page.pictures[-1]
        line = self.page.picture_line(picture)
        if state.get("place") is not None and line is not None and self.ink.frame.layout != "scroll":
            self.page.add_place(line, *state["place"])
            self.ink.relayout()
        self._changed()
        return picture

    def duplicate(self, picture):
        """A copy: beside the original on a sheet (a little lower and to the right), after it in Scroll.
        One undo step (adding)."""
        if not self.editable():
            return None
        with self.quiet():
            with self.adding():
                copy = self._duplicate(picture)
            if copy is not None:
                self.page.choose_picture(copy, show_bar=False)
            return copy

    def _duplicate(self, picture):
        state = dict(self.state(picture))
        line = self.page.picture_line(picture)
        if line is None:
            return None
        buffer = self.page.buffer
        if self.ink.frame.layout == "scroll" or state["place"] is None:
            after = buffer.get_iter_at_line(line + 1)
            after = after[1] if isinstance(after, tuple) else after
            if after.get_line() == line:      # the last line: a new one after it
                end = buffer.get_end_iter()
                buffer.insert(end, "\n")
                after = buffer.get_end_iter()
            offset = after.get_offset()
            state["place"] = None if self.ink.frame.layout == "scroll" else state["place"]
        else:
            end = buffer.get_end_iter()
            if not end.starts_line():
                buffer.insert(end, "\n")
            offset = buffer.get_end_iter().get_offset()
            x, y, w = state["place"]
            state["place"] = (x + 24.0, y + 24.0, w)
        return self.insert_at(offset, state)

    def move_in_text(self, picture, line: int):
        """Scroll: the picture's paragraph goes before paragraph `line` (one undo step)."""
        with self.quiet():
            return self._move_in_text(picture, line)

    def _move_in_text(self, picture, line: int):
        buffer = self.page.buffer
        own = self.page.picture_line(picture)
        if own is None:
            return None
        state, n_before = self.state(picture), self.ordinal(picture)

        def line_mark(n):
            it = buffer.get_iter_at_line(n) if n < buffer.get_line_count() else buffer.get_end_iter()
            it = it[1] if isinstance(it, tuple) else it
            if it.get_line() != n:
                it = buffer.get_end_iter()
            return buffer.create_mark(None, it, True)
        home = line_mark(own + 1)                 # what followed the picture: undo puts it back before that
        target = line_mark(line)
        self.page.delete_picture(picture)
        moved = self.insert_at(buffer.get_iter_at_mark(target).get_offset(), state)
        buffer.delete_mark(target)
        if moved is None:
            return None
        n_after = self.ordinal(moved)
        dest = line_mark(self.page.picture_line(moved) + 1)

        def undo():
            pictures = self.ordered()
            if n_after < len(pictures):
                self._move_to_mark(pictures[n_after], home, state)

        def redo():
            pictures = self.ordered()
            if n_before < len(pictures):
                self._move_to_mark(pictures[n_before], dest, state)
        self._record(undo, redo)
        self.page.choose_picture(moved, show_bar=False)
        return moved

    def _move_to_mark(self, picture, mark, state: dict) -> None:
        if mark.get_deleted():
            return
        self.page.delete_picture(picture)
        again = self.insert_at(self.page.buffer.get_iter_at_mark(mark).get_offset(), state)
        if again is not None:
            self.page.choose_picture(again, show_bar=False)

    # ── crop ──
    def crop_begin(self, picture) -> None:
        self.crop = {"picture": picture, "box": picture.crop or (0.0, 0.0, 1.0, 1.0)}
        self.page.choose_picture(picture, show_bar=False)
        self.ink.frame.queue_draw()

    def crop_full(self):
        """The whole image's box while cropping (cx, cy, w, h, degrees): where it would be uncropped."""
        c = self.crop
        if c is None:
            return None
        picture = c["picture"]
        box = self.box(picture, real=True)
        if box is None:
            return None
        cx, cy, w, h, rot = box
        x0, y0, x1, y1 = picture.crop or (0.0, 0.0, 1.0, 1.0)
        fw, fh = w / (x1 - x0), h / (y1 - y0)
        # shown (mirrored) fractions of the current crop's middle
        mx = (x0 + x1) / 2 if not picture.flip else 1 - (x0 + x1) / 2
        my = (y0 + y1) / 2
        ox, oy = turn((0.5 - mx) * fw, (0.5 - my) * fh, rot)
        return cx + ox, cy + oy, fw, fh, rot

    def _shown(self, box):
        """Crop fractions of the image (x0, y0, x1, y1) as shown (mirrored when the picture is)."""
        x0, y0, x1, y1 = box
        return (1 - x1, y0, 1 - x0, y1) if self.crop["picture"].flip else box

    def crop_box(self):
        """The crop being edited, as a box (cx, cy, w, h, degrees)."""
        full = self.crop_full()
        if full is None:
            return None
        fx, fy, fw, fh, rot = full
        x0, y0, x1, y1 = self._shown(self.crop["box"])
        ox, oy = turn(((x0 + x1) / 2 - 0.5) * fw, ((y0 + y1) / 2 - 0.5) * fh, rot)
        return fx + ox, fy + oy, (x1 - x0) * fw, (y1 - y0) * fh, rot

    def _crop_drag(self, dx: float, dy: float) -> None:
        d = self.drag
        zone = d["zone"]
        full = self.crop_full()
        if full is None or zone not in CROP_ZONES:
            return
        _fx, _fy, fw, fh, rot = full
        lx, ly = turn(dx, dy, -rot)
        x0, y0, x1, y1 = self._shown(d["crop0"])
        sx, sy = CROP_ZONES[zone]
        mx, my = CROP_MIN / fw, CROP_MIN / fh
        if sx < 0:
            x0 = min(max(0.0, x0 + lx / fw), x1 - mx)
        elif sx > 0:
            x1 = max(min(1.0, x1 + lx / fw), x0 + mx)
        if sy < 0:
            y0 = min(max(0.0, y0 + ly / fh), y1 - my)
        elif sy > 0:
            y1 = max(min(1.0, y1 + ly / fh), y0 + my)
        self.crop["box"] = self._shown((x0, y0, x1, y1))     # mirroring is its own inverse
        self.ink.frame.queue_draw()

    def crop_apply(self) -> None:
        c, self.crop = self.crop, None
        if c is None:
            return
        picture = c["picture"]
        new = c["box"]
        old = picture.crop or (0.0, 0.0, 1.0, 1.0)
        if all(abs(a - b) < 1e-4 for a, b in zip(new, old)):
            self.ink.frame.queue_draw()
            return
        before = self.state(picture)
        real = self.box(picture, real=True)
        full = None
        if real is not None:
            self.crop = c
            full = self.crop_full()
            target = self.crop_box()
            self.crop = None
        shown_w = picture.frame.get_width() or 0
        width = int(round(shown_w * (new[2] - new[0]) / (old[2] - old[0]))) if shown_w else 0
        picture.crop = None if new == (0.0, 0.0, 1.0, 1.0) else tuple(new)
        picture.width = max(int(MIN_SIDE), width) if width else 0
        picture.load()
        if self.ink.frame.layout != "scroll" and real is not None and full is not None:
            self.ink.picture_resized(picture)
            self.place_centre(picture, real, target[0], target[1], target[2], target[3])
        self.record_from(picture, before)

    def crop_cancel(self) -> None:
        self.crop = None
        self.drag = None
        self.ink.frame.queue_draw()

    # ── painting (the note's frame, frame px) ──
    def paint(self, snapshot) -> None:
        if self.ink.tools_shown():
            return                                     # drawing: pictures are paper to write on
        if self.crop is not None:
            self._paint_crop(snapshot)
            return
        chosen = getattr(self.page, "chosen", None)
        if chosen is None or chosen not in self.page.pictures or not chosen.frame.has_css_class("painted"):
            return
        frame = self.ink.frame
        ox, oy = frame.offset
        z = self.zoom

        def at(x, y):
            return frame.from_sheet(x + ox, y + oy)

        accent = _rgba(ACCENT)
        for kind, where, lo, hi in self.guides:
            a = at(where, lo) if kind == "x" else at(lo, where)
            b = at(where, hi) if kind == "x" else at(hi, where)
            r = (Graphene.Rect().init(a[0] - 0.5, a[1], 1, b[1] - a[1]) if kind == "x"
                 else Graphene.Rect().init(a[0], a[1] - 0.5, b[0] - a[0], 1))
            snapshot.append_color(_rgba("#ff3b8d"), r)
        if self.drop is not None:
            _line, y = self.drop
            vx0, _ = at(0, 0)
            vx1, _ = at(self.page.view.get_width(), 0)
            _x, fy = at(0, y)
            rounded = Gsk.RoundedRect()
            rounded.init_from_rect(Graphene.Rect().init(vx0, fy - 1.5, vx1 - vx0, 3), 1.5)
            snapshot.push_rounded_clip(rounded)
            snapshot.append_color(accent, Graphene.Rect().init(vx0, fy - 1.5, vx1 - vx0, 3))
            snapshot.pop()
        if not self.editable():
            return
        box = self.box(chosen)
        if box is None:
            return
        cx, cy, w, h, rot = box
        fx, fy = at(cx, cy)
        sw, sh = w * z, h * z
        snapshot.save()
        snapshot.translate(Graphene.Point().init(fx, fy))
        if rot:
            snapshot.rotate(rot)
        outline = Gsk.RoundedRect()
        outline.init_from_rect(Graphene.Rect().init(-sw / 2 - 1, -sh / 2 - 1, sw + 2, sh + 2), 0)
        snapshot.append_border(outline, [1.5] * 4, [accent] * 4)
        # the turn handle on a short stem above the top edge
        stem_top = -sh / 2 - TURN_GAP
        snapshot.append_color(accent, Graphene.Rect().init(-0.75, stem_top, 1.5, TURN_GAP))
        self._dot(snapshot, 0, stem_top, 9.0, accent, icon=True)
        for sx, sy in CORNERS.values():
            self._dot(snapshot, sx * (sw / 2 + 1), sy * (sh / 2 + 1), HANDLE_R, accent)
        snapshot.restore()
        if self.readout:
            top = min(turn(sx * sw / 2, sy * sh / 2, rot)[1] for sx, sy in CORNERS.values())
            self._pill(snapshot, fx, fy + min(top, turn(0, -sh / 2 - TURN_GAP, rot)[1]) - 26, self.readout)

    def _dot(self, snapshot, x: float, y: float, r: float, accent, icon: bool = False) -> None:
        shadow = Gsk.RoundedRect()
        shadow.init_from_rect(Graphene.Rect().init(x - r, y - r, 2 * r, 2 * r), r)
        snapshot.append_outset_shadow(shadow, _rgba("#000000", 0.25), 0, 1, 0, 3)
        snapshot.push_rounded_clip(shadow)
        snapshot.append_color(accent if icon else _rgba("#ffffff"), Graphene.Rect().init(x - r, y - r, 2 * r, 2 * r))
        snapshot.pop()
        if not icon:
            snapshot.append_border(shadow, [1.5] * 4, [accent] * 4)
            return
        paintable = self._turn_icon()
        if paintable is not None:
            size = 12.0
            snapshot.save()
            snapshot.translate(Graphene.Point().init(x - size / 2, y - size / 2))
            try:
                paintable.snapshot_symbolic(snapshot, size, size, [_rgba("#ffffff")])
            except (AttributeError, TypeError):
                paintable.snapshot(snapshot, size, size)
            snapshot.restore()

    def _turn_icon(self):
        if self._icon is None:
            try:
                theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
                self._icon = theme.lookup_icon("lumaui-rotate-cw-symbolic", None, 12,
                                               max(1, self.ink.frame.get_scale_factor()),
                                               Gtk.TextDirection.NONE, 0)
            except Exception:   # noqa: BLE001 - no icon: a plain handle
                self._icon = False
        return self._icon or None

    def _pill(self, snapshot, x: float, y: float, text: str) -> None:
        layout = self.ink.frame.create_pango_layout(text)
        layout.set_font_description(Pango.FontDescription.from_string("Figtree Semi-Bold 11"))
        tw, th = layout.get_pixel_size()
        w, h = tw + 16, th + 8
        rect = Graphene.Rect().init(x - w / 2, y - h / 2, w, h)
        rounded = Gsk.RoundedRect()
        rounded.init_from_rect(rect, h / 2)
        snapshot.push_rounded_clip(rounded)
        snapshot.append_color(_rgba("#1c1d21", 0.86), rect)
        snapshot.pop()
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x - tw / 2, y - th / 2))
        snapshot.append_layout(layout, _rgba("#ffffff"))
        snapshot.restore()

    def _paint_crop(self, snapshot) -> None:
        c = self.crop
        picture = c["picture"]
        full, box = self.crop_full(), self.crop_box()
        if full is None or box is None or picture.texture is None:
            return
        frame = self.ink.frame
        ox, oy = frame.offset
        z = self.zoom
        fx, fy, fw, fh, rot = full
        cx, cy = frame.from_sheet(fx + ox, fy + oy)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(cx, cy))
        if rot:
            snapshot.rotate(rot)
        W, H = fw * z, fh * z
        rect = Graphene.Rect().init(-W / 2, -H / 2, W, H)
        if picture.flip:
            snapshot.save()
            snapshot.scale(-1, 1)
        snapshot.append_scaled_texture(picture.texture, Gsk.ScalingFilter.TRILINEAR, rect)
        if picture.flip:
            snapshot.restore()
        x0, y0, x1, y1 = self._shown(c["box"])
        keep = Graphene.Rect().init(-W / 2 + x0 * W, -H / 2 + y0 * H, (x1 - x0) * W, (y1 - y0) * H)
        dim = _rgba("#000000", 0.55)
        for r in (Graphene.Rect().init(-W / 2, -H / 2, W, y0 * H),
                  Graphene.Rect().init(-W / 2, -H / 2 + y1 * H, W, (1 - y1) * H),
                  Graphene.Rect().init(-W / 2, -H / 2 + y0 * H, x0 * W, (y1 - y0) * H),
                  Graphene.Rect().init(-W / 2 + x1 * W, -H / 2 + y0 * H, (1 - x1) * W, (y1 - y0) * H)):
            if r.get_width() > 0 and r.get_height() > 0:
                snapshot.append_color(dim, r)
        white = _rgba("#ffffff")
        frame_rect = Gsk.RoundedRect()
        frame_rect.init_from_rect(keep, 0)
        snapshot.append_border(frame_rect, [1.0] * 4, [white] * 4)
        # thirds, then the corner brackets and edge bars
        thin = _rgba("#ffffff", 0.45)
        for n in (1, 2):
            snapshot.append_color(thin, Graphene.Rect().init(keep.get_x() + keep.get_width() * n / 3, keep.get_y(),
                                                             0.75, keep.get_height()))
            snapshot.append_color(thin, Graphene.Rect().init(keep.get_x(), keep.get_y() + keep.get_height() * n / 3,
                                                             keep.get_width(), 0.75))
        kx, ky, kw, kh = keep.get_x(), keep.get_y(), keep.get_width(), keep.get_height()
        arm, t = min(22.0, kw / 3, kh / 3), 4.0
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            x = kx if sx < 0 else kx + kw
            y = ky if sy < 0 else ky + kh
            hx, hy = (x - t if sx < 0 else x + t - arm), (y - t if sy < 0 else y)
            vx, vy = (x - t if sx < 0 else x), (y - t if sy < 0 else y + t - arm)
            snapshot.append_color(white, Graphene.Rect().init(hx, hy, arm, t))
            snapshot.append_color(white, Graphene.Rect().init(vx, vy, t, arm))
        bar = min(28.0, kw / 4)
        snapshot.append_color(white, Graphene.Rect().init(kx + kw / 2 - bar / 2, ky - t, bar, t))
        snapshot.append_color(white, Graphene.Rect().init(kx + kw / 2 - bar / 2, ky + kh, bar, t))
        bar = min(28.0, kh / 4)
        snapshot.append_color(white, Graphene.Rect().init(kx - t, ky + kh / 2 - bar / 2, t, bar))
        snapshot.append_color(white, Graphene.Rect().init(kx + kw, ky + kh / 2 - bar / 2, t, bar))
        snapshot.restore()


def install_keys(window, page, on_undo) -> Gtk.EventControllerKey:
    """Keys while a picture is chosen (window, capture): Esc lets go (or leaves crop), Delete removes it,
    Ctrl+D duplicates it, the arrows nudge it 1 px (Shift: 10 px; Freeform); Ctrl+Z / Ctrl+Shift+Z undo a
    picture step when the last change was one. With the note focused the keys are the picture's: the caret
    is hidden, so typing does not go into the text. A field (search, a rename) keeps its own keys."""
    keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
    arrows = {Gdk.KEY_Left: (-1, 0), Gdk.KEY_Right: (1, 0), Gdk.KEY_Up: (0, -1), Gdk.KEY_Down: (0, 1),
              Gdk.KEY_KP_Left: (-1, 0), Gdk.KEY_KP_Right: (1, 0), Gdk.KEY_KP_Up: (0, -1), Gdk.KEY_KP_Down: (0, 1)}

    def pressed(_c, keyval, _code, state):
        ink = getattr(page, "ink", None)
        edit = getattr(ink, "pictures", None) if ink is not None else None
        if edit is None:
            return False
        focus = window.get_focus()
        if isinstance(focus, Gtk.Editable):
            return False
        control = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        chosen = getattr(page, "chosen", None)
        if control and keyval in (Gdk.KEY_z, Gdk.KEY_Z, Gdk.KEY_y):
            return on_undo(redo=shift or keyval == Gdk.KEY_y)
        if chosen is None or not edit.editable():
            return False
        if keyval == Gdk.KEY_Escape:
            if edit.crop is not None:
                edit.crop_cancel()
                page.on_chosen()
            else:
                page.choose_picture(None)
            return True
        if edit.crop is not None and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            edit.crop_apply()
            page.on_chosen()
            return True
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete, Gdk.KEY_BackSpace) and edit.crop is None:
            edit.delete(chosen)
            return True
        if control and keyval in (Gdk.KEY_d, Gdk.KEY_D):
            edit.duplicate(chosen)
            return True
        if focus is not None and focus is not page.view:
            return False                         # a bar button or a panel: its own keys (Tab, arrows)
        if keyval in arrows:
            if not control and not state & Gdk.ModifierType.ALT_MASK:
                step = 10 if shift else 1
                dx, dy = arrows[keyval]
                edit.nudge(chosen, dx * step, dy * step)
            return True                          # never the hidden caret
        if control or state & (Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            return False                         # shortcuts (Ctrl+C, Ctrl+V, Ctrl+A ...) as ever
        return Gdk.keyval_to_unicode(keyval) != 0 or keyval in (
            Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Home, Gdk.KEY_End,
            Gdk.KEY_Page_Up, Gdk.KEY_Page_Down)

    keys.connect("key-pressed", pressed)
    window.add_controller(keys)
    return keys
